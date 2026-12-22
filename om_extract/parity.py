"""The parity harness: the engine's stats for one (dataset, variable, place) against erddap-places' published file.

`run_parity()` runs the engine live through its chunk store (`engine.extract(..., chunks=)`) over the published window,
downloads the published parquet, provenance and STAC item, and compares:

- **rows** by key (`date`, or `date, class` for a categorical variable), every column: `==` for the integers, strings
  and dates; floats exact first, and where not exact the number of rows that differ, the largest absolute difference
  and the largest distance in units in the last place (`compare_rows()`); duplicate keys on either side are reported;
- **provenance** key by key: which differ and how (`compare_provenance()`);
- **bytes** of the parquet: equal or not, and why not (writer, row groups, schema, values; `compare_bytes()`);
- **item** properties against the engine's provenance (`compare_item()`);
- with a reference chunk store (the runner's `PRECOMPUTE_CHUNKS`, read only), the mask key and every chunk the engine
  fetched against the runner's chunk of the same name (`compare_chunks()`).

`verdict_table()` prints the verdict, `parity.json` holds all of it. The comparisons are pure functions of tables and
dicts, tested on synthetic tables.
"""
from __future__ import annotations

import json
import math
import shutil
import struct
import time as _time
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable

import pyarrow as pa
import pyarrow.parquet as pq

from om_extract.chunks import ChunkStore, chunk_name, chunk_span, file_safe
from om_extract.places import GAZETTEER_BASE

# keys whose difference is expected and says nothing about parity
EXPECTED_DIFF = ("generated",)
EXAMPLES = 5


# -- rows ---------------------------------------------------------------------------------------------------------------
def ordered_bits(x: float) -> int:
  """A double as an integer whose order and differences are the doubles' order and ulp distance (-0.0 is 0)."""
  i = struct.unpack("<q", struct.pack("<d", float(x)))[0]
  return i if i >= 0 else -(i & 0x7FFFFFFFFFFFFFFF)


def ulps(a: float, b: float) -> int:
  """The number of representable doubles between `a` and `b` (0 when equal)."""
  return abs(ordered_bits(a) - ordered_bits(b))


def _is_nan(v: Any) -> bool:
  return isinstance(v, float) and math.isnan(v)


def _key_str(k: tuple) -> str:
  return ", ".join(str(x) for x in k)


def _group(rows: list[dict], keys: tuple[str, ...]) -> dict[tuple, list[dict]]:
  out: dict[tuple, list[dict]] = {}
  for r in rows:
    out.setdefault(tuple(r[k] for k in keys), []).append(r)
  return out


def compare_rows(engine: pa.Table, ref: pa.Table, keys: tuple[str, ...] | None = None) -> dict:
  """Compare two stats tables row by row, matched by `keys` (default `date`, plus `class` when the reference has it).

  Rows of one key are paired in file order (a duplicated key pairs its first rows with the other side's first rows,
  and the rest are missing or extra). Per column of the reference: `exact` (every paired value equal: `==`, both null,
  or both NaN), `n_diff`, and for a float column `max_abs` and `max_ulps` over the differing rows, plus the first
  difference. `exact` overall means the same keys, no duplicates unpaired and every column exact."""
  if keys is None:
    keys = ("date", "class") if "class" in ref.column_names else ("date",)
  er, rr = engine.to_pylist(), ref.to_pylist()
  ge, gr = _group(er, keys), _group(rr, keys)
  missing, extra, pairs = [], [], []
  for k in sorted(set(ge) | set(gr), key=lambda k: tuple(str(x) for x in k)):
    a, b = ge.get(k, []), gr.get(k, [])
    pairs += list(zip(a, b))
    missing += [k] * max(0, len(b) - len(a))
    extra += [k] * max(0, len(a) - len(b))
  cols: dict[str, dict] = {}
  for c in ref.column_names:
    if c not in engine.column_names:
      continue
    typ = ref.schema.field(c).type
    is_float = pa.types.is_floating(typ)
    n_diff, max_abs, max_u, max_rel, first = 0, 0.0, 0, 0.0, None
    for e, r in pairs:
      x, y = e[c], r[c]
      if x == y or (x is None and y is None) or (_is_nan(x) and _is_nan(y)):
        continue
      n_diff += 1
      if first is None:
        first = {"key": _key_str(tuple(r[k] for k in keys)), "engine": x, "ref": y}
      if is_float and x is not None and y is not None and not (_is_nan(x) or _is_nan(y)):
        max_abs = max(max_abs, abs(x - y))
        max_u = max(max_u, ulps(x, y))
        max_rel = max(max_rel, abs(x - y) / max(abs(x), abs(y)))
      elif is_float:
        max_abs = math.inf
    col = {"type": str(typ), "exact": n_diff == 0, "n_diff": n_diff}
    if is_float and n_diff:
      col.update({"max_abs": max_abs, "max_ulps": max_u, "max_rel": max_rel})
    if first is not None:
      col["first_diff"] = first
    cols[c] = col
  dup_e = {k: len(v) for k, v in ge.items() if len(v) > 1}
  dup_r = {k: len(v) for k, v in gr.items() if len(v) > 1}
  schema_diff = []
  for c in ref.column_names:
    if c not in engine.column_names:
      schema_diff.append(f"column {c} only in the reference")
    elif engine.schema.field(c).type != ref.schema.field(c).type:
      schema_diff.append(f"{c}: {engine.schema.field(c).type} (engine) vs {ref.schema.field(c).type} (reference)")
  schema_diff += [f"column {c} only in the engine" for c in engine.column_names if c not in ref.column_names]
  if engine.column_names != ref.column_names and not schema_diff:
    schema_diff.append(f"column order {engine.column_names} vs {ref.column_names}")
  exact = not missing and not extra and not schema_diff and all(v["exact"] for v in cols.values())
  keys_only_ref, keys_only_engine = set(gr) - set(ge), set(ge) - set(gr)
  return {
    "keys": list(keys), "rows_engine": engine.num_rows, "rows_ref": ref.num_rows, "paired": len(pairs),
    "missing_in_engine": len(missing), "missing_examples": [_key_str(k) for k in missing[:EXAMPLES]],
    "extra_in_engine": len(extra), "extra_examples": [_key_str(k) for k in extra[:EXAMPLES]],
    "keys_only_ref": len(keys_only_ref), "keys_only_engine": len(keys_only_engine),
    "duplicate_keys_engine": len(dup_e), "duplicate_keys_ref": len(dup_r),
    "duplicate_examples_ref": [_key_str(k) for k in list(dup_r)[:EXAMPLES]],
    "schema_equal": not schema_diff, "schema_diff": schema_diff, "columns": cols, "exact": exact,
  }


