"""Copernicus Marine's ARCO stores: a dataset found in Copernicus Marine's own STAC and read from its Zarr store
anonymously over HTTPS. No login, no Toolbox and no ERDDAP: the grid source of the chunked engine's Copernicus Marine
statistics (`om_extract.engine_arco`). The rules, each a test (tests/test_arco.py):

- **The dataset** (`describe()`): `<STAC_ROOT><product>/product.stac.json`, the product named by the dataset id
  (`product_of()`), then the item `<dataset>_<version>` of the newest version (`newest_item()`) and its `geoChunked`
  asset (small chunks in space, long in time: a place reads only the chunks that hold it). Title, DOI, providers and
  licence link come from the product, units and names from the item's `cube:variables`.
- **The store** (`ZarrStore`): Zarr v2 with consolidated metadata (`.zmetadata`), chunks decoded by numcodecs (blosc as
  Copernicus Marine writes them); a chunk the store does not hold (S3 answers 403 or 404: an all-fill chunk is never
  written) reads as fill. Values are decoded as xarray decodes them: the raw `_FillValue` (the array's `fill_value`
  when the attributes have none) and `missing_value` become NaN, then `raw * scale_factor + add_offset` in float64.
- **Time** (`decode_time()`): CF `<unit> since <epoch>`, to whole seconds, UTC; a step's date is its UTC day (Copernicus
  Marine stamps a month at its first day, 00:00).
- **The level** (`surface_index()`): one level, the surface: the `elevation` (or `depth`) value nearest 0 m.
- **The record's end** (`final_end()`): an analysis-forecast dataset (`_anfc_` in its id) holds ten days of forecast
  and its weekly analysis revises the last two weeks, so a step is in the record when its period ends at least
  `STABLE_DAYS` days before the run day; any other dataset ends at its last step.
- **Every request** carries the client tag (`x-cop-client=oceanmetrics-extract` and its version) as query parameters,
  as the Copernicus Marine Toolbox tags its own, so Copernicus Marine can count these reads. Never a user name.
"""
from __future__ import annotations

import datetime as dt
import json
import re
import threading
import time as _time
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from itertools import product as _cartesian
from typing import Callable
from urllib.parse import urlencode

import numpy as np

STAC_ROOT = "https://stac.marine.copernicus.eu/metadata/"
CLIENT = "oceanmetrics-extract"
ASSET = "geoChunked"
# days a step's period must have ended before the run for an analysis-forecast dataset to count it final
STABLE_DAYS = 15
PRODUCT_PAGE = "https://data.marine.copernicus.eu/product/{product}/description"
# the products of the datasets this engine reads, by Copernicus Marine's dataset nomenclature
# (cmems_mod_<area>_<type>[-<subset>]_<anfc|my>_<resolution>_<period>)
PRODUCTS = (
  (re.compile(r"^cmems_mod_glo_phy(-[a-z0-9]+)?_anfc_"), "GLOBAL_ANALYSISFORECAST_PHY_001_024"),
  (re.compile(r"^cmems_mod_glo_bgc(-[a-z0-9]+)?_anfc_"), "GLOBAL_ANALYSISFORECAST_BGC_001_028"),
  (re.compile(r"^cmems_mod_glo_phy(-[a-z0-9]+)?_my_"), "GLOBAL_MULTIYEAR_PHY_001_030"),
  (re.compile(r"^cmems_mod_glo_bgc(-[a-z0-9]+)?_my_"), "GLOBAL_MULTIYEAR_BGC_001_029"),
)
_CMEMS = re.compile(r"^cmems_(mod|obs)[-_]")
_TIME_UNITS = re.compile(r"^\s*(days|hours|minutes|seconds)\s+since\s+(\S+)(?:[ T](\S+))?\s*$")
_SECONDS = {"days": 86400, "hours": 3600, "minutes": 60, "seconds": 1}
_LEVEL_DIMS = ("elevation", "depth")

