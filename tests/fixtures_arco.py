"""A synthetic Copernicus Marine STAC and ARCO Zarr store for `om_extract.readers.arco` and `engine_arco` (no network).

The grid is fixtures_engine's 1 deg `sst_deg1` (centres at x.5), here as Copernicus Marine lays a store out: latitude
and longitude ascending, `time` in hours since 1950-01-01 at 00:00Z, float32 values with the fill 9.969209968386869e36,
blosc lz4 with the byte shuffle, consolidated `.zmetadata`. A chunk is built when it is asked for, from
`value(day, lat, lon)` (default: the day of the year, as the fake ERDDAP's), so the two sources can be compared cell for
cell. `levels` adds an `elevation` axis (negative down, the surface last) to `sst3`, whose value at a level is
`value + 100 * level index` (the surface is the last index). Chunks listed in `missing` answer None (S3's 403).
Every request is logged without its query string.
"""
import datetime as dt
import json
from itertools import product as cartesian

import numcodecs
import numpy as np

from om_extract.readers.arco import STAC_ROOT

PRODUCT = "SYNTH_PRODUCT_000_001"
STORE = "https://s3.example.org/arco/SYNTH_PRODUCT_000_001/{ds}_{ver}/geoChunked.zarr"
FILL = np.float32(9.969209968386869e36)
BLOSC = numcodecs.Blosc(cname="lz4", clevel=5, shuffle=numcodecs.Blosc.SHUFFLE)
EPOCH = dt.datetime(1950, 1, 1, tzinfo=dt.timezone.utc)
LAT = (np.arange(180) - 89.5).astype("float32")
LON = (np.arange(360) - 179.5).astype("float32")


def doy(d: str, lat: float, lon: float) -> float:
  return float(dt.date.fromisoformat(d).timetuple().tm_yday)


def _arr(shape, chunks, dtype, fill, dims, **attrs):
  return ({"zarr_format": 2, "shape": list(shape), "chunks": list(chunks), "dtype": dtype,
           "compressor": BLOSC.get_config(), "fill_value": fill, "filters": None, "order": "C"},
          {"_ARRAY_DIMENSIONS": dims, **attrs})