# the parity criterion (Ben, ledger 2026-10-23, week 1): the order-dependent sums of DuckDB's aggregates may differ by
# at most SUM_REL relative, |a - b| / max(|a|, |b|); every other column is `==` (date, n, min, max, p10, p90, class,
# pct_cells, the ids); the same keys, one row per key in the engine's file (a key the published file carries twice,
# the duplicated-date bug, is written once by the engine and is no failure); the same schema. byte identity under the
# same DuckDB with one thread is checked by `compare_bytes()`, not here: it holds only from the same chunk rows.
SUM_COLUMNS = ("mean", "mean_wt", "sd", "weight_sum", "weight", "frac_area")
SUM_REL = 1e-9


def verdict(cmp: dict) -> dict:
  """The criterion over `compare_rows()`: `{"pass": bool, "reasons": [why not], "sums_max_rel": float,
  "duplicate_keys_ref": n}`. Passes when the schema is the same, the keys are the same and the engine has one row per
  key, every column but `SUM_COLUMNS` is exact, and each `SUM_COLUMNS` column is within `SUM_REL` relative."""
  why = list(cmp["schema_diff"])
  if cmp["keys_only_ref"]:
    why.append(f"{cmp['keys_only_ref']} key(s) only in the published file (first {cmp['missing_examples'][:1]})")
  if cmp["keys_only_engine"]:
    why.append(f"{cmp['keys_only_engine']} key(s) only in the engine's file (first {cmp['extra_examples'][:1]})")
  if cmp["duplicate_keys_engine"]:
    why.append(f"{cmp['duplicate_keys_engine']} key(s) more than once in the engine's file")
  rel = 0.0
  for c, v in cmp["columns"].items():
    if v["exact"]:
      continue
    if c not in SUM_COLUMNS:
      why.append(f"{c} not exact ({column_verdict(v)})")
    elif "max_rel" not in v or math.isinf(v["max_abs"]):
      why.append(f"{c}: a null or NaN against a value ({v['n_diff']} rows)")
    elif v["max_rel"] > SUM_REL:
      why.append(f"{c}: max rel {v['max_rel']:.2g} > {SUM_REL:g}")
    else:
      rel = max(rel, v["max_rel"])
  return {"pass": not why, "reasons": why, "sums_max_rel": rel, "duplicate_keys_ref": cmp["duplicate_keys_ref"]}


def rows_verdict(cmp: dict) -> str:
  """`exact`; `within the criterion (sums max rel x[; n duplicated key(s) published, written once])` when `verdict()`
  passes; else `differs`."""
  if cmp["exact"]:
    return "exact"
  v = verdict(cmp)
  if not v["pass"]:
    return "differs"
  sums = f"sums max rel {v['sums_max_rel']:.1g}" if v["sums_max_rel"] else "sums exact"
  dup = f"; {v['duplicate_keys_ref']} duplicated key(s) published, written once" if v["duplicate_keys_ref"] else ""
  return f"within the criterion ({sums}{dup})"


def split_newer(engine: pa.Table, ref: pa.Table) -> tuple[pa.Table, pa.Table, Any]:
  """The engine's table cut at the published table's last `date`: `(window, newer, ref_last)`, where `window` holds
  the engine's rows dated on or before `ref_last` and `newer` the rows after it. A published table with no rows has no
  last date: every engine row stays in `window` (`ref_last` None), so an engine row there is a difference."""
  import pyarrow.compute as pc
  ref_last = pc.max(ref["date"]).as_py() if ref.num_rows else None
  if ref_last is None or engine.num_rows == 0:
    return engine, engine.slice(0, 0), ref_last
  keep = pc.less_equal(engine["date"], pa.scalar(ref_last, engine.schema.field("date").type))
  return engine.filter(keep), engine.filter(pc.invert(keep)), ref_last


# -- a reviewed change of the mask: the accept list ---------------------------------------------------------------------
# a new mask rule changes every date of a unit whose mask gains cells, so `verdict()` refuses it, as it must. a person
# who measured the change lists the unit with its cells and weight sum before and after, and `gate()` lets that one step
# through: `mask_change()` says what the files must show. the list is used only where the criterion fails.
ACCEPT_COLUMNS = ("dataset", "variable", "place", "cells_old", "cells_new", "weight_sum_old", "weight_sum_new")
# an optional last column (0.6.11): the days the published file lacks inside its window and the engine now has, because
# the server serves them since (Coral Reef Watch's 1996-04-03), comma separated; the unit's new file may add those days
ACCEPT_FILLED = "dates_filled"
ID_COLUMNS = ("dataset_id", "variable", "place_id")


def read_accept_list(path: str | Path) -> dict[str, dict]:
  """The accept list, a TSV with the header `ACCEPT_COLUMNS` (`#` lines are comments), as
  `{"<dataset>/<variable>/<place>": {"cells_old", "cells_new", "weight_sum_old", "weight_sum_new"}}`, with
  `"dates_filled"` (a set of dates) when the header ends with `ACCEPT_FILLED`. ValueError on another header, a malformed
  line, a unit listed twice, or a line that does not gain cells and weight: the list accepts nothing but a mask that
  gained cells, and the days its line names."""
  lines = [(i, ln.split("\t")) for i, ln in enumerate(Path(path).read_text().splitlines(), 1)
           if ln.strip() and not ln.startswith("#")]
  head = tuple(lines[0][1]) if lines else ()
  if head not in (ACCEPT_COLUMNS, (*ACCEPT_COLUMNS, ACCEPT_FILLED)):
    raise ValueError(f"{path}: the header is not {', '.join(ACCEPT_COLUMNS)}[, {ACCEPT_FILLED}] (tab separated)")
  filled = len(head) > len(ACCEPT_COLUMNS)
  out: dict[str, dict] = {}
  for i, f in lines[1:]:
    try:
      if filled and len(f) == len(ACCEPT_COLUMNS):
        f = [*f, ""]                    # no day filled on this line
      ds, var, place, c0, c1, w0, w1, *rest = f
      if len(rest) != int(filled):
        raise ValueError(f"expected {len(head)} values, got {len(f)}")
      e = {"cells_old": int(c0), "cells_new": int(c1), "weight_sum_old": float(w0), "weight_sum_new": float(w1)}
      if filled:
        e["dates_filled"] = {date.fromisoformat(d.strip()) for d in rest[0].split(",") if d.strip()}
    except ValueError as err:
      raise ValueError(f"{path}, line {i}: {err}") from None
    unit = f"{ds}/{var}/{place}"
    if unit in out:
      raise ValueError(f"{path}, line {i}: {unit} is listed twice")
    if not (0 < e["cells_old"] < e["cells_new"] and 0 < e["weight_sum_old"] < e["weight_sum_new"] < math.inf):
      raise ValueError(f"{path}, line {i}: {unit} does not gain cells and weight")
    out[unit] = e
  return out