# fetch(url) -> the body, or None when the store does not hold the key (HTTP 403 or 404)
Fetch = Callable[[str], "bytes | None"]


class ArcoError(RuntimeError):
  """A Copernicus Marine STAC document or store could not be read, or does not hold what was asked."""


def is_cmems(dataset_id: str) -> bool:
  """Whether a dataset id is Copernicus Marine's own (`cmems_mod_...`, `cmems_obs...`), so its statistics come from its
  ARCO store. USF IMaRS's ERDDAP ids (`cmems_salinity`, `cmems_biogeochem_*`) are not."""
  return bool(_CMEMS.match(dataset_id))


def product_of(dataset_id: str) -> str:
  """The Copernicus Marine product that holds a dataset (`PRODUCTS`); ValueError for a dataset of another product."""
  for rx, prod in PRODUCTS:
    if rx.match(dataset_id):
      return prod
  raise ValueError(f"{dataset_id}: no Copernicus Marine product known for this dataset id (om_extract.readers.arco.PRODUCTS)")


def tagged(url: str) -> str:
  """`url` with the client tag as query parameters (`x-cop-client`, `x-cop-client-version`)."""
  from om_extract import __version__
  return url + ("&" if "?" in url else "?") + urlencode({"x-cop-client": CLIENT, "x-cop-client-version": __version__})


def http_fetch(*, timeout_s: float = 120, attempts: int = 4, backoff_s: tuple[float, ...] = (2, 10, 30),
               sleep: Callable[[float], None] = _time.sleep) -> Fetch:
  """A fetch over HTTPS: the body, None for a 403 or 404 (a key the store does not hold), a retry after a network
  error, a 429 or a 5xx (`attempts` in all, backing off `backoff_s`), ArcoError for anything else or the last failure."""
  import httpx
  from om_extract import __version__
  client = httpx.Client(timeout=timeout_s, follow_redirects=True, headers={"User-Agent": f"{CLIENT}/{__version__}"})

  def fetch(url: str) -> bytes | None:
    last: object = None
    for i in range(attempts):
      if i:
        sleep(backoff_s[min(i - 1, len(backoff_s) - 1)])
      try:
        r = client.get(url)
      except httpx.HTTPError as e:
        last = e
        continue
      if r.status_code == 200:
        return r.content
      if r.status_code in (403, 404):
        return None
      if r.status_code == 429 or r.status_code >= 500:
        last = f"HTTP {r.status_code}"
        continue
      raise ArcoError(f"HTTP {r.status_code}: {url}")
    raise ArcoError(f"failed {attempts} times ({last}): {url}")
  return fetch


def _json(fetch: Fetch, url: str) -> dict:
  body = fetch(tagged(url))
  if body is None:
    raise ArcoError(f"Copernicus Marine has no document at {url}")
  return json.loads(body)


# ---- the dataset, from Copernicus Marine's STAC ----

def newest_item(product_doc: dict, dataset_id: str) -> tuple[str, str]:
  """`(href, version)` of the dataset's item of the newest version among the product's `item` links, each
  `<dataset>_<yyyymm>/dataset.stac.json` (a part, `<dataset>_<yyyymm>--<part>`, is not a version); ArcoError when the
  product lists none."""
  rx = re.compile(rf"^(?:.*/)?{re.escape(dataset_id)}_(\d{{6}})/dataset\.stac\.json$")
  found = [(m.group(1), lk["href"]) for lk in product_doc.get("links") or []
           if lk.get("rel") == "item" and (m := rx.match(lk.get("href") or ""))]
  if not found:
    raise ArcoError(f"{product_doc.get('id')} lists no item of {dataset_id}")
  version, href = max(found)
  return href, version