class FakeArco:
  """`fetch(url) -> bytes | None` for a synthetic product with one dataset of daily steps `start..end` (or monthly
  steps at the first of each month, `monthly=True`)."""

  def __init__(self, dataset: str = "synth_mod_glo_phy_my_1deg_P1D-m", start: str = "2026-01-01",
               end: str = "2026-04-10", *, value=doy, versions=("202401", "202501"), time_chunk: int = 30,
               space_chunk: int = 16, levels: int = 0, monthly: bool = False, missing=()):
    self.dataset, self.value, self.versions = dataset, value, versions
    self.version = max(versions)
    self.store = STORE.format(ds=dataset, ver=self.version)
    d0, d1 = dt.date.fromisoformat(start), dt.date.fromisoformat(end)
    if monthly:
      days, d = [], d0
      while d <= d1:
        days.append(d)
        d = (d.replace(day=28) + dt.timedelta(days=4)).replace(day=1)
    else:
      days = [d0 + dt.timedelta(days=i) for i in range((d1 - d0).days + 1)]
    self.days = days
    self.levels = levels
    self.tc, self.sc = time_chunk, space_chunk
    self.missing = set(missing)
    self.log: list[str] = []
    hours = np.array([(dt.datetime(x.year, x.month, x.day, tzinfo=dt.timezone.utc) - EPOCH).total_seconds() / 3600
                      for x in days], dtype="int32")
    self.axes = {"time": hours, "latitude": LAT, "longitude": LON}
    meta = {".zgroup": {"zarr_format": 2}}
    for name, a, dims, attrs in (("time", hours, ["time"], {"units": "hours since 1950-01-01", "calendar": "gregorian"}),
                                 ("latitude", LAT, ["latitude"], {"units": "degrees_north"}),
                                 ("longitude", LON, ["longitude"], {"units": "degrees_east"})):
      z, at = _arr(a.shape, a.shape, a.dtype.str, None if a.dtype.kind == "i" else "NaN", dims, **attrs)
      meta[f"{name}/.zarray"], meta[f"{name}/.zattrs"] = z, at
    z, at = _arr((len(days), 180, 360), (time_chunk, space_chunk, space_chunk), "<f4", float(FILL),
                 ["time", "latitude", "longitude"], units="degree_C", standard_name="sea_surface_temperature")
    meta["sst/.zarray"], meta["sst/.zattrs"] = z, at
    if levels:
      elev = np.linspace(-10.0, -0.494, levels).astype("float32")
      self.axes["elevation"] = elev
      z, at = _arr(elev.shape, elev.shape, "<f4", "NaN", ["elevation"], units="m", positive="up")
      meta["elevation/.zarray"], meta["elevation/.zattrs"] = z, at
      z, at = _arr((len(days), levels, 180, 360), (time_chunk, 1, space_chunk, space_chunk), "<f4", float(FILL),
                   ["time", "elevation", "latitude", "longitude"], units="degree_C")
      meta["sst3/.zarray"], meta["sst3/.zattrs"] = z, at
    self.meta = meta

  # ---- the STAC ----
  def product_doc(self) -> dict:
    links = [{"rel": "item", "href": f"{self.dataset}_{v}/dataset.stac.json"} for v in self.versions]
    links += [{"rel": "item", "href": f"{self.dataset}_209912--ext--bathy/dataset.stac.json"},
              {"rel": "license", "href": "https://marine.copernicus.eu/user-corner/service-commitments-and-licence"}]
    return {"id": PRODUCT, "type": "Collection", "title": "Synthetic Ocean Analysis", "sci:doi": "10.0000/synth",
            "providers": [{"name": "Synthetic Ocean Centre", "roles": ["producer"]},
                          {"name": "Copernicus Marine Service", "roles": ["host", "processor"],
                           "url": "https://marine.copernicus.eu"}],
            "links": links}

  def item_doc(self) -> dict:
    cv = {"sst": {"unit": "degree_C", "standardName": "sea_surface_temperature", "name": {"en": "Temperature"}}}
    if self.levels:
      cv["sst3"] = {"unit": "degree_C", "standardName": "sea_water_potential_temperature",
                    "name": {"en": "Temperature (3D)"}}
    return {"id": f"{self.dataset}_{self.version}", "type": "Feature",
            "properties": {"start_datetime": f"{self.days[0]}T00:00:00Z", "end_datetime": f"{self.days[-1]}T00:00:00Z",
                           "cube:variables": cv},
            "assets": {"geoChunked": {"href": self.store}, "timeChunked": {"href": self.store.replace("geo", "time")}}}

  # ---- the store ----
  def chunk(self, name: str, idx: tuple[int, ...]) -> bytes | None:
    if name in self.axes:
      return BLOSC.encode(np.ascontiguousarray(self.axes[name]))
    if (name, idx) in self.missing:
      return None
    z = self.meta[f"{name}/.zarray"]
    shape, chunks = z["shape"], z["chunks"]
    out = np.full(chunks, FILL, dtype="float32")
    ranges = [range(i * c, min((i + 1) * c, n)) for i, c, n in zip(idx, chunks, shape)]
    if name == "sst":
      for a, (t, y, x) in enumerate(cartesian(*ranges)):
        out[t - ranges[0][0], y - ranges[1][0], x - ranges[2][0]] = self.value(self.days[t].isoformat(), LAT[y], LON[x])
    else:
      for t, k, y, x in cartesian(*ranges):
        out[t - ranges[0][0], k - ranges[1][0], y - ranges[2][0], x - ranges[3][0]] = (
          self.value(self.days[t].isoformat(), LAT[y], LON[x]) + 100 * k)
    return BLOSC.encode(out)

  def __call__(self, url: str) -> bytes | None:
    bare = url.split("?")[0]
    self.log.append(bare)
    if bare == f"{STAC_ROOT}{PRODUCT}/product.stac.json":
      return json.dumps(self.product_doc()).encode()
    if bare == f"{STAC_ROOT}{PRODUCT}/{self.dataset}_{self.version}/dataset.stac.json":
      return json.dumps(self.item_doc()).encode()
    if bare == f"{self.store}/.zmetadata":
      return json.dumps({"zarr_consolidated_format": 1, "metadata": self.meta}).encode()
    if bare.startswith(self.store + "/"):
      name, key = bare[len(self.store) + 1:].split("/")
      return self.chunk(name, tuple(int(i) for i in key.split(".")))
    return None

  def chunk_reads(self) -> list[str]:
    return [u[len(self.store) + 1:] for u in self.log if u.startswith(self.store + "/") and "/." not in u
            and u.split("/")[-2] not in ("time", "latitude", "longitude", "elevation")]