def unit_of(t: pa.Table) -> str | None:
  """`<dataset>/<variable>/<place>` from a stats table's own identity columns; None unless each holds one value."""
  ids = [set(t[c].to_pylist()) if c in t.column_names else set() for c in ID_COLUMNS]
  return "/".join(str(v.pop()) for v in ids) if all(len(v) == 1 for v in ids) else None


def mask_change(engine: pa.Table, ref: pa.Table, entry: dict, mask_cells: tuple[int | None, int | None]) -> list[str]:
  """Why the engine's table is not the published one with the listed cells added to its mask (empty: it is).

  `entry` is the unit's line of the accept list, `mask_cells` what the (engine's, published) provenance says. All hold:

  - the masks are the listed ones: `mask_cells` is `cells_new` and `cells_old`. The tables cannot say it: `n` counts the
    cells with data, and a cell on land never has any. It is also why a line works once: the file it lets through has
    `cells_new` cells, so the next comparison is not from `cells_old`;
  - the same schema and ids, the same dates, no class lost, one row per key. A class may be new on a date both have (the
    gained cells can hold the only cell of a class). A date may be new when it fits in the gained cells (no more than
    the listed cells gained and their weight: they can hold the only data of a day, 0.6.10) or when the line names it in
    `dates_filled` (a day the published file lacks and the server serves since, 0.6.11);
  - no date has more cells (`n`; categorical: its sum over the classes) or more weight (`weight_sum`; `weight`) than its
    listed mask, and a date with data in every cell has the listed weight sum (`SUM_REL`);
  - every date gains between none and all of the listed cells and of their weight;
  - the cells it had are still there: a date that gains no cell meets the ordinary criterion; on the others `min` is not
    higher and `max` not lower, and (categorical) no class has fewer cells or less weight.

  `mean`, `mean_wt`, `sd`, `p10`, `p90`, `frac_area` and `pct_cells` of a date that gains cells are what the change is
  for: they are not compared."""
  import pyarrow.compute as pc
  why = [f"{who} provenance says {'no mask_cells' if got is None else f'{got} mask cells'}, the list {want}"
         for who, got, want in (("the engine's", mask_cells[0], entry["cells_new"]),
                                ("the published file's", mask_cells[1], entry["cells_old"])) if got != want]
  cat = "class" in ref.column_names
  weight = "weight" if cat else "weight_sum"
  rows = compare_rows(engine, ref)
  why += rows["schema_diff"]
  why += [f"no column {c}" for c in ("n", weight, *(() if cat else ("min", "max"))) if c not in ref.column_names]
  if why:
    return why
  why += [f"{c} differs" for c in ID_COLUMNS if c in rows["columns"] and not rows["columns"][c]["exact"]]
  if rows["duplicate_keys_engine"]:
    why.append(f"{rows['duplicate_keys_engine']} key(s) more than once in the engine's file")
  # the first row of a key the published file has twice, as compare_rows() pairs them
  new, old = ({k: v[0] for k, v in _group(t.to_pylist(), tuple(rows["keys"])).items()} for t in (engine, ref))
  dates_new, dates_old = {k[0] for k in new}, {k[0] for k in old}

  def totals(t):
    out: dict[Any, list] = {}
    for k, r in t.items():
      d = out.setdefault(k[0], [0, 0.0])
      d[0], d[1] = d[0] + r["n"], d[1] + r[weight]
    return out

  tn, to = totals(new), totals(old)
  tol = SUM_REL * entry["weight_sum_new"]
  gain_n, gain_w = entry["cells_new"] - entry["cells_old"], entry["weight_sum_new"] - entry["weight_sum_old"]
  # a date only the engine has is the mask's when the gained cells alone can hold it
  filled = entry.get("dates_filled") or set()
  added = sum(not (d in filled or (tn[d][0] <= gain_n and tn[d][1] <= gain_w + tol)) for d in dates_new - dates_old)
  for what, n in (("date(s) lost", len(dates_old - dates_new)), ("date(s) added", added),
                  ("class(es) lost on a date", sum(k not in new and k[0] in dates_new for k in old))):
    if n:
      why.append(f"{n} {what}")
  for who, tot, cells, wsum in (("published", to, entry["cells_old"], entry["weight_sum_old"]),
                                ("new", tn, entry["cells_new"], entry["weight_sum_new"])):
    bad = sum(n > cells or w > wsum + tol or (n == cells and w < wsum - tol) for n, w in tot.values())
    if bad:
      why.append(f"{bad} {who} date(s) do not fit the listed {cells} cells of weight {wsum:.6g}")
  both = dates_new & dates_old
  bad = sum(not (0 <= tn[d][0] - to[d][0] <= gain_n and -tol <= tn[d][1] - to[d][1] <= gain_w + tol) for d in both)
  if bad:
    why.append(f"{bad} date(s) do not gain 0 to {gain_n} cells of weight 0 to {gain_w:.6g}")
  same = pa.array([d for d in both if tn[d][0] == to[d][0]], ref.schema.field("date").type)
  v = verdict(compare_rows(*(t.filter(pc.is_in(t["date"], value_set=same)) for t in (engine, ref))))
  if not v["pass"]:
    why.append(f"on the {len(same)} date(s) that gain no cell: " + ", ".join(v["reasons"]))

  def lost(a, b):
    if cat:
      return a["n"] < b["n"] or a[weight] < b[weight] - tol
    return a["min"] > b["min"] or a["max"] < b["max"]
  bad = len({k[0] for k in new.keys() & old.keys() if lost(new[k], old[k])})
  if bad:
    how = "a class with fewer" if cat else "a higher min or a lower max"
    why.append(f"{bad} date(s) without the published cells ({how})")
  return why