@dataclass(frozen=True)
class CmemsDataset:
  """A Copernicus Marine dataset as its STAC describes it: the product (id, title, DOI, providers, licence link), the
  dataset id and version, the item's URL, the store (the `asset` of the item), its variables
  (`{name: {unit, standard_name, long_name}}`) and the item's time extent (ISO instants)."""
  product: str
  product_title: str
  doi: str | None
  providers: list[dict]
  license_href: str | None
  dataset_id: str
  version: str
  item_href: str
  store: str
  asset: str
  variables: dict[str, dict] = field(default_factory=dict)
  start: str | None = None
  end: str | None = None

  @property
  def product_page(self) -> str:
    return PRODUCT_PAGE.format(product=self.product)

  @property
  def citation(self) -> str:
    """'E.U. Copernicus Marine Service Information; <product title>; https://doi.org/<doi>', as om-extract cites it."""
    return "E.U. Copernicus Marine Service Information; " + self.product_title + (
      f"; https://doi.org/{self.doi}" if self.doi else "")


def describe(dataset_id: str, fetch: Fetch, *, product: str | None = None, asset: str = ASSET,
             stac_root: str = STAC_ROOT) -> CmemsDataset:
  """The dataset of the newest version from Copernicus Marine's STAC (rules in the module docstring)."""
  product = product or product_of(dataset_id)
  base = f"{stac_root}{product}/"
  prod = _json(fetch, base + "product.stac.json")
  href, version = newest_item(prod, dataset_id)
  item_url = base + href
  item = _json(fetch, item_url)
  a = (item.get("assets") or {}).get(asset)
  if not a or not a.get("href"):
    raise ArcoError(f"{item_url} has no {asset} asset")
  props = item.get("properties") or {}
  variables = {}
  for name, v in (props.get("cube:variables") or {}).items():
    long_name = v.get("name")
    variables[name] = {"unit": v.get("unit"), "standard_name": v.get("standardName"),
                       "long_name": long_name.get("en") if isinstance(long_name, dict) else long_name}
  license_href = next((lk["href"] for lk in prod.get("links") or [] if lk.get("rel") == "license"), None)
  return CmemsDataset(product=product, product_title=prod.get("title") or product, doi=prod.get("sci:doi"),
                      providers=list(prod.get("providers") or []), license_href=license_href, dataset_id=dataset_id,
                      version=version, item_href=item_url, store=a["href"].rstrip("/"), asset=asset,
                      variables=variables, start=props.get("start_datetime"), end=props.get("end_datetime"))


def dataset_collection(info: CmemsDataset) -> dict:
  """The dataset as the fields the stats Items, the stats collection and the values provenance read from a dataset
  collection: id, title, licence, providers, the `via` page (the product's), its citation and DOI, the time extent,
  the variables' units (`cube:variables`) and the item as `self`. Nothing here is an ERDDAP field."""
  from om_extract.readers.copernicus import LICENSE
  return {
    "type": "Collection", "id": info.dataset_id, "title": f"{info.product_title}: {info.dataset_id}",
    "license": LICENSE, "providers": info.providers, "sci:citation": info.citation,
    **({"sci:doi": info.doi} if info.doi else {}),
    "copernicus-marine:product": info.product, "copernicus-marine:version": info.version,
    "extent": {"temporal": {"interval": [[info.start, info.end]]}},
    "cube:variables": {k: {"unit": v.get("unit"), "description": v.get("long_name") or k}
                       for k, v in info.variables.items()},
    "links": [
      {"rel": "self", "href": info.item_href, "type": "application/json", "title": f"{info.dataset_id}_{info.version}"},
      {"rel": "via", "href": info.product_page, "type": "text/html", "title": f"Copernicus Marine: {info.product_title}"},
      *([{"rel": "cite-as", "href": f"https://doi.org/{info.doi}", "type": "text/html"}] if info.doi else []),
      *([{"rel": "license", "href": info.license_href, "type": "text/html"}] if info.license_href else []),
    ],
  }


# ---- the store: Zarr v2 ----

def _fill(v, dtype: np.dtype):
  if v is None:
    return None
  if isinstance(v, str):
    return {"NaN": np.nan, "Infinity": np.inf, "-Infinity": -np.inf}.get(v, v)
  return np.dtype(dtype).type(v)


