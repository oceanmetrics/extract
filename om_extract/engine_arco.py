"""The chunked engine over a Copernicus Marine ARCO store (`extract_arco()`): the statistics of one variable of a
Copernicus Marine dataset over one place, with the engine's own rule and files, read from Copernicus Marine directly
(`om_extract.readers.arco`: its STAC and its Zarr store, anonymously over HTTPS; no ERDDAP anywhere).

The same steps as `engine.extract_chunked()`, the ERDDAP source, which this leaves as it is:

1. the dataset (`arco.describe()`: the newest version) and its store; the variable's axes from the store itself (time,
   latitude, longitude and, for a 3D variable, the surface level: `arco.surface_index()`);
2. the record: the first step to `arco.final_end()` (an analysis-forecast dataset leaves out its forecast and the two
   weeks its analysis still revises), the window the whole record unless `t0`/`t1` pin it;
3. per lobe (`geom.place_lobes()`), the axis cells over its bbox with one cell more on every side and its mask
   (`engine._mask_lobe()`, `mask.grid_mask()`: a cell outside the place gets no weight and is not in the mask);
4. the chunk size: the variable's time chunk in the store, in days (so a slice reads each store chunk once), the mask
   key (`chunks.mask_key()` with the store's URL), the plan (`chunks.plan_chunks()`);
5. each slice to fetch: per lobe the store's values over the slice's steps and the lobe's cells (NaN left out: the
   template counts a NULL, never a NaN), written as a slab Parquet `time, latitude, longitude, <var>` and aggregated by
   the template (`stats_daily` / `stats_categorical`) exactly as the ERDDAP slabs are;
6. the stats file (`engine.assemble_sql()`), the Extraction with `arco` set: what the provenance and the Item name.
"""
from __future__ import annotations

import datetime as dt
import os
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq

from om_extract.readers.arco import (ASSET, STABLE_DAYS, ArcoError, ZarrStore, dataset_collection, decode_time,
                                     describe, final_end, http_fetch, step_days_of, surface_index)

# the slab placeholder of the provenance's SQL
ARCO_SQL_SLAB = "(SELECT DISTINCT * FROM read_parquet([<one slab per lobe for the chunk, from the Zarr store>]))"
ARCO_METHOD = (
  "per time step, the area-weighted mean of the cells whose centres fall inside the place's lobes, each cell weighted "
  "by the share of its area inside the place (partial-area weights), with the sample SD across those cells, over the "
  "dataset's surface level, read from the dataset's ARCO Zarr store at Copernicus Marine (anonymously, over HTTPS).")


def _iso(t: dt.datetime) -> str:
  return t.strftime("%Y-%m-%dT%H:%M:%SZ")


def _span(values: np.ndarray, lo: float, hi: float, step: float) -> tuple[int, int]:
  """The index range `[a, b)` of an ascending axis over `[lo - step, hi + step]` (one cell more on each side)."""
  a = int(np.searchsorted(values, lo - step * 1.0001, side="left"))
  b = int(np.searchsorted(values, hi + step * 1.0001, side="right"))
  return max(a, 0), min(b, len(values))