def gate(engine: pa.Table, ref: pa.Table | None, allow_newer: bool = False, accept: dict[str, dict] | None = None,
         mask_cells: tuple[int | None, int | None] = (None, None), filled: Iterable[str] = ()) -> dict:
  """The publish gate over two stats tables: may the engine's table replace the published one?

  - no published table (`ref` None): the first publish, PASS;
  - else `verdict()` of `compare_rows()`. With `allow_newer`, the engine caught up: its rows dated after the published
    table's last date are set aside first (`split_newer()`) and listed as `newer_dates`, and the rest must meet the
    criterion, so a key only in the engine's table on or before that date (a middle day the published table lacks)
    still fails, and so does any key only in the published table (a day the engine lost).
  - with `filled` (days, yyyy-mm-dd), the engine's rows of a named day the published table lacks are set aside too and
    listed as `filled_dates`: a day the server came to serve after the published file was made (Coral Reef Watch's
    1996-04-03), which a fresh fetch adds inside the published window. A day not named still fails as a key only in the
    engine's table, and a named day the published table has is compared as any other.
  - with `accept` (`read_accept_list()`), a unit that fails passes all the same when it is listed and the two tables
    show the listed change of the mask and nothing else (`mask_change()`; `mask_cells` from the two provenances). A unit
    that passes the criterion or is not listed has the same verdict as without the list.

  Returns `{"pass", "reasons", "first_publish", "allow_newer", "ref_last", "newer_rows", "newer_dates", "rows"
  (compare_rows() or None), "verdict" (verdict() or the first publish's), "rows_verdict", "accept" (None when the list
  was not needed, else `{"unit", "listed", "accepted"}`)}`."""
  if ref is None:
    v = {"pass": True, "reasons": [], "sums_max_rel": 0.0, "duplicate_keys_ref": 0}
    return {"pass": True, "reasons": [], "first_publish": True, "allow_newer": allow_newer, "ref_last": None,
            "newer_rows": 0, "newer_dates": [], "rows": None, "verdict": v, "accept": None,
            "rows_verdict": f"first publish (no published file; the engine's {engine.num_rows} rows)", "filled_dates": []}
  if allow_newer:
    win, newer, ref_last = split_newer(engine, ref)
  else:
    win, newer, ref_last = engine, engine.slice(0, 0), None
  fd: list[str] = []
  named = {str(d)[:10] for d in filled}
  if named:
    have = {str(d)[:10] for d in ref["date"].to_pylist()}
    days = [str(d)[:10] for d in win["date"].to_pylist()]
    out = [d in named and d not in have for d in days]
    if any(out):
      fd = sorted({d for d, o in zip(days, out) if o})
      win = win.filter(pa.array([not o for o in out]))
  rows = compare_rows(win, ref)
  v = verdict(rows)
  nd = sorted({str(d) for d in newer["date"].to_pylist()}) if newer.num_rows else []
  rv = rows_verdict(rows)
  acc = None
  if accept is not None and not v["pass"]:
    unit = unit_of(engine)
    entry = accept.get(unit)
    acc = {"unit": unit, "listed": entry is not None, "accepted": False}
    if entry:
      why = mask_change(win, ref, entry, mask_cells)
      acc["accepted"] = not why
      if why:
        v = {**v, "reasons": v["reasons"] + [f"not the listed mask change: {w}" for w in why]}
      else:
        v = {**v, "pass": True, "reasons": []}
        rv = (f"the mask change accepted by the list ({entry['cells_old']} -> {entry['cells_new']} cells, weight "
              f"{entry['weight_sum_old']:.6g} -> {entry['weight_sum_new']:.6g})")
  if fd:
    rv += f"; {len(fd)} filled date(s) the published file lacks ({', '.join(fd)}" + (")" if v["pass"] else ", set aside)")
  if nd:
    span = nd[0] if len(nd) == 1 else f"{nd[0]}..{nd[-1]}"
    rv += (f"; {len(nd)} newer date(s) after the published {ref_last} ({span}"
           + (", the engine caught up)" if v["pass"] else ", set aside)"))
  return {"pass": v["pass"], "reasons": v["reasons"], "first_publish": False, "allow_newer": allow_newer,
          "ref_last": None if ref_last is None else str(ref_last), "newer_rows": newer.num_rows, "newer_dates": nd,
          "rows": rows, "verdict": v, "rows_verdict": rv, "accept": acc, "filled_dates": fd}


def provenance_mask_cells(parquet: str | Path) -> int | None:
  """`mask_cells` of the provenance beside a stats file (`x.parquet`: `x.provenance.json`); None without one."""
  try:
    return json.loads(Path(str(parquet).removesuffix(".parquet") + ".provenance.json").read_text())["mask_cells"]
  except (OSError, ValueError, KeyError, TypeError):
    return None


def compare_files(engine_path: str | Path, ref_path: str | Path | None, allow_newer: bool = False,
                  accept: dict[str, dict] | None = None, filled: Iterable[str] = ()) -> dict:
  """Two stats files by the gate (`gate()`): `rows` (`compare_rows()`), `verdict` (`verdict()`), `rows_verdict`,
  `newer_dates` and `bytes` (`compare_bytes()` of the whole files). `ref_path` None is the first publish (no
  published file): PASS, no rows or bytes compared. With `accept` (`read_accept_list()`) the mask of each file is read
  from the provenance beside it (`provenance_mask_cells()`)."""
  cells = (None, None)
  if accept is not None and ref_path is not None:
    cells = (provenance_mask_cells(engine_path), provenance_mask_cells(ref_path))
  ref = None if ref_path is None else pq.read_table(ref_path)
  g = gate(pq.read_table(engine_path), ref, allow_newer, accept, cells, filled)
  rows_exact = g["rows"]["exact"] and not g["newer_rows"] and not g["filled_dates"] if g["rows"] else None
  return {"engine": str(engine_path), "ref": None if ref_path is None else str(ref_path), **g,
          "bytes": None if ref_path is None else compare_bytes(engine_path, ref_path, rows_exact=rows_exact)}


def verdict_line(res: dict) -> str:
  """The one line a workflow prints: `verdict: PASS -> <rows verdict>` or `verdict: FAIL -> <rows verdict>: <reasons>`."""
  v = res["verdict"]
  return (f"verdict: {'PASS' if v['pass'] else 'FAIL'} -> {res['rows_verdict']}"
          + ("" if v["pass"] else ": " + "; ".join(v["reasons"])))