class ZarrStore:
  """A Zarr v2 store with consolidated metadata, read over `fetch`. Decoded chunks are cached (least recently used,
  up to `cache_bytes`), so a chunk two time slices share is read once; `workers` chunks are fetched at a time.
  `reads` counts the chunk requests."""

  def __init__(self, url: str, fetch: Fetch, *, cache_bytes: int = 256 * 2**20, workers: int = 8):
    self.url, self.fetch, self.workers = url.rstrip("/"), fetch, workers
    body = fetch(tagged(self.url + "/.zmetadata"))
    if body is None:
      raise ArcoError(f"no consolidated metadata at {self.url}/.zmetadata")
    self.meta = json.loads(body)["metadata"]
    self._cache: OrderedDict[str, np.ndarray] = OrderedDict()
    self._cached = 0
    self._cache_max = cache_bytes
    self._lock = threading.Lock()
    self.reads = 0

  def zarray(self, name: str) -> dict:
    z = self.meta.get(f"{name}/.zarray")
    if z is None:
      raise ArcoError(f"{self.url} has no array {name!r}")
    return z

  def attrs(self, name: str) -> dict:
    return self.meta.get(f"{name}/.zattrs") or {}

  def dims(self, name: str) -> list[str]:
    return list(self.attrs(name).get("_ARRAY_DIMENSIONS") or [])

  def has(self, name: str) -> bool:
    return f"{name}/.zarray" in self.meta

  def _chunk(self, name: str, idx: tuple[int, ...], z: dict) -> np.ndarray | None:
    """One chunk, raw dtype, in its full chunk shape; None when the store does not hold it (all fill)."""
    sep = z.get("dimension_separator") or "."
    key = f"{name}/{sep.join(str(i) for i in idx)}"
    with self._lock:
      if key in self._cache:
        self._cache.move_to_end(key)
        return self._cache[key]
    body = self.fetch(tagged(f"{self.url}/{key}"))
    with self._lock:
      self.reads += 1
    if body is None:
      arr = None
    else:
      import numcodecs
      buf = body
      if z.get("compressor"):
        buf = numcodecs.get_codec(z["compressor"]).decode(buf)
      for f in reversed(z.get("filters") or []):
        buf = numcodecs.get_codec(f).decode(buf)
      arr = np.frombuffer(bytes(buf), dtype=np.dtype(z["dtype"])).reshape(z["chunks"], order=z.get("order") or "C")
    if arr is not None:
      with self._lock:
        self._cache[key] = arr
        self._cached += arr.nbytes
        while self._cached > self._cache_max and len(self._cache) > 1:
          _, old = self._cache.popitem(last=False)
          self._cached -= old.nbytes
    return arr

  def read_raw(self, name: str, sel: tuple[tuple[int, int], ...]) -> np.ndarray:
    """The raw values of `name` over `sel`, one `(start, stop)` per dimension (step 1), chunks that are not there
    filled with the array's `fill_value`."""
    z = self.zarray(name)
    shape, chunks, dtype = z["shape"], z["chunks"], np.dtype(z["dtype"])
    if len(sel) != len(shape):
      raise ValueError(f"{name}: {len(sel)} ranges for {len(shape)} dimensions")
    for (a, b), n in zip(sel, shape):
      if not 0 <= a <= b <= n:
        raise ValueError(f"{name}: range {a}:{b} outside 0:{n}")
    fv = _fill(z.get("fill_value"), dtype)
    out = np.empty([b - a for a, b in sel], dtype=dtype)
    out.fill(fv if fv is not None else 0)
    if out.size == 0:
      return out
    ranges = [range(a // c, (b - 1) // c + 1) for (a, b), c in zip(sel, chunks)]
    keys = list(_cartesian(*ranges))

    def one(idx: tuple[int, ...]) -> tuple[tuple[int, ...], np.ndarray | None]:
      return idx, self._chunk(name, idx, z)
    if len(keys) > 1 and self.workers > 1:
      with ThreadPoolExecutor(max_workers=min(self.workers, len(keys))) as pool:
        got = list(pool.map(one, keys))
    else:
      got = [one(k) for k in keys]
    for idx, arr in got:
      if arr is None:
        continue
      src, dst = [], []
      for i, (a, b), c in zip(idx, sel, chunks):
        lo, hi = max(a, i * c), min(b, (i + 1) * c)
        src.append(slice(lo - i * c, hi - i * c))
        dst.append(slice(lo - a, hi - a))
      out[tuple(dst)] = arr[tuple(src)]
    return out

  def read(self, name: str, sel: tuple[tuple[int, int], ...]) -> np.ndarray:
    """`read_raw()` decoded as xarray decodes CF: fill and missing values to NaN, then scale and offset, float64."""
    raw = self.read_raw(name, sel)
    at, z = self.attrs(name), self.zarray(name)
    dtype = np.dtype(z["dtype"])
    out = raw.astype(np.float64)
    bad = np.zeros(raw.shape, bool)
    for fv in (at.get("_FillValue", z.get("fill_value")), at.get("missing_value")):
      for v in (fv if isinstance(fv, list) else [fv]):
        v = _fill(v, dtype)
        if v is None:
          continue
        bad |= np.isnan(raw) if isinstance(v, (float, np.floating)) and np.isnan(v) else (raw == v)
    if dtype.kind == "f":
      bad |= np.isnan(raw)
    sf, ao = at.get("scale_factor"), at.get("add_offset")
    if sf is not None:
      out *= float(sf)
    if ao is not None:
      out += float(ao)
    out[bad] = np.nan
    return out

  def axis(self, name: str) -> np.ndarray:
    """A whole one-dimensional array, decoded."""
    n = self.zarray(name)["shape"][0]
    return self.read(name, ((0, n),))


def decode_time(values: np.ndarray, units: str) -> list[dt.datetime]:
  """CF times (`<days|hours|minutes|seconds> since <epoch>`) as UTC datetimes rounded to whole seconds."""
  m = _TIME_UNITS.match(units or "")
  if not m:
    raise ArcoError(f"time units {units!r} are not '<unit> since <epoch>'")
  epoch = dt.datetime.fromisoformat(m.group(2) + ("T" + m.group(3) if m.group(3) else "")).replace(tzinfo=dt.timezone.utc)
  k = _SECONDS[m.group(1)]
  return [epoch + dt.timedelta(seconds=int(round(float(v) * k))) for v in values]


def surface_index(levels: np.ndarray) -> int:
  """The level nearest 0 m: the surface, on an `elevation` (negative down) or a `depth` (positive down) axis."""
  return int(np.argmin(np.abs(levels)))


def period_end(step: dt.date, step_days: float) -> dt.date:
  """The last day of the period a step stamps: the step's own day for a daily (or finer) step, its month's last day
  for a monthly one, else the day before the next step would fall (`step + step_days - 1`)."""
  if step_days < 1.5:
    return step
  if 27 <= step_days <= 32:
    nxt = (step.replace(day=28) + dt.timedelta(days=4)).replace(day=1)
    return nxt - dt.timedelta(days=1)
  return step + dt.timedelta(days=int(round(step_days)) - 1)


def final_end(dataset_id: str, days: list[dt.date], step_days: float, today: dt.date) -> int:
  """The index of the record's last step: for an analysis-forecast dataset (`_anfc_`) the last step whose period
  ended at least `STABLE_DAYS` days before `today`, else the last step; -1 when no step qualifies."""
  if "_anfc_" not in dataset_id:
    return len(days) - 1
  cut = today - dt.timedelta(days=STABLE_DAYS)
  ok = [i for i, d in enumerate(days) if period_end(d, step_days) <= cut]
  return ok[-1] if ok else -1


def step_days_of(days: list[dt.date]) -> float:
  """The median spacing of the steps, in days (1 for a single step)."""
  if len(days) < 2:
    return 1.0
  return float(np.median([(b - a).days for a, b in zip(days, days[1:])]))