def extract_arco(dataset_id: str, place_id: str, geometry_wkb: Any, var: str, chunks: str | Path, *,
                 product: str | None = None, t0: str | None = None, t1: str | None = None,
                 fetch: Callable[[str], bytes | None] | None = None, coll: str | None = None,
                 stats_path: str | Path | None = None, existing: list[str] | None = None,
                 today: dt.date | None = None, asset: str = ASSET, log: Callable[[str], None] | None = None,
                 threads: int | None = 1, should_stop: Callable[[], bool] | None = None) -> Any:
  """The statistics of `var` of the Copernicus Marine dataset `dataset_id` over the place (steps in the module
  docstring); `stats_path` defaults to `<chunks>/.out/<dataset>/<variable>/<place>.parquet`. Returns an
  `engine.Extraction` whose `arco` holds the dataset, store and reads for the provenance."""
  import duckdb

  from om_extract.chunks import ChunkStore, chunk_name, mask_key, plan_chunks
  from om_extract.engine import (CONCURRENCY, Extraction, StopRequested, _files_list, _mask_lobe, _sq, assemble_sql,
                                 select_list, value_expr)
  from om_extract.geom import place_lobes
  from om_extract.layers import CubeVariable, Dataset
  from om_extract.readers.base import Axes
  from om_extract.readers.erddap import day, days_between, lobe_lon_span
  from om_extract.stats import render

  say = log or (lambda _: None)
  fetch = fetch or http_fetch()
  today = today or dt.datetime.now(dt.timezone.utc).date()

  # 1. the dataset, its store and the variable's axes
  info = describe(dataset_id, fetch, product=product, asset=asset)
  if var not in info.variables:
    raise ValueError(f"{var!r} is not a variable of {dataset_id}; it has {sorted(info.variables)}")
  store = ZarrStore(info.store, fetch)
  dims = store.dims(var)
  for need in ("time", "latitude", "longitude"):
    if need not in dims:
      raise ArcoError(f"{dataset_id}/{var} has no {need} dimension ({dims})")
  times = decode_time(store.axis("time"), store.attrs("time").get("units", ""))
  lat, lon = store.axis("latitude"), store.axis("longitude")
  if np.any(np.diff(lat) <= 0) or np.any(np.diff(lon) <= 0):
    raise ArcoError(f"{dataset_id}: latitude and longitude must ascend")
  level_dim = next((d for d in dims if d in ("elevation", "depth")), None)
  level_idx = depth = None
  if level_dim:
    levels = store.axis(level_dim)
    level_idx = surface_index(levels)
    depth = float(abs(levels[level_idx]))
  days = [t.date() for t in times]
  step_days = step_days_of(days)
  last = final_end(dataset_id, days, step_days, today)
  if last < 0:
    raise ArcoError(f"{dataset_id}: no step of the record is final yet")
  meta = info.variables[var]
  expr = value_expr(var, meta.get("unit"))
  template = "stats_daily"
  lon_range = (float(lon[0]), float(lon[-1]))
  dlat, dlon = float(np.median(np.diff(lat))), float(np.median(np.diff(lon)))

  # 2. the window
  rec = (days[0].isoformat(), days[last].isoformat())
  if t0 is None and t1 is None:
    win = rec
  else:
    win = (max(day(t0 or rec[0]), rec[0]), min(day(t1 or rec[1]), rec[1]))
    if days_between(win[0], win[1]) < 0:
      raise ValueError(f"the window starts after it ends: {win[0]} to {win[1]}")

  # 3. lobes, their cells and masks
  lobes = place_lobes(geometry_wkb, place_id)
  if not lobes:
    raise ValueError(f"{place_id}: no polygon lobes in the geometry")
  masks, spans, axes = [], [], []
  for lobe in lobes:
    lo, hi = lobe_lon_span(lobe.bbox, lon_range)
    ja = _span(lon, lo, hi, dlon)
    ia = _span(lat, lobe.bbox[1], lobe.bbox[3], dlat)
    ax = Axes(lat=lat[ia[0]:ia[1]], lon=lon[ja[0]:ja[1]], step=(None, None), lat_descending=False,
              lon_range=lon_range, depth=depth, source="live")
    masks.append(_mask_lobe(lobe, ax, lon_range))
    spans.append((ia, ja))
    axes.append({"bbox": list(lobe.bbox), "lon": [float(x) for x in ax.lon], "lat": [float(x) for x in ax.lat]})
  mask = pa.concat_tables(masks)

  # 4. the chunk size, the key and the plan
  tdim = dims.index("time")
  cd = max(1, int(round(store.zarray(var)["chunks"][tdim] * step_days)))
  cells = zip(mask["longitude"].to_pylist(), mask["latitude"].to_pylist(), mask["weight"].to_pylist())
  key = mask_key(info.store, dataset_id, depth, var, expr, template, cells)
  cstore = ChunkStore(chunks)
  d = cstore.dir_for(dataset_id, var, place_id, key)
  d.mkdir(parents=True, exist_ok=True)
  plan = plan_chunks(cstore.listing(d) if existing is None else existing, win, cd)
  for f in plan.drop:
    (d / f).unlink(missing_ok=True)
  slices = plan.slices
  chunk_files = [d / chunk_name(s, e) for s, e in slices]
  todo = [(sl, j) for j, sl in enumerate(slices) if not chunk_files[j].exists()]
  say(f"    {len(lobes)} lobe(s), {mask.num_rows} masked cells, {len(slices) - len(todo)} chunk(s) done, "
      f"{len(todo)} to read at <={cd} d from {info.store}")

  slab_dir = cstore.slab_dir(dataset_id, var, place_id)
  slab_dir.mkdir(parents=True, exist_ok=True)

  def slab(i: int, s: str, e: str) -> pa.Table:
    """Lobe i's values over the steps of days s..e, NaN left out."""
    k = [n for n, x in enumerate(days[: last + 1]) if s <= x.isoformat() <= e]
    (ia, ja) = spans[i]
    if not k or ia[0] == ia[1] or ja[0] == ja[1]:
      return pa.table({"time": pa.array([], pa.timestamp("ms", tz="UTC")), "latitude": pa.array([], pa.float64()),
                       "longitude": pa.array([], pa.float64()), var: pa.array([], pa.float64())})
    sel = []
    for dim in dims:
      if dim == "time":
        sel.append((k[0], k[-1] + 1))
      elif dim == "latitude":
        sel.append(ia)
      elif dim == "longitude":
        sel.append(ja)
      elif dim == level_dim:
        sel.append((level_idx, level_idx + 1))
      else:
        raise ArcoError(f"{dataset_id}/{var}: an unexpected dimension {dim!r}")
    v = store.read(var, tuple(sel))
    order = [dims.index("time"), dims.index("latitude"), dims.index("longitude")]
    if level_dim:
      v = np.take(v, 0, axis=dims.index(level_dim))
      order = [o - (1 if o > dims.index(level_dim) else 0) for o in order]
    v = np.transpose(v, order)                         # (time, lat, lon)
    tt = np.array([times[n].replace(tzinfo=None) for n in range(k[0], k[-1] + 1)], dtype="datetime64[ms]")  # UTC
    la, lo_ = lat[ia[0]:ia[1]], lon[ja[0]:ja[1]]
    T, Y, X = np.meshgrid(np.arange(len(tt)), np.arange(len(la)), np.arange(len(lo_)), indexing="ij")
    ok = ~np.isnan(v)
    return pa.table({
      "time": pa.array(tt[T[ok]], pa.timestamp("ms", tz="UTC")),
      "latitude": pa.array(la[Y[ok]].astype(np.float64)),
      "longitude": pa.array(lo_[X[ok]].astype(np.float64)),
      var: pa.array(v[ok].astype(np.float64)),
    })

  con = duckdb.connect(":memory:", config={"threads": threads} if threads else {})
  con.execute("SET enable_progress_bar = false")
  con.register("mask_arrow", mask)
  con.execute("CREATE OR REPLACE TEMP TABLE mask AS SELECT latitude::DOUBLE AS latitude, longitude::DOUBLE AS longitude,"
              " weight::DOUBLE AS weight FROM mask_arrow")
  con.unregister("mask_arrow")
  lock = threading.Lock()
  stop = should_stop or (lambda: False)
  done = [0]

  def job(sl: tuple[str, str], j: int) -> None:
    s, e = sl
    files = [slab_dir / f"lobe{i}_{s}_{e}.parquet" for i in range(len(lobes))]
    for i in range(len(lobes)):
      pq.write_table(slab(i, s, e), files[i], compression="zstd")
    with lock:
      body = render(template, {"expr": expr, "slab": f"(SELECT DISTINCT * FROM read_parquet({_files_list(files)}))",
                               "mask": "mask"})
      tmp = chunk_files[j].with_name(chunk_files[j].name + ".tmp")
      con.execute(f"COPY (SELECT {select_list(False)} FROM ({body})) TO {_sq(tmp)} (FORMAT PARQUET, COMPRESSION ZSTD)")
      os.replace(tmp, chunk_files[j])
      for f in files:
        f.unlink(missing_ok=True)
      if plan.supersede and s == plan.supersede[:10]:
        (d / plan.supersede).unlink(missing_ok=True)
      done[0] += 1
      if done[0] % 10 == 0 or done[0] == len(todo):
        say(f"      {done[0]}/{len(todo)} chunk(s) aggregated ({store.reads} store reads)")

  try:
    for sl, j in todo:                                  # in time order; the store fetches its chunks in parallel
      if stop():
        break
      job(sl, j)
    if any(not chunk_files[j].exists() for _, j in todo):
      raise StopRequested("stopped at the run deadline")
    out = Path(stats_path) if stats_path else cstore.root / ".out" / dataset_id / var / f"{place_id}.parquet"
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp_out = out.with_name(out.name + ".tmp")
    con.execute(assemble_sql(chunk_files, tmp_out, place_id, dataset_id, var, False))
    os.replace(tmp_out, out)
    n = int(con.execute(f"SELECT count(*) AS n FROM read_parquet({_sq(out)})").fetchone()[0])
  finally:
    con.close()
  doc = dataset_collection(info)
  t_of = {x.isoformat(): times[n_] for n_, x in enumerate(days)}

  def inst(dd: str) -> str:
    return _iso(t_of[dd]) if dd in t_of else f"{dd}T00:00:00Z"
  ds = Dataset(id=dataset_id, title=doc["title"], base_url=info.store, dataset_id=dataset_id, protocol="arco-zarr",
               long_format=None, version=info.version, cors=True, formats=["zarr"], lon_range=lon_range,
               lat_descending=False,
               variables=[CubeVariable(name=k, unit=v.get("unit"), description=v.get("long_name") or k,
                                       categorical=False) for k, v in info.variables.items()],
               time_step=("P1D" if step_days < 1.5 else "P1M" if 27 <= step_days <= 32 else None),
               time_extent=[info.start, info.end], depth=depth, status=None, format="zarr")
  arco = {
    "product": info.product, "product_title": info.product_title, "dataset": dataset_id, "version": info.version,
    "doi": info.doi, "citation": info.citation, "stac_item": info.item_href, "store": info.store, "asset": asset,
    "variable_name": meta.get("long_name"), "standard_name": meta.get("standard_name"), "unit": meta.get("unit"),
    "level_m": depth, "record_end": rec[1], "stable_days": STABLE_DAYS if "_anfc_" in dataset_id else None,
    "chunk_reads": store.reads, "run_day": today.isoformat(),
  }
  nbytes = out.stat().st_size
  return Extraction(
    place_id=place_id, variable=var, categorical=False, coll=coll, stats=pq.read_table(out), urls=[info.store],
    mask=mask, mask_cells=mask.num_rows, lobes=len(lobes),
    sql=render(template, {"expr": expr, "slab": ARCO_SQL_SLAB, "mask": "mask"}),
    source={"kind": "copernicus-marine-arco", "store": info.store, "stac_item": info.item_href},
    dataset=ds, collection=doc, collection_href=info.item_href, t0=win[0], t1=win[1], start_date=win[0],
    end_date=win[1], start_datetime=inst(win[0]), end_datetime=inst(win[1]), record_start=days[0].isoformat(),
    axes=axes, step_days=step_days, live_extent=True, template=template, expr=expr,
    chunks_at=[(inst(s) if s in t_of else f"{s}T00:00:00Z", inst(e) if e in t_of else f"{e}T00:00:00Z")
               for s, e in slices],
    chunk_days=cd, mask_key=key, chunk_dir=str(d), fetched=[sl for sl, _ in todo], kept=list(plan.keep),
    stats_path=str(out), rows=n, bytes=nbytes, extent_end=_iso(times[last]), arco=arco)


def arco_provenance(x: Any, *, bytes_: int | None = None, generated: str | None = None) -> dict:
  """The stats file's provenance for an ARCO extraction: the same keys as `engine.stats_provenance()` for the place,
  window, mask and SQL, then `copernicus_marine` (product, dataset, version, DOI, citation, STAC item, store, asset,
  level, the record's end and its rule, the chunk reads) in place of the griddap keys."""
  from om_extract.contract import utc_now
  return {
    "place_id": x.place_id, "dataset_id": x.dataset.dataset_id, "variable": x.variable, "categorical": x.categorical,
    "start_date": x.start_date, "end_date": x.end_date,
    "start_datetime": x.start_datetime, "end_datetime": x.end_datetime, "record_start": x.record_start,
    "lobes": x.lobes, "mask_cells": x.mask_cells, "axes": x.axes,
    "copernicus_marine": dict(x.arco),
    "chunks": [list(w) for w in x.chunks_at or []],
    "rows": x.rows if x.rows is not None else x.stats.num_rows,
    "bytes": x.bytes if bytes_ is None else bytes_,
    "generated": generated or utc_now(),
    "sql": x.sql,
  }