def compare_text(res: dict) -> str:
  """`compare_files()` as text: the window, the rows, one line per column, the bytes, the verdict."""
  v, b = res["verdict"], res["bytes"]
  lines = [f"{res['engine']}  vs  {res['ref'] or '(no published file)'}"]
  if res.get("first_publish"):
    lines.append(verdict_line(res))
    return "\n".join(lines)
  r = res["rows"]
  if res.get("allow_newer"):
    lines.append(f"window: the published file ends {res['ref_last']}; {res['newer_rows']} engine row(s) after it, "
                 f"{len(res['newer_dates'])} date(s) set aside" + (f" ({', '.join(res['newer_dates'][:EXAMPLES])}"
                 + (", ..." if len(res["newer_dates"]) > EXAMPLES else "") + ")" if res["newer_dates"] else ""))
  if res.get("filled_dates"):
    lines.append(f"filled: {len(res['filled_dates'])} date(s) the published file lacks, named by --allow-filled "
                 f"({', '.join(res['filled_dates'])})")
  lines.append(f"rows: {r['rows_engine']} vs {r['rows_ref']}, {r['paired']} paired, keys only published "
               f"{r['keys_only_ref']}, only engine {r['keys_only_engine']}, duplicated keys published "
               f"{r['duplicate_keys_ref']}, engine {r['duplicate_keys_engine']}")
  w = max([len(c) for c in r["columns"]] + [6])
  lines += [f"  {c:<{w}}  {column_verdict(col)}" for c, col in r["columns"].items()]
  lines.append(f"bytes: {'equal' if b['equal'] else 'differ'} ({b['bytes_engine']} vs {b['bytes_ref']})"
               + ("" if b["equal"] else f": {'; '.join(b['reasons'])}"))
  if res.get("accept"):
    a = res["accept"]
    lines.append(f"accept list: {a['unit']} is {'listed' if a['listed'] else 'not listed'}")
  lines.append(f"verdict: {'PASS' if v['pass'] else 'FAIL'} -> {res['rows_verdict']}"
               + ("" if v["pass"] else "\n  " + "\n  ".join(v["reasons"])))
  return "\n".join(lines)


def column_verdict(col: dict) -> str:
  """One column's verdict: `exact`, or the largest difference (`max 7.1e-15 (2 ulp), 43 rows`)."""
  if col["exact"]:
    return "exact"
  if "max_ulps" in col:
    return f"max {col['max_abs']:.2g} ({col['max_ulps']} ulp), {col['n_diff']} rows"
  return f"{col['n_diff']} rows differ"


# -- provenance and item ------------------------------------------------------------------------------------------------
def _describe(a: Any, b: Any) -> dict:
  if isinstance(a, list) and isinstance(b, list):
    i = next((i for i, (x, y) in enumerate(zip(a, b)) if x != y), min(len(a), len(b)))
    d = {"len_engine": len(a), "len_ref": len(b), "first_diff_index": i}
    if i < len(a):
      d["engine"] = a[i]
    if i < len(b):
      d["ref"] = b[i]
    return d
  if isinstance(a, str) and isinstance(b, str) and (len(a) > 200 or len(b) > 200):
    i = next((i for i, (x, y) in enumerate(zip(a, b)) if x != y), min(len(a), len(b)))
    return {"len_engine": len(a), "len_ref": len(b), "first_diff_index": i, "engine": a[max(0, i - 40):i + 40],
            "ref": b[max(0, i - 40):i + 40]}
  return {"engine": a, "ref": b}


def compare_provenance(engine: dict, ref: dict, expected: tuple[str, ...] = EXPECTED_DIFF) -> dict:
  """Key by key: `equal` (the keys whose values are equal), `differ` (key -> how: both values, or for a list its
  lengths and first differing element), `only_engine` / `only_ref`, and `key_order_equal`. `expected` keys (the
  `generated` time) are listed in `expected_diff` instead of `differ`."""
  equal, differ, exp = [], {}, {}
  for k in ref:
    if k not in engine:
      continue
    if engine[k] == ref[k]:
      equal.append(k)
    elif k in expected:
      exp[k] = _describe(engine[k], ref[k])
    else:
      differ[k] = _describe(engine[k], ref[k])
  return {"equal": equal, "differ": differ, "expected_diff": exp,
          "only_engine": [k for k in engine if k not in ref], "only_ref": [k for k in ref if k not in engine],
          "key_order_equal": [k for k in engine if k in ref] == [k for k in ref if k in engine]}


# item property -> provenance key (stac.ts buildItem): the item states these from the provenance
ITEM_KEYS = {
  "start_datetime": "start_datetime", "end_datetime": "end_datetime", "table:row_count": "rows",
  "erddap-places:place_id": "place_id", "erddap-places:dataset_id": "dataset_id",
  "erddap-places:variable": "variable", "erddap-places:record_start": "record_start",
  "erddap-places:categorical": "categorical", "erddap-places:mask_cells": "mask_cells",
  "erddap-places:lobes": "lobes", "erddap-places:griddap_url_templates": "griddap_url_templates",
  "erddap-places:griddap_requests": "griddap_requests", "created": "generated",
}


def compare_item(item: dict, prov: dict) -> dict:
  """The published item's properties against the engine's provenance (`ITEM_KEYS`): `equal`, `differ` (both values;
  `created` vs `generated` is expected to differ and is listed under `expected_diff`)."""
  props = item.get("properties") or {}
  equal, differ, exp = [], {}, {}
  for ik, pk in ITEM_KEYS.items():
    if ik not in props or pk not in prov:
      continue
    if props[ik] == prov[pk]:
      equal.append(ik)
    elif pk in EXPECTED_DIFF:
      exp[ik] = _describe(prov[pk], props[ik])
    else:
      differ[ik] = _describe(prov[pk], props[ik])
  return {"equal": equal, "differ": differ, "expected_diff": exp}


# -- bytes --------------------------------------------------------------------------------------------------------------
def compare_bytes(engine_path: str | Path, ref_path: str | Path, rows_exact: bool | None = None) -> dict:
  """Whether two parquet files are byte for byte equal, and if not, why: the writer (`created_by`), the row groups,
  the row count, the schema, the key-value metadata, the codecs, and (`rows_exact` False) the values."""
  a, b = Path(engine_path).read_bytes(), Path(ref_path).read_bytes()
  out = {"equal": a == b, "bytes_engine": len(a), "bytes_ref": len(b), "reasons": []}
  if a == b:
    return out
  ma, mb = pq.ParquetFile(engine_path).metadata, pq.ParquetFile(ref_path).metadata
  out.update({"created_by_engine": ma.created_by, "created_by_ref": mb.created_by,
              "row_groups_engine": ma.num_row_groups, "row_groups_ref": mb.num_row_groups})
  r = out["reasons"]
  if ma.created_by != mb.created_by:
    r.append(f"writer: {ma.created_by} vs {mb.created_by}")
  if ma.num_row_groups != mb.num_row_groups:
    r.append(f"row groups: {ma.num_row_groups} vs {mb.num_row_groups}")
  if ma.num_rows != mb.num_rows:
    r.append(f"rows: {ma.num_rows} vs {mb.num_rows}")
  if not ma.schema.equals(mb.schema):
    sa, sb = ma.schema, mb.schema
    how = []
    for i in range(min(len(sa), len(sb))):
      ca, cb = sa.column(i), sb.column(i)
      if ca.name != cb.name or ca.physical_type != cb.physical_type or str(ca.logical_type) != str(cb.logical_type):
        how.append(f"{ca.name}: {ca.physical_type} {ca.logical_type} vs {cb.name}: {cb.physical_type} {cb.logical_type}")
      elif ca.max_definition_level != cb.max_definition_level:
        rep = {0: "required", 1: "optional"}
        how.append(f"{ca.name} {rep.get(ca.max_definition_level, ca.max_definition_level)} vs "
                   f"{rep.get(cb.max_definition_level, cb.max_definition_level)}")
    if len(sa) != len(sb):
      how.append(f"{len(sa)} vs {len(sb)} columns")
    r.append("parquet schema: " + ("; ".join(how) or "differs"))
  if (ma.metadata or {}) != (mb.metadata or {}):
    r.append("key-value metadata differs")
  def codecs(m):
    return sorted({m.row_group(i).column(j).compression for i in range(m.num_row_groups) for j in range(m.num_columns)})
  if codecs(ma) != codecs(mb):
    r.append(f"codecs: {codecs(ma)} vs {codecs(mb)}")
  if rows_exact is False:
    r.append("values differ (see rows)")
  if not r:
    r.append("same writer, row groups, schema and values: the encoded pages differ")
  return out


# -- chunks -------------------------------------------------------------------------------------------------------------
def reference_key_dir(ref_root: str | Path, dataset_id: str, variable: str, place_id: str) -> Path | None:
  """The runner store's key directory of a place: the one under `<root>/<dataset>/<variable>/<place>/` (when stale
  keys remain, the most recently modified)."""
  d = Path(ref_root) / dataset_id / variable / file_safe(place_id)
  if not d.is_dir():
    return None
  keys = [p for p in d.iterdir() if p.is_dir()]
  return max(keys, key=lambda p: p.stat().st_mtime) if keys else None


def seed_chunks(ref_dir: Path, dest: Path, fetch_mode: str) -> tuple[list[str], list[str]]:
  """Prepare the engine's store from the runner's (read only): returns `(names, copied)`. `names` are the runner's
  chunk names, which the engine plans from so its slices are the runner's. `fetch_mode` says which chunks the engine
  computes itself: `all` (none copied), `none` (every chunk copied), `last:N` (all but the newest N copied)."""
  names = ChunkStore.listing(ref_dir)
  spans = sorted((chunk_span(n), n) for n in names if chunk_span(n))
  if fetch_mode == "all":
    keep: list[str] = []
  elif fetch_mode == "none":
    keep = [n for _, n in spans]
  elif fetch_mode.startswith("last:"):
    k = int(fetch_mode.split(":", 1)[1])
    keep = [n for _, n in spans[:max(0, len(spans) - k)]]
  else:
    raise ValueError(f"fetch mode {fetch_mode!r}: all, none or last:N")
  dest.mkdir(parents=True, exist_ok=True)
  copied = []
  for n in keep:
    if not (dest / n).exists():
      shutil.copyfile(ref_dir / n, dest / n)
    copied.append(n)
  return names, copied


def compare_chunks(fetched: list[tuple[str, str]], engine_dir: Path, ref_dir: Path | None) -> dict:
  """Every chunk the engine fetched against the runner's chunk of the same name: how many were compared, how many
  are exact, and per column the largest difference over them."""
  if ref_dir is None:
    return {"compared": 0}
  compared, exact, cols, rows_diff = 0, 0, {}, []
  for s, e in fetched:
    n = chunk_name(s, e)
    a, b = engine_dir / n, ref_dir / n
    if not (a.exists() and b.exists()):
      continue
    c = compare_rows(pq.read_table(a), pq.read_table(b))
    compared += 1
    exact += c["exact"]
    if c["missing_in_engine"] or c["extra_in_engine"]:
      rows_diff.append(n)
    for k, v in c["columns"].items():
      w = cols.setdefault(k, {"exact": True, "n_diff": 0, "max_abs": 0.0, "max_ulps": 0, "max_rel": 0.0})
      w["exact"] &= v["exact"]
      w["n_diff"] += v["n_diff"]
      w["max_abs"] = max(w["max_abs"], v.get("max_abs", 0.0))
      w["max_ulps"] = max(w["max_ulps"], v.get("max_ulps", 0))
      w["max_rel"] = max(w["max_rel"], v.get("max_rel", 0.0))
  return {"compared": compared, "exact": exact, "rows_differ": rows_diff, "columns": cols}


# -- the run ------------------------------------------------------------------------------------------------------------
def _is_url(s: str | Path) -> bool:
  return str(s).startswith(("http://", "https://"))


def _get(base: str | Path, rel: str, http: Callable[[str], bytes]) -> bytes:
  if _is_url(base):
    return http(f"{str(base).rstrip('/')}/{rel}")
  return (Path(base) / rel).read_bytes()


def item_id(dataset_id: str, variable: str, place_id: str) -> str:
  """The stats item id (stac.ts `itemId()`): never a colon."""
  return f"{dataset_id}_{variable}_{place_id.replace(':', '-')}"


def fetch_reference(dataset_id: str, variable: str, place_id: str, dest: str | Path, *,
                    base: str | Path = GAZETTEER_BASE, http: Callable[[str], bytes] | None = None) -> dict:
  """Download the published parquet, provenance and item of a place to `dest`; returns their paths."""
  from om_extract.readers.erddap import make_fetch
  http = http or make_fetch(timeout_s=120, attempts=3, backoff_s=5)
  dest = Path(dest)
  dest.mkdir(parents=True, exist_ok=True)
  stem = f"stats/{dataset_id}/{variable}/{file_safe(place_id)}"
  paths = {"parquet": dest / f"{file_safe(place_id)}.parquet",
           "provenance": dest / f"{file_safe(place_id)}.provenance.json",
           "item": dest / f"{item_id(dataset_id, variable, place_id)}.json"}
  paths["parquet"].write_bytes(_get(base, f"{stem}.parquet", http))
  paths["provenance"].write_bytes(_get(base, f"{stem}.provenance.json", http))
  paths["item"].write_bytes(_get(base, f"stats/items/{item_id(dataset_id, variable, place_id)}.json", http))
  return paths


def run_parity(dataset_id: str, variable: str, place_id: str, out: str | Path, *, chunks: str | Path | None = None,
               base: str | Path = GAZETTEER_BASE, coll: str | None = None, reference_chunks: str | Path | None = None,
               fetch_mode: str = "all", window_mode: str = "published", fetch: Callable[[str], bytes] | None = None,
               http: Callable[[str], bytes] | None = None, sleep: Callable[[float], None] = _time.sleep,
               log: Callable[[str], None] | None = None, threads: int | None = 1,
               parity_name: str = "parity.json") -> dict:
  """Run the engine for one place and compare it with the published file; write `<out>/<parity_name>`, return it.

  `base` is the gazetteer (`https://storage.oceanmetrics.io/gazetteer`, or a local copy): the collection is
  `<base>/erddap/<dataset>/collection.json`, the place `<base>/<coll>/places.parquet` (`coll` default:
  `places.default_coll(place_id)`), the reference `<base>/stats/...`. `chunks` is the engine's store (default
  `<out>/chunks`). `reference_chunks` is the runner's store, read only: the engine plans from its chunk names,
  `fetch_mode` says which chunks it computes itself (`all`, `none`, `last:N`, `seed_chunks()`), and every fetched chunk
  is compared with the runner's. `window_mode` `published` pins the window to the published provenance's
  `start_date`..`end_date`; `live` takes `window(ext, 'all')`. `fetch` serves ERDDAP, `http` the bucket (both default
  to HTTP)."""
  from om_extract.engine import extract, provenance_text, stats_provenance
  from om_extract.places import place_geometry
  from om_extract.readers.erddap import make_fetch

  out = Path(out)
  say = log or (lambda _: None)
  http = http or make_fetch(timeout_s=120, attempts=3, backoff_s=5)
  started = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
  t_start = _time.monotonic()
  ref = fetch_reference(dataset_id, variable, place_id, out / "ref", base=base, http=http)
  ref_prov = json.loads(ref["provenance"].read_text())
  ref_item = json.loads(ref["item"].read_text())
  collection = json.loads(_get(base, f"erddap/{dataset_id}/collection.json", http))
  wkb = place_geometry(place_id, coll, base)
  t0, t1 = (ref_prov["start_date"], ref_prov["end_date"]) if window_mode == "published" else (None, None)

  store = Path(chunks) if chunks else out / "chunks"
  ref_dir = reference_key_dir(reference_chunks, dataset_id, variable, place_id) if reference_chunks else None
  names, copied = None, []
  if ref_dir is not None:
    dest = ChunkStore(store).dir_for(dataset_id, variable, place_id, ref_dir.name)
    names, copied = seed_chunks(ref_dir, dest, fetch_mode)
  engine_dir = out / "engine"
  engine_dir.mkdir(parents=True, exist_ok=True)
  t_engine = _time.monotonic()
  x = extract(collection, place_id, wkb, variable, t0, t1, chunks=store,
              stats_path=engine_dir / f"{file_safe(place_id)}.parquet", existing=names, fetch=fetch, sleep=sleep,
              log=say, threads=threads)
  engine_s = _time.monotonic() - t_engine
  prov = stats_provenance(x)
  (engine_dir / f"{file_safe(place_id)}.provenance.json").write_text(provenance_text(prov))

  rows = compare_rows(pq.read_table(x.stats_path), pq.read_table(ref["parquet"]))
  res = {
    "dataset_id": dataset_id, "variable": variable, "place_id": place_id, "started": started,
    "window": [x.start_date, x.end_date], "window_mode": window_mode, "live_extent_end": x.extent_end,
    "published_window": [ref_prov.get("start_date"), ref_prov.get("end_date")],
    "published_generated": ref_prov.get("generated"),
    "mask_key": x.mask_key, "reference_key": ref_dir.name if ref_dir else None,
    "mask_key_equal": (x.mask_key == ref_dir.name) if ref_dir else None,
    "chunk_days": x.chunk_days, "slices": len(x.chunks_at or []), "fetched": len(x.fetched),
    "requests_fetched": len(x.fetched) * x.lobes, "copied_from_reference": len(copied), "fetch_mode": fetch_mode,
    "rows_verdict": rows_verdict(rows), "verdict": verdict(rows), "rows": rows,
    "provenance": compare_provenance(prov, ref_prov),
    "bytes": compare_bytes(x.stats_path, ref["parquet"], rows_exact=rows["exact"]),
    "item": compare_item(ref_item, prov),
    # every chunk the engine computed itself (this try or an earlier one), not only this try's fetches
    "chunks": compare_chunks([sl for sl in _slices(x) if chunk_name(*sl) not in set(copied)],
                             Path(x.chunk_dir), ref_dir),
    "engine_seconds": round(engine_s, 1), "total_seconds": round(_time.monotonic() - t_start, 1),
    "duckdb": _duckdb_version(),
  }
  (out / parity_name).write_text(json.dumps(res, indent=2, default=str) + "\n")
  return res


def _slices(x) -> list[tuple[str, str]]:
  """The (start, end) days of a chunked extraction's slices, from its chunk directory's names in plan order."""
  return [sp for sp in (chunk_span(n) for n in ChunkStore.listing(Path(x.chunk_dir))) if sp]


def _duckdb_version() -> str:
  import duckdb
  return duckdb.__version__


def verdict_table(res: dict) -> str:
  """The verdict as text: one line per column, then the provenance, bytes, item and chunk lines."""
  r = res["rows"]
  lines = [f"{res['place_id']}  {res['dataset_id']}/{res['variable']}  window {res['window'][0]}..{res['window'][1]}"
           f"  (live extent end {res.get('live_extent_end')})",
           f"rows: {r['rows_engine']} engine, {r['rows_ref']} published, {r['paired']} paired, "
           f"{r['missing_in_engine']} missing, {r['extra_in_engine']} extra, "
           f"{r['duplicate_keys_ref']} duplicated keys published, {r['duplicate_keys_engine']} in the engine"
           f"  -> {res['rows_verdict']}"]
  w = max([len(c) for c in r["columns"]] + [6])
  for c, v in r["columns"].items():
    lines.append(f"  {c:<{w}}  {column_verdict(v)}")
  p = res["provenance"]
  lines.append(f"provenance: {len(p['equal'])} keys equal; differ: {', '.join(p['differ']) or 'none'}"
               f"; expected: {', '.join(p['expected_diff']) or 'none'}"
               + (f"; only engine: {', '.join(p['only_engine'])}" if p["only_engine"] else "")
               + (f"; only published: {', '.join(p['only_ref'])}" if p["only_ref"] else ""))
  b = res["bytes"]
  lines.append(f"bytes: {'equal' if b['equal'] else 'differ'} ({b['bytes_engine']} vs {b['bytes_ref']})"
               + ("" if b["equal"] else f": {'; '.join(b['reasons'])}"))
  it = res["item"]
  lines.append(f"item: {len(it['equal'])} properties equal; differ: {', '.join(it['differ']) or 'none'}")
  ch = res["chunks"]
  if ch.get("compared"):
    bad = {k: v for k, v in ch["columns"].items() if not v["exact"]}
    lines.append(f"chunks: mask key {'equal' if res['mask_key_equal'] else 'DIFFERS'} ({res['mask_key']}); "
                 f"{ch['compared']} fetched chunk(s) compared, {ch['exact']} exact"
                 + (f"; differ: " + ", ".join(f"{k} max {v['max_abs']:.2g} ({v['max_ulps']} ulp)" for k, v in bad.items())
                    if bad else ""))
  elif res.get("reference_key"):
    lines.append(f"chunks: mask key {'equal' if res['mask_key_equal'] else 'DIFFERS'} ({res['mask_key']})")
  lines.append(f"fetched {res['fetched']} chunk(s) ({res['requests_fetched']} request(s)) of {res['slices']}, "
               f"{res['copied_from_reference']} copied from the reference; engine {res['engine_seconds']} s")
  return "\n".join(lines)


def summary_markdown(results: list[dict], title: str = "Parity: engine vs erddap-places") -> str:
  """One table row per (variable, place): rows, the verdict, the columns that differ, provenance keys that differ,
  bytes, the chunks compared, the time; a failed place shows its error."""
  out = [f"# {title}", "", "| variable | place | rows engine / published | verdict | columns not exact | "
         "provenance differs | bytes | fetched chunks exact | engine s |", "|---|---|---|---|---|---|---|---|---|"]
  for r in results:
    if "error" in r:
      out.append(f"| {r['variable']} | {r['place_id']} | | error: {r['error']} | | | | | |")
      continue
    rows = r["rows"]
    bad = ", ".join(f"{k} ({column_verdict(v)})" for k, v in rows["columns"].items() if not v["exact"]) or "none"
    ch = r["chunks"]
    chs = f"{ch['exact']}/{ch['compared']}" if ch.get("compared") else "-"
    out.append(f"| {r['variable']} | {r['place_id']} | {rows['rows_engine']} / {rows['rows_ref']} | {r['rows_verdict']} | "
               f"{bad} | {', '.join(r['provenance']['differ']) or 'none'} | "
               f"{'equal' if r['bytes']['equal'] else 'differ'} | {chs} | {r['engine_seconds']} |")
  return "\n".join(out) + "\n"


# rests between the tries of one place (schedule.ts REST_MS: 10, 30, 60, 120 min) and tries in a row without a new
# chunk (targets.ts MAX_ATTEMPTS)
REST_S = (600, 1800, 3600, 7200)
MAX_ATTEMPTS = 3


def run_batch(dataset_id: str, variables: list[str], place_ids: list[str], out: str | Path, *,
              rest_s: tuple[float, ...] = REST_S, attempts: int = MAX_ATTEMPTS,
              sleep: Callable[[float], None] = _time.sleep, log: Callable[[str], None] | None = None,
              **kw) -> list[dict]:
  """`run_parity()` for every variable x place: work in `<out>/<variable>/<place>/`, the result in
  `<out>/<variable>/parity_<place>.json`, and `<out>/summary.md` rewritten after each place. A place that fails is
  tried again after a rest (`rest_s`), up to `attempts` tries in a row that finish no new chunk (the chunk store keeps
  what a failed try finished, as the runner's schedule does); then it is recorded with its error and the batch goes on."""
  say = log or (lambda _: None)
  out = Path(out)
  results: list[dict] = []
  for var in variables:
    for pid in place_ids:
      work = out / var / file_safe(pid)
      tries, fails = 0, 0
      while True:
        tries += 1
        t = _time.monotonic()
        before = chunk_count(kw.get("chunks") or work / "chunks", dataset_id, var, pid)
        try:
          say(f"== {var} {pid} (try {tries})")
          res = run_parity(dataset_id, var, pid, work, sleep=sleep, log=say,
                           parity_name=f"../parity_{file_safe(pid)}.json", **kw)
          res["tries"] = tries
          (out / var / f"parity_{file_safe(pid)}.json").write_text(json.dumps(res, indent=2, default=str) + "\n")
          say(verdict_table(res))
          break
        except Exception as e:  # noqa: BLE001 - a failed place is recorded and the batch goes on
          after = chunk_count(kw.get("chunks") or work / "chunks", dataset_id, var, pid)
          fails = 0 if after > before else fails + 1
          say(f"   !! {var} {pid} failed after {_time.monotonic() - t:.0f} s: {e}")
          if fails >= attempts:
            res = {"dataset_id": dataset_id, "variable": var, "place_id": pid, "error": str(e).splitlines()[0],
                   "tries": tries}
            (out / var / f"parity_{file_safe(pid)}.json").write_text(json.dumps(res, indent=2) + "\n")
            break
          wait = rest_s[min(fails - 1, len(rest_s) - 1)] if fails else rest_s[0]
          say(f"   resting {wait:.0f} s before try {tries + 1}")
          sleep(wait)
      results.append(res)
      (out / "summary.md").write_text(summary_markdown(results))
  return results


def run_with_tries(fn: Callable[[], dict], attempts: int = MAX_ATTEMPTS, *, rest_s: tuple[float, ...] = REST_S,
                   sleep: Callable[[float], None] = _time.sleep, log: Callable[[str], None] | None = None,
                   progress: Callable[[], int] | None = None) -> dict:
  """`fn()` until it returns, resting `rest_s` between tries (the n-th failure in a row rests the n-th rest). With
  `progress` (a count of finished chunks), a try that finished chunks resets the count, as the runner's schedule
  does; the last failure is raised after `attempts` tries in a row without progress."""
  say = log or (lambda _: None)
  fails, tries = 0, 0
  while True:
    before = progress() if progress else 0
    tries += 1
    try:
      return fn()
    except Exception as e:  # noqa: BLE001 - retried, then re-raised
      after = progress() if progress else 0
      fails = 0 if after > before else fails + 1
      if fails >= attempts:
        raise
      wait = rest_s[min(max(fails - 1, 0), len(rest_s) - 1)]
      say(f"   !! try {tries} failed: {e}; resting {wait:.0f} s")
      sleep(wait)


def chunk_count(root: str | Path, dataset_id: str, variable: str, place_id: str) -> int:
  d = Path(root) / dataset_id / variable / file_safe(place_id)
  return sum(len(ChunkStore.listing(k)) for k in d.iterdir() if k.is_dir()) if d.is_dir() else 0
