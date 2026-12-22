"""om_extract.parity: the comparisons on synthetic tables, and the harness end to end on a local gazetteer copy and a
synthetic ERDDAP (no network)."""
import datetime as dt
import json
import math

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from fixtures_chunks import FakeErddap
from fixtures_engine import collection, wkb
from om_extract.engine import extract, provenance_text, stats_provenance
from om_extract.cli import main
from om_extract.parity import (ITEM_KEYS, SUM_REL, column_verdict, compare_bytes, compare_chunks, compare_files,
                               compare_item, gate, split_newer, verdict_line, compare_provenance, compare_rows, reference_key_dir, rows_verdict,
                               read_accept_list, run_batch, run_parity, run_with_tries, seed_chunks, summary_markdown, ulps, verdict,
                               verdict_table)

D = [dt.date(2026, 1, d) for d in (1, 2, 3)]


def table(dates=D, mean=(1.0, 2.0, 3.0), n=(6, 6, 6), place="TEST:x"):
  return pa.table({"date": pa.array(dates, pa.date32()), "n": pa.array(n, pa.int64()),
                   "mean": pa.array(mean, pa.float64()), "place_id": pa.array([place] * len(dates), pa.string())})


# -- rows -----------------------------------------------------------------------------------------------------------
def test_equal_tables_are_exact():
  c = compare_rows(table(), table())
  assert c["exact"] and rows_verdict(c) == "exact" and c["paired"] == 3
  assert all(v["exact"] for v in c["columns"].values())


def test_one_value_off_by_one_ulp_is_a_float_sum_difference():
  off = math.nextafter(2.0, 3.0)
  c = compare_rows(table(mean=(1.0, off, 3.0)), table())
  m = c["columns"]["mean"]
  assert not c["exact"] and m["n_diff"] == 1 and m["max_ulps"] == 1 and m["max_abs"] == off - 2.0
  assert m["first_diff"] == {"key": "2026-01-02", "engine": off, "ref": 2.0}
  assert rows_verdict(c) == "within the criterion (sums max rel 2e-16)"
  assert column_verdict(m) == "max 4.4e-16 (1 ulp), 1 rows"


def test_a_large_float_difference_differs():
  c = compare_rows(table(mean=(1.0, 2.5, 3.0)), table())
  assert rows_verdict(c) == "differs" and c["columns"]["mean"]["max_abs"] == 0.5


def test_one_row_missing_is_reported_by_key():
  c = compare_rows(table(dates=D[:2], mean=(1.0, 2.0), n=(6, 6)), table())
  assert c["missing_in_engine"] == 1 and c["missing_examples"] == ["2026-01-03"] and c["paired"] == 2
  assert not c["exact"] and rows_verdict(c) == "differs"


def test_an_extra_row_is_reported():
  c = compare_rows(table(), table(dates=D[:2], mean=(1.0, 2.0), n=(6, 6)))
  assert c["extra_in_engine"] == 1 and c["extra_examples"] == ["2026-01-03"]


def test_an_integer_column_compares_by_equality():
  c = compare_rows(table(n=(6, 5, 6)), table())
  assert c["columns"]["n"] == {"type": "int64", "exact": False, "n_diff": 1,
                               "first_diff": {"key": "2026-01-02", "engine": 5, "ref": 6}}
  assert rows_verdict(c) == "differs"


def test_a_duplicated_key_pairs_in_file_order_and_is_counted():
  ref = table(dates=[D[0], D[1], D[1]], mean=(1.0, 2.0, math.nextafter(2.0, 3.0)), n=(6, 6, 6))
  c = compare_rows(table(dates=D[:2], mean=(1.0, 2.0), n=(6, 6)), ref)
  assert c["duplicate_keys_ref"] == 1 and c["duplicate_examples_ref"] == ["2026-01-02"]
  assert c["missing_in_engine"] == 1 and c["columns"]["mean"]["exact"]


def test_categorical_rows_match_by_date_and_class():
  def cat(cls, w):
    return pa.table({"date": pa.array([D[0], D[0]], pa.date32()), "class": pa.array(cls, pa.int64()),
                     "weight": pa.array(w, pa.float64())})
  c = compare_rows(cat([1, 0], [2.0, 1.0]), cat([0, 1], [1.0, 2.0]))
  assert c["keys"] == ["date", "class"] and c["exact"]


def test_a_type_difference_is_a_schema_difference():
  e = table().set_column(1, "n", pa.array([6, 6, 6], pa.int32()))
  c = compare_rows(e, table())
  assert c["schema_diff"] == ["n: int32 (engine) vs int64 (reference)"] and rows_verdict(c) == "differs"


def test_nan_and_null_equal_themselves():
  c = compare_rows(table(mean=(float("nan"), None, 3.0)), table(mean=(float("nan"), None, 3.0)))
  assert c["exact"]


# -- the criterion (ledger 2026-10-23): order-independent columns ==, sums within 1e-9 relative, one row per key ------
def stats(mean=(10.0, 20.0, 30.0), mx=(11.0, 21.0, 31.0), dates=D, n=(6, 6, 6)):
  return pa.table({"date": pa.array(dates, pa.date32()), "n": pa.array(n, pa.int64()),
                   "mean": pa.array(mean, pa.float64()), "sd": pa.array([0.5] * len(dates), pa.float64()),
                   "max": pa.array(mx, pa.float64()), "place_id": pa.array(["TEST:x"] * len(dates), pa.string())})


def test_the_criterion_passes_the_observed_last_bit_sums():
  # CINMS CRW_SST, 85 recomputed chunks: at most 2.8e-14 relative on the sums
  c = compare_rows(stats(mean=(10.0, 20.0 * (1 + 2.8e-14), 30.0)), stats())
  v = verdict(c)
  assert v["pass"] and v["reasons"] == [] and 2e-14 < v["sums_max_rel"] < 3e-14
  assert rows_verdict(c) == "within the criterion (sums max rel 3e-14)"


def test_the_criterion_passes_at_1e9_and_fails_beyond():
  assert verdict(compare_rows(stats(mean=(10.0, 20.0 * (1 + 0.9 * SUM_REL), 30.0)), stats()))["pass"]
  v = verdict(compare_rows(stats(mean=(10.0, 20.0 * (1 + 2 * SUM_REL), 30.0)), stats()))
  assert not v["pass"] and v["reasons"][0].startswith("mean: max rel 2e-09 > 1e-09")


def test_an_order_independent_float_off_by_one_ulp_fails():
  c = compare_rows(stats(mx=(11.0, math.nextafter(21.0, 22.0), 31.0)), stats())
  v = verdict(c)
  assert not v["pass"] and v["reasons"] == ["max not exact (max 3.6e-15 (1 ulp), 1 rows)"]
  assert rows_verdict(c) == "differs"


def test_an_integer_off_by_one_fails_the_criterion():
  assert verdict(compare_rows(stats(n=(6, 7, 6)), stats()))["reasons"] == ["n not exact (1 rows differ)"]


def test_a_sum_that_is_null_against_a_value_fails():
  v = verdict(compare_rows(stats(mean=(10.0, None, 30.0)), stats()))
  assert not v["pass"] and "mean: a null or NaN" in v["reasons"][0]


def test_a_key_missing_from_the_engine_fails():
  v = verdict(compare_rows(stats(dates=D[:2], mean=(10.0, 20.0), mx=(11.0, 21.0), n=(6, 6)), stats()))
  assert not v["pass"] and v["reasons"] == ["1 key(s) only in the published file (first ['2026-01-03'])"]


def test_a_duplicated_published_date_written_once_passes():
  # the duplicated-date bug: the published file carries 2026-01-02 twice, its sums a few ulp apart; the engine once
  ref = stats(dates=[D[0], D[1], D[1], D[2]], mean=(10.0, 20.0, math.nextafter(20.0, 21.0), 30.0),
              mx=(11.0, 21.0, 21.0, 31.0), n=(6, 6, 6, 6))
  c = compare_rows(stats(), ref)
  v = verdict(c)
  assert v["pass"] and v["duplicate_keys_ref"] == 1 and c["missing_in_engine"] == 1 and c["keys_only_ref"] == 0
  assert rows_verdict(c) == "within the criterion (sums exact; 1 duplicated key(s) published, written once)"


def test_a_duplicated_date_in_the_engine_fails():
  eng = stats(dates=[D[0], D[1], D[1], D[2]], mean=(10.0, 20.0, 20.0, 30.0), mx=(11.0, 21.0, 21.0, 31.0),
              n=(6, 6, 6, 6))
  v = verdict(compare_rows(eng, stats()))
  assert not v["pass"] and v["reasons"] == ["1 key(s) more than once in the engine's file"]


def test_categorical_weights_are_sums_and_pct_cells_is_exact():
  def cat(w, pct):
    return pa.table({"date": pa.array([D[0], D[0]], pa.date32()), "class": pa.array([0, 1], pa.int64()),
                     "weight": pa.array(w, pa.float64()), "frac_area": pa.array([0.25, 0.75], pa.float64()),
                     "pct_cells": pa.array(pct, pa.float64())})
  assert verdict(compare_rows(cat([1.0, 3.0 * (1 + 1e-12)], [25.0, 75.0]), cat([1.0, 3.0], [25.0, 75.0])))["pass"]
  v = verdict(compare_rows(cat([1.0, 3.0], [25.0, math.nextafter(75.0, 76.0)]), cat([1.0, 3.0], [25.0, 75.0])))
  assert not v["pass"] and v["reasons"][0].startswith("pct_cells not exact")


def test_compare_on_files_exits_by_the_criterion(tmp_path, capsys):
  pq.write_table(stats(), tmp_path / "ref.parquet")
  pq.write_table(stats(mean=(10.0, 20.0 * (1 + 1e-13), 30.0)), tmp_path / "ok.parquet")
  pq.write_table(stats(mx=(11.0, 21.5, 31.0)), tmp_path / "bad.parquet")
  res = compare_files(tmp_path / "ok.parquet", tmp_path / "ref.parquet")
  assert res["verdict"]["pass"] and not res["bytes"]["equal"]
  assert compare_files(tmp_path / "ref.parquet", tmp_path / "ref.parquet")["bytes"]["equal"]
  assert main(["compare", str(tmp_path / "ok.parquet"), str(tmp_path / "ref.parquet"),
               "--json", str(tmp_path / "c.json")]) == 0
  assert "verdict: PASS" in capsys.readouterr().out
  assert json.loads((tmp_path / "c.json").read_text())["verdict"]["pass"] is True
  assert main(["compare", str(tmp_path / "bad.parquet"), str(tmp_path / "ref.parquet")]) == 1
  assert "verdict: FAIL -> differs\n  max not exact" in capsys.readouterr().out


# -- the publish gate (indicators requests.yml, ledger 2026-10-24): the engine's file may replace the published one ----
D5 = [dt.date(2026, 1, d) for d in (1, 2, 3, 4, 5)]


def s5(dates=D5, mean=None, mx=None):
  # the values follow the date, so a table without a day keeps the other days' values
  mean = mean or tuple(10.0 * d.day for d in dates)
  mx = mx or tuple(10.0 * d.day + 1 for d in dates)
  return stats(mean=mean, mx=mx, dates=dates, n=(6,) * len(dates))


def test_gate_identical_tables_pass():
  g = gate(s5(), s5(), allow_newer=True)
  assert g["pass"] and g["reasons"] == [] and g["newer_dates"] == [] and g["ref_last"] == "2026-01-05"
  assert g["rows_verdict"] == "exact" and not g["first_publish"]


def test_gate_a_sum_1e10_relative_off_passes():
  g = gate(s5(mean=(10.0, 20.0 * (1 + 1e-10), 30.0, 40.0, 50.0)), s5(), allow_newer=True)
  assert g["pass"] and 0.9e-10 < g["verdict"]["sums_max_rel"] < 1.1e-10


def test_gate_a_sum_1e8_relative_off_fails():
  g = gate(s5(mean=(10.0, 20.0 * (1 + 1e-8), 30.0, 40.0, 50.0)), s5(), allow_newer=True)
  assert not g["pass"] and g["reasons"] == ["mean: max rel 1e-08 > 1e-09"]


def test_gate_an_exact_column_that_differs_fails():
  g = gate(s5(mx=(11.0, 21.0, 31.5, 41.0, 51.0)), s5(), allow_newer=True)
  assert not g["pass"] and g["reasons"] == ["max not exact (max 0.5 (140737488355328 ulp), 1 rows)"]


def test_gate_newer_days_pass_with_allow_newer_and_are_listed():
  # the engine caught up: two days after the published file's last date
  g = gate(s5(), s5(dates=D5[:3]), allow_newer=True)
  assert g["pass"] and g["newer_dates"] == ["2026-01-04", "2026-01-05"] and g["newer_rows"] == 2
  assert g["ref_last"] == "2026-01-03" and g["rows"]["keys_only_engine"] == 0
  assert g["rows_verdict"] == ("exact; 2 newer date(s) after the published 2026-01-03 "
                               "(2026-01-04..2026-01-05, the engine caught up)")


def test_gate_newer_days_fail_without_allow_newer():
  g = gate(s5(), s5(dates=D5[:3]))
  assert not g["pass"] and g["reasons"] == ["2 key(s) only in the engine's file (first ['2026-01-04'])"]


def test_gate_a_middle_day_missing_from_the_engine_fails():
  g = gate(s5(dates=[D5[0], D5[1], D5[3], D5[4]]), s5(), allow_newer=True)
  assert not g["pass"] and g["reasons"] == ["1 key(s) only in the published file (first ['2026-01-03'])"]


def test_gate_a_middle_day_missing_from_the_published_file_fails():
  # a key only in the engine's file is allowed only after the published file's last date
  g = gate(s5(), s5(dates=[D5[0], D5[1], D5[3], D5[4]]), allow_newer=True)
  assert not g["pass"] and g["reasons"] == ["1 key(s) only in the engine's file (first ['2026-01-03'])"]
  assert g["newer_dates"] == []


def test_gate_an_engine_that_ends_earlier_fails():
  g = gate(s5(dates=D5[:3]), s5(), allow_newer=True)
  assert not g["pass"] and g["reasons"] == ["2 key(s) only in the published file (first ['2026-01-04'])"]


def test_gate_a_published_file_under_another_place_id_fails_on_the_id_column():
  # the re-key of NMS:<CODE> to ONMS:<CODE>: a published file copied to the new key with its place_id column as it
  # was is not the engine's file (the ids are exact columns); rewrite the column, or publish first with no file there
  def rekeyed(place):
    t = s5()
    return t.set_column(t.column_names.index("place_id"), "place_id", pa.array([place] * t.num_rows, pa.string()))
  g = gate(rekeyed("ONMS:FKNMS"), rekeyed("NMS:FKNMS"), allow_newer=True)
  assert not g["pass"] and g["reasons"] == ["place_id not exact (5 rows differ)"]
  assert gate(rekeyed("ONMS:FKNMS"), rekeyed("ONMS:FKNMS"), allow_newer=True)["pass"]
  assert gate(rekeyed("ONMS:FKNMS"), None, allow_newer=True)["pass"]


def test_gate_no_published_file_is_the_first_publish_and_passes():
  g = gate(s5(), None, allow_newer=True)
  assert g["pass"] and g["first_publish"] and g["rows"] is None
  assert verdict_line(g) == "verdict: PASS -> first publish (no published file; the engine's 5 rows)"


def test_gate_an_empty_published_file_has_no_last_date_so_engine_rows_fail():
  g = gate(s5(), s5().slice(0, 0), allow_newer=True)
  assert not g["pass"] and g["ref_last"] is None and g["newer_dates"] == []
  assert gate(s5().slice(0, 0), s5().slice(0, 0), allow_newer=True)["pass"]


def test_split_newer_cuts_at_the_published_last_date():
  win, newer, last = split_newer(s5(), s5(dates=D5[:2]))
  assert last == dt.date(2026, 1, 2) and win.num_rows == 2 and newer["date"].to_pylist() == D5[2:]


def test_gate_a_named_day_the_published_file_lacks_is_filled_and_listed():
  # Coral Reef Watch's 1996-04-03: a day the server came to serve after the published file was made; a fresh fetch adds
  # it inside the published window (0.7.1, --allow-filled)
  g = gate(s5(), s5(dates=[D5[0], D5[1], D5[3], D5[4]]), allow_newer=True, filled=["2026-01-03"])
  assert g["pass"] and g["filled_dates"] == ["2026-01-03"] and g["reasons"] == []
  assert g["rows_verdict"] == "exact; 1 filled date(s) the published file lacks (2026-01-03)"


def test_gate_a_day_not_named_still_fails_and_a_named_day_the_published_file_has_is_compared():
  g = gate(s5(), s5(dates=[D5[0], D5[1], D5[3], D5[4]]), allow_newer=True, filled=["2026-01-02"])
  assert not g["pass"] and g["filled_dates"] == []
  assert g["reasons"] == ["1 key(s) only in the engine's file (first ['2026-01-03'])"]
  g = gate(s5(mx=(11.0, 21.0, 31.5, 41.0, 51.0)), s5(), allow_newer=True, filled=["2026-01-03"])
  assert not g["pass"] and g["filled_dates"] == [] and g["reasons"][0].startswith("max not exact")


def test_gate_a_filled_day_with_newer_days_lists_both():
  g = gate(s5(), s5(dates=[D5[0], D5[1], D5[3]]), allow_newer=True, filled=["2026-01-03"])
  assert g["pass"] and g["filled_dates"] == ["2026-01-03"] and g["newer_dates"] == ["2026-01-05"]


def test_compare_cli_allow_filled(tmp_path, capsys):
  pq.write_table(s5(dates=[D5[0], D5[1], D5[3], D5[4]]), tmp_path / "ref.parquet")
  pq.write_table(s5(), tmp_path / "eng.parquet")
  args = ["compare", str(tmp_path / "eng.parquet"), str(tmp_path / "ref.parquet"), "--allow-newer"]
  assert main(args) == 1
  capsys.readouterr()
  assert main(args + ["--allow-filled", "2026-01-03,1996-04-03", "--json", str(tmp_path / "c.json")]) == 0
  out = capsys.readouterr().out
  assert "filled: 1 date(s) the published file lacks, named by --allow-filled (2026-01-03)" in out
  assert "verdict: PASS -> exact; 1 filled date(s) the published file lacks (2026-01-03)" in out
  assert json.loads((tmp_path / "c.json").read_text())["filled_dates"] == ["2026-01-03"]
  assert main(args + ["--allow-filled", "3 April 1996"]) == 2


def test_compare_cli_allow_newer_and_first_publish(tmp_path, capsys):
  pq.write_table(s5(dates=D5[:3]), tmp_path / "ref.parquet")
  pq.write_table(s5(), tmp_path / "eng.parquet")
  assert main(["compare", str(tmp_path / "eng.parquet"), str(tmp_path / "ref.parquet")]) == 1
  capsys.readouterr()
  assert main(["compare", str(tmp_path / "eng.parquet"), str(tmp_path / "ref.parquet"), "--allow-newer",
               "--json", str(tmp_path / "c.json")]) == 0
  out = capsys.readouterr().out
  assert "window: the published file ends 2026-01-03; 2 engine row(s) after it, 2 date(s) set aside" in out
  assert "verdict: PASS -> exact; 2 newer date(s)" in out
  assert json.loads((tmp_path / "c.json").read_text())["newer_dates"] == ["2026-01-04", "2026-01-05"]
  assert main(["compare", str(tmp_path / "eng.parquet"), "--first-publish", "--allow-newer"]) == 0
  assert "verdict: PASS -> first publish" in capsys.readouterr().out
  assert main(["compare", str(tmp_path / "eng.parquet")]) == 2
  assert main(["compare", str(tmp_path / "eng.parquet"), str(tmp_path / "ref.parquet"), "--first-publish"]) == 2


# -- the accept list: a reviewed change of the mask (0.6.8 gave narrow places the cells their outline only clips) ------
HEAD = "dataset\tvariable\tplace\tcells_old\tcells_new\tweight_sum_old\tweight_sum_new\n"
ACCEPT = {"ds/v/ONMS:X": {"cells_old": 4, "cells_new": 6, "weight_sum_old": 3.0, "weight_sum_new": 4.0}}
CHANGED = "the mask change accepted by the list (4 -> 6 cells, weight 3 -> 4)"


def ids(n, place="ONMS:X"):
  return {"place_id": pa.array([place] * n), "dataset_id": pa.array(["ds"] * n), "variable": pa.array(["v"] * n)}


def masked(n, w, lo, hi, mean, dates=D, place="ONMS:X"):
  return pa.table({"date": pa.array(dates, pa.date32()), "n": pa.array(n, pa.int64()), "mean": pa.array(mean, pa.float64()),
                   "min": pa.array(lo, pa.float64()), "max": pa.array(hi, pa.float64()),
                   "weight_sum": pa.array(w, pa.float64()), **ids(len(dates), place)})


def before(**kw):
  # a mask of 4 cells, weight 3: every cell has data on day 1, 3 of them on day 2, 2 on day 3
  return masked(**{"n": (4, 3, 2), "w": (3.0, 2.5, 1.5), "lo": (1.0, 2.0, 3.0), "hi": (5.0, 6.0, 7.0),
                   "mean": (3.0, 4.0, 5.0), **kw})


def after(**kw):
  # 2 more cells of weight 1 in all: both have data on day 1, one on day 2, none on day 3
  return masked(**{"n": (6, 4, 2), "w": (4.0, 2.9, 1.5), "lo": (0.5, 2.0, 3.0), "hi": (5.0, 6.5, 7.0),
                   "mean": (2.9, 4.1, 5.0), **kw})


def accepted(new, old, cells=(6, 4), accept=ACCEPT):
  return gate(new, old, allow_newer=True, accept=accept, mask_cells=cells)


def refusal(g):
  """the list's reasons, after the criterion's own."""
  p = "not the listed mask change: "
  assert not g["pass"] and not g["verdict"]["pass"] and not g["accept"]["accepted"]
  return [r.removeprefix(p) for r in g["reasons"] if r.startswith(p)]


def test_accept_a_listed_unit_whose_mask_gained_the_listed_cells_passes_and_the_verdict_says_so():
  assert not gate(after(), before(), allow_newer=True)["pass"]          # the criterion alone refuses it
  g = accepted(after(), before())
  assert g["pass"] and g["reasons"] == [] and g["accept"] == {"unit": "ds/v/ONMS:X", "listed": True, "accepted": True}
  assert verdict_line(g) == f"verdict: PASS -> {CHANGED}"


def test_accept_newer_days_are_set_aside_as_without_the_list():
  old = before().slice(0, 2)
  assert accepted(after(), old)["rows_verdict"] == (
    f"{CHANGED}; 1 newer date(s) after the published 2026-01-02 (2026-01-03, the engine caught up)")


def test_accept_the_list_is_not_consulted_when_the_criterion_passes():
  g = accepted(before(), before(), cells=(None, None))
  assert g["pass"] and g["accept"] is None and g["rows_verdict"] == "exact"


def test_accept_an_unlisted_unit_has_the_verdict_it_had():
  a, b = after(place="ONMS:Y"), before(place="ONMS:Y")
  g = accepted(a, b)
  assert g["accept"] == {"unit": "ds/v/ONMS:Y", "listed": False, "accepted": False}
  assert (g["pass"], g["reasons"]) == (False, gate(a, b, allow_newer=True)["reasons"])


def test_accept_a_line_works_once():
  # the published file is now the one the line let through: a run that repeats it passes the ordinary criterion, and
  # any other change is refused, even one whose rows alone would fit the line (a place with land never has all n)
  assert accepted(after(), after(), cells=(6, 6))["rows_verdict"] == "exact"
  land, more = before(n=(3, 3, 2), w=(2.5, 2.5, 1.5)), before(n=(4, 3, 2), w=(2.9, 2.5, 1.5))
  assert accepted(more, land)["pass"]
  assert refusal(accepted(more, land, cells=(6, 6))) == ["the published file's provenance says 6 mask cells, the list 4"]


def test_accept_the_masks_are_the_listed_ones_by_the_two_provenances():
  assert refusal(accepted(after(), before(), cells=(7, 4))) == ["the engine's provenance says 7 mask cells, the list 6"]
  assert refusal(accepted(after(), before(), cells=(6, None))) == [
    "the published file's provenance says no mask_cells, the list 4"]


def test_accept_no_date_is_lost_or_added():
  assert refusal(accepted(after().slice(1), before())) == ["1 date(s) lost"]
  middle = pa.concat_tables([before().slice(0, 1), before().slice(2)])
  assert refusal(accepted(after(), middle)) == ["1 date(s) added"]


def test_accept_a_date_the_gained_cells_alone_hold_is_added():
  # regression (dashboards daily run 50848753957): with the old mask a sanctuary had no data on Coral Reef Watch's
  # 1996-04-03, its gained cells have some, and the list refused all ten of its listed units for "1 date(s) added"
  dates = [dt.date(1996, 4, 3), D[0], D[1]]
  old = before(dates=dates).slice(1)               # the published file has no row on the first day
  new = dict(dates=dates, lo=(0.5, 2.0, 3.0), hi=(5.0, 6.5, 7.0), mean=(2.9, 4.1, 5.0))
  assert accepted(after(n=(2, 4, 2), w=(1.0, 2.9, 1.5), **new), old)["pass"]       # both gained cells, on that day only
  assert accepted(after(n=(1, 4, 2), w=(0.4, 2.9, 1.5), **new), old)["pass"]       # one of them
  # more cells or weight on it than the mask gained is a day the published file lacked for another reason
  assert refusal(accepted(after(n=(3, 4, 2), w=(1.0, 2.9, 1.5), **new), old)) == ["1 date(s) added"]
  assert refusal(accepted(after(n=(2, 4, 2), w=(1.2, 2.9, 1.5), **new), old)) == ["1 date(s) added"]


def test_accept_a_day_the_line_names_in_dates_filled_is_added():
  # regression (dashboards daily run 50854571956): the published files lack Coral Reef Watch's 1996-04-03, which the
  # ERDDAP serves since; a listed unit's fresh chunks have it with every cell, more than its gained cells
  dates = [dt.date(1996, 4, 3), D[0], D[1]]
  old = before(dates=dates).slice(1)
  new = after(n=(5, 4, 2), w=(3.6, 2.9, 1.5), dates=dates, lo=(0.5, 2.0, 3.0), hi=(5.0, 6.5, 7.0), mean=(2.9, 4.1, 5.0))
  assert refusal(accepted(new, old)) == ["1 date(s) added"]
  named = {"ds/v/ONMS:X": {**ACCEPT["ds/v/ONMS:X"], "dates_filled": {dt.date(1996, 4, 3)}}}
  assert accepted(new, old, accept=named)["pass"]
  other = {"ds/v/ONMS:X": {**ACCEPT["ds/v/ONMS:X"], "dates_filled": {dt.date(1996, 4, 4)}}}
  assert refusal(accepted(new, old, accept=other)) == ["1 date(s) added"]
  # the day still fits the listed mask: no more than cells_new cells and weight_sum_new
  assert refusal(accepted(after(n=(7, 4, 2), w=(3.6, 2.9, 1.5), dates=dates, lo=(0.5, 2.0, 3.0), hi=(5.0, 6.5, 7.0),
                                mean=(2.9, 4.1, 5.0)), old, accept=named)) == ["1 new date(s) do not fit the listed 6 cells of weight 4"]


def test_read_accept_list_reads_dates_filled_when_the_header_has_it(tmp_path):
  f = tmp_path / "list.tsv"
  f.write_text(f"{HEAD.rstrip()}\tdates_filled\nds\tv\tONMS:X\t4\t6\t3.0\t4.0\t1996-04-03,1996-04-05\nds\tv\tONMS:Y\t4\t6\t3.0\t4.0\n")
  got = read_accept_list(f)
  assert got["ds/v/ONMS:X"]["dates_filled"] == {dt.date(1996, 4, 3), dt.date(1996, 4, 5)}
  assert got["ds/v/ONMS:Y"]["dates_filled"] == set()
  f.write_text(f"{HEAD.rstrip()}\tdates_filled\nds\tv\tONMS:X\t4\t6\t3.0\t4.0\t1996-04-31\n")
  with pytest.raises(ValueError, match="line 2"):
    read_accept_list(f)


def test_accept_one_row_per_key_and_the_same_schema():
  twice = pa.concat_tables([after(), after().slice(0, 1)])
  assert refusal(accepted(twice, before())) == ["1 key(s) more than once in the engine's file"]
  assert refusal(accepted(after().drop_columns(["mean"]), before())) == ["column mean only in the reference"]


def test_accept_no_more_cells_or_weight_than_listed():
  assert refusal(accepted(after(n=(7, 4, 2)), before())) == [
    "1 new date(s) do not fit the listed 6 cells of weight 4", "1 date(s) do not gain 0 to 2 cells of weight 0 to 1"]
  assert refusal(accepted(after(w=(4.0, 3.6, 1.5)), before())) == ["1 date(s) do not gain 0 to 2 cells of weight 0 to 1"]


def test_accept_a_date_with_data_in_every_cell_has_the_listed_weight():
  assert refusal(accepted(after(w=(3.9, 2.9, 1.5)), before())) == ["1 new date(s) do not fit the listed 6 cells of weight 4"]
  assert refusal(accepted(after(), before(w=(3.1, 2.5, 1.5)))) == [
    "1 published date(s) do not fit the listed 4 cells of weight 3"]
  # the order-dependent last bits of a sum are within SUM_REL, as in the criterion
  assert accepted(after(w=(4.0 * (1 + 1e-12), 2.9, 1.5)), before())["pass"]


def test_accept_no_date_loses_cells():
  assert refusal(accepted(after(n=(6, 2, 2)), before())) == ["1 date(s) do not gain 0 to 2 cells of weight 0 to 1"]


def test_accept_a_date_that_gains_no_cell_meets_the_ordinary_criterion():
  assert refusal(accepted(after(mean=(2.9, 4.1, 5.1)), before())) == [
    "on the 1 date(s) that gain no cell: mean: max rel 0.02 > 1e-09"]


def test_accept_the_published_cells_are_still_there_by_the_days_min_and_max():
  # a layer whose values moved as well (here up by 0.5) is another change than the mask's
  assert refusal(accepted(after(lo=(1.5, 2.0, 3.0)), before())) == [
    "1 date(s) without the published cells (a higher min or a lower max)"]
  assert refusal(accepted(after(hi=(5.0, 5.9, 7.0)), before())) == [
    "1 date(s) without the published cells (a higher min or a lower max)"]


def classes(rows):
  # (date, class, n, weight); frac_area and pct_cells follow from them
  n, w = {}, {}
  for d, _, k, x in rows:
    n[d], w[d] = n.get(d, 0) + k, w.get(d, 0.0) + x
  return pa.table({"date": pa.array([r[0] for r in rows], pa.date32()), "class": pa.array([r[1] for r in rows], pa.int64()),
                   "n": pa.array([r[2] for r in rows], pa.int64()), "weight": pa.array([r[3] for r in rows], pa.float64()),
                   "frac_area": pa.array([r[3] / w[r[0]] for r in rows], pa.float64()),
                   "pct_cells": pa.array([100.0 * r[2] / n[r[0]] for r in rows], pa.float64()), **ids(len(rows))})


CAT_OLD = [(D[0], 0, 3, 2.5), (D[0], 1, 1, 0.5), (D[1], 0, 2, 1.5)]


def test_accept_a_categorical_unit_by_its_classes_summed_over_the_date():
  # day 1: the gained cells are in class 0 and in class 2, which the date did not have; day 2 gains no cell
  g = accepted(classes([(D[0], 0, 4, 3.0), (D[0], 1, 1, 0.5), (D[0], 2, 1, 0.5), (D[1], 0, 2, 1.5)]), classes(CAT_OLD))
  assert g["pass"] and g["rows_verdict"] == CHANGED


def test_accept_a_categorical_unit_loses_no_class_and_no_cell_of_a_class():
  assert refusal(accepted(classes([(D[0], 0, 6, 4.0), (D[1], 0, 2, 1.5)]), classes(CAT_OLD))) == [
    "1 class(es) lost on a date"]
  assert refusal(accepted(classes([(D[0], 0, 2, 1.5), (D[0], 1, 4, 2.5), (D[1], 0, 2, 1.5)]), classes(CAT_OLD))) == [
    "1 date(s) without the published cells (a class with fewer)"]
  # a cell that changes class on a date without a gained cell is a value that changed, not the mask
  why = refusal(accepted(classes([(D[0], 0, 4, 3.0), (D[0], 1, 2, 1.0), (D[1], 0, 1, 1.0), (D[1], 1, 1, 0.5)]), classes(CAT_OLD)))
  assert why[0].startswith("on the 1 date(s) that gain no cell: 1 key(s) only in the engine's file (first ['2026-01-02, 1'])")


def test_read_accept_list_keys_the_units_and_refuses_anything_malformed(tmp_path):
  f = tmp_path / "list.tsv"
  f.write_text(f"# why\n{HEAD}ds\tv\tONMS:X\t4\t6\t3.0\t4.0\n")
  assert read_accept_list(f) == ACCEPT
  line = "ds\tv\tONMS:X\t4\t6\t3.0\t4.0\n"
  for text, why in (("ds\tv\n", "the header is not dataset, variable"), ("", "the header is not"),
                    (HEAD + line + line, "line 3: ds/v/ONMS:X is listed twice"),
                    (HEAD + "ds\tv\tONMS:X\t4\t6\n", "line 2: not enough values"),
                    (HEAD + "ds\tv\tONMS:X\tfour\t6\t3\t4\n", "line 2: invalid literal"),
                    (HEAD + "ds\tv\tONMS:X\t6\t4\t3\t4\n", "line 2: ds/v/ONMS:X does not gain cells and weight"),
                    (HEAD + "ds\tv\tONMS:X\t4\t6\t3\tnan\n", "line 2: ds/v/ONMS:X does not gain cells and weight")):
    f.write_text(text)
    with pytest.raises(ValueError, match=why):
      read_accept_list(f)


def test_compare_cli_accept_mask_reads_the_list_and_the_provenance_beside_each_file(tmp_path, capsys):
  eng, ref, lst = tmp_path / "new" / "ONMS:X.parquet", tmp_path / "published.parquet", tmp_path / "list.tsv"
  eng.parent.mkdir()
  pq.write_table(after(), eng)
  pq.write_table(before(), ref)
  lst.write_text(f"{HEAD}ds\tv\tONMS:X\t4\t6\t3.0\t4.0\n")
  (eng.parent / "ONMS:X.provenance.json").write_text('{"mask_cells": 6}')
  args = ["compare", str(eng), str(ref), "--allow-newer"]
  assert main([*args, "--accept-mask", str(lst)]) == 1                  # no provenance beside the published file
  assert "the published file's provenance says no mask_cells, the list 4" in capsys.readouterr().out
  (tmp_path / "published.provenance.json").write_text('{"mask_cells": 4}')
  assert main([*args, "--accept-mask", str(lst), "--json", str(tmp_path / "c.json")]) == 0
  assert capsys.readouterr().out.endswith(f"accept list: ds/v/ONMS:X is listed\nverdict: PASS -> {CHANGED}\n")
  assert json.loads((tmp_path / "c.json").read_text())["accept"]["accepted"] is True
  assert main(args) == 1                                                # without the list, as before
  assert "accept list" not in capsys.readouterr().out
  lst.write_text(HEAD + "broken\n")
  assert main([*args, "--accept-mask", str(lst)]) == 2 and "line 2" in capsys.readouterr().err


def test_ulps_counts_representable_doubles():
  assert ulps(1.0, 1.0) == 0 and ulps(1.0, math.nextafter(1.0, 2.0)) == 1
  assert ulps(-0.0, 0.0) == 0 and ulps(math.nextafter(0.0, -1.0), math.nextafter(0.0, 1.0)) == 2


# -- provenance, item, bytes ------------------------------------------------------------------------------------------
def test_provenance_keys_that_differ_say_how():
  ref = {"a": 1, "b": [1, 2, 3], "generated": "x", "only_ref": 0}
  eng = {"a": 1, "b": [1, 9, 3], "generated": "y", "only_eng": 0}
  c = compare_provenance(eng, ref)
  assert c["equal"] == ["a"]
  assert c["differ"] == {"b": {"len_engine": 3, "len_ref": 3, "first_diff_index": 1, "engine": 9, "ref": 2}}
  assert c["expected_diff"] == {"generated": {"engine": "y", "ref": "x"}}
  assert c["only_engine"] == ["only_eng"] and c["only_ref"] == ["only_ref"] and c["key_order_equal"]


def test_a_longer_list_differs_at_its_first_extra_element():
  c = compare_provenance({"b": [1, 2, 3]}, {"b": [1, 2]})
  assert c["differ"]["b"] == {"len_engine": 3, "len_ref": 2, "first_diff_index": 2, "engine": 3}


def test_item_properties_are_checked_against_the_provenance():
  prov = {"start_datetime": "s", "end_datetime": "e", "rows": 3, "mask_cells": 6, "generated": "g1"}
  item = {"properties": {"start_datetime": "s", "end_datetime": "e", "table:row_count": 4,
                         "erddap-places:mask_cells": 6, "created": "g0"}}
  c = compare_item(item, prov)
  assert sorted(c["equal"]) == ["end_datetime", "erddap-places:mask_cells", "start_datetime"]
  assert c["differ"] == {"table:row_count": {"engine": 3, "ref": 4}} and "created" in c["expected_diff"]
  assert set(ITEM_KEYS.values()) >= {"rows", "griddap_requests", "generated"}


def test_bytes_equal_and_not_equal_with_the_reasons(tmp_path):
  pq.write_table(table(), tmp_path / "a.parquet", compression="zstd")
  pq.write_table(table(), tmp_path / "b.parquet", compression="zstd")
  pq.write_table(table(), tmp_path / "c.parquet", compression="snappy", row_group_size=2)
  assert compare_bytes(tmp_path / "a.parquet", tmp_path / "b.parquet")["equal"]
  c = compare_bytes(tmp_path / "a.parquet", tmp_path / "c.parquet", rows_exact=True)
  assert not c["equal"] and "row groups: 1 vs 2" in c["reasons"] and "codecs: ['ZSTD'] vs ['SNAPPY']" in c["reasons"]


# -- chunks ---------------------------------------------------------------------------------------------------------
def make_ref_store(root, names):
  d = root / "ds" / "v" / "TEST:x" / "abc123abc123"
  d.mkdir(parents=True)
  for n in names:
    pq.write_table(table(), d / n)
  return d


NAMES = ["2026-01-01_2026-01-31.parquet", "2026-02-01_2026-02-28.parquet", "2026-03-01_2026-03-10.parquet"]


def test_the_reference_key_dir_is_found_and_seeded_by_mode(tmp_path):
  d = make_ref_store(tmp_path / "ref", NAMES)
  assert reference_key_dir(tmp_path / "ref", "ds", "v", "TEST:x") == d
  assert reference_key_dir(tmp_path / "ref", "ds", "v", "TEST:y") is None
  names, copied = seed_chunks(d, tmp_path / "a", "all")
  assert names == NAMES and copied == [] and not list((tmp_path / "a").iterdir())
  names, copied = seed_chunks(d, tmp_path / "b", "last:1")
  assert copied == NAMES[:2] and sorted(p.name for p in (tmp_path / "b").iterdir()) == NAMES[:2]
  _, copied = seed_chunks(d, tmp_path / "c", "none")
  assert copied == NAMES
  with pytest.raises(ValueError, match="fetch mode"):
    seed_chunks(d, tmp_path / "d", "some")


def test_fetched_chunks_are_compared_with_the_reference(tmp_path):
  ref = make_ref_store(tmp_path / "ref", NAMES[:2])
  eng = tmp_path / "eng"
  eng.mkdir()
  pq.write_table(table(), eng / NAMES[0])
  pq.write_table(table(mean=(1.0, 2.0, math.nextafter(3.0, 4.0))), eng / NAMES[1])
  c = compare_chunks([("2026-01-01", "2026-01-31"), ("2026-02-01", "2026-02-28")], eng, ref)
  assert c["compared"] == 2 and c["exact"] == 1 and c["columns"]["mean"]["max_ulps"] == 1
  assert compare_chunks([], eng, None) == {"compared": 0}


# -- the harness end to end (offline) ---------------------------------------------------------------------------------
PID = "TEST:square"


def publish(tmp_path, coll="test"):
  """A local gazetteer copy: the collection, the places file (in `coll`: `test` is the collection of the `TEST:`
  authority, the harness's default), and a published stats file, provenance and item written by the engine itself
  from a first chunk store (the 'runner')."""
  gz = tmp_path / "gz"
  (gz / "erddap" / "sst_deg1").mkdir(parents=True)
  (gz / "erddap" / "sst_deg1" / "collection.json").write_text(json.dumps(collection()))
  (gz / coll).mkdir()
  pq.write_table(pa.table({"place_id": [PID], "geometry": pa.array([wkb("square")], pa.binary())}),
                 gz / coll / "places.parquet")
  stats = gz / "stats" / "sst_deg1" / "sst"
  stats.mkdir(parents=True)
  x = extract(collection(), PID, wkb("square"), "sst", chunks=tmp_path / "runner", fetch=FakeErddap(),
              stats_path=stats / f"{PID}.parquet", sleep=lambda s: None)
  prov = stats_provenance(x, generated="2026-10-22T00:00:00Z")
  (stats / f"{PID}.provenance.json").write_text(provenance_text(prov))
  (gz / "stats" / "items").mkdir()
  item = {"properties": {ik: prov[pk] for ik, pk in ITEM_KEYS.items() if pk in prov}}
  item["properties"]["created"] = prov["generated"]
  (gz / "stats" / "items" / "sst_deg1_sst_TEST-square.json").write_text(json.dumps(item))
  return gz


def test_the_engine_against_its_own_published_file_is_exact_to_the_byte(tmp_path):
  gz = publish(tmp_path)
  res = run_parity("sst_deg1", "sst", PID, tmp_path / "out", base=gz, fetch=FakeErddap(), sleep=lambda s: None,
                   http=lambda u: pytest.fail(f"no http: {u}"))
  assert res["rows_verdict"] == "exact" and res["rows"]["rows_engine"] == 100 and res["verdict"]["pass"]
  assert res["bytes"]["equal"]
  assert res["provenance"]["differ"] == {} and list(res["provenance"]["expected_diff"]) == ["generated"]
  assert res["item"]["differ"] == {}
  assert json.loads((tmp_path / "out" / "parity.json").read_text())["rows_verdict"] == "exact"
  txt = verdict_table(res)
  assert "-> exact" in txt and "bytes: equal" in txt


def test_the_place_is_read_from_the_collection_of_its_id_unless_one_is_given(tmp_path):
  gz = publish(tmp_path, coll="places")
  kw = {"base": gz, "fetch": FakeErddap(), "sleep": lambda s: None}
  import duckdb
  with pytest.raises(duckdb.IOException, match="test/places.parquet"):   # TEST:square is looked for in `test`
    run_parity("sst_deg1", "sst", PID, tmp_path / "out", **kw)
  assert run_parity("sst_deg1", "sst", PID, tmp_path / "out", coll="places", **kw)["verdict"]["pass"]


def test_with_the_runner_store_the_key_matches_and_fresh_chunks_are_compared(tmp_path):
  gz = publish(tmp_path)
  res = run_parity("sst_deg1", "sst", PID, tmp_path / "out", base=gz, fetch=FakeErddap(), sleep=lambda s: None,
                   reference_chunks=tmp_path / "runner", fetch_mode="last:1")
  assert res["mask_key_equal"] and res["copied_from_reference"] == 1 and res["fetched"] == 1
  assert res["chunks"]["compared"] == 1 and res["chunks"]["exact"] == 1
  assert res["rows_verdict"] == "exact"


def test_a_batch_writes_one_parity_file_per_place_and_a_summary(tmp_path):
  gz = publish(tmp_path)
  res = run_batch("sst_deg1", ["sst"], [PID, "TEST:none"], tmp_path / "out", base=gz, fetch=FakeErddap(),
                  sleep=lambda s: None, attempts=2, rest_s=(0,))
  assert res[0]["rows_verdict"] == "exact" and "error" in res[1] and res[1]["tries"] == 2
  assert (tmp_path / "out" / "sst" / "parity_TEST:square.json").is_file()
  md = (tmp_path / "out" / "summary.md").read_text()
  assert "| sst | TEST:square | 100 / 100 | exact |" in md and "| sst | TEST:none |" in md


def test_place_all_lists_the_sanctuaries_of_the_collection_by_default_noaa_sanctuaries(tmp_path, monkeypatch):
  """`om-extract parity --place all`: the ONMS: ids of noaa_sanctuaries by default, the NMS: ids of --coll places"""
  import om_extract.parity as parity_mod
  for coll, ids in (("noaa_sanctuaries", ["ONMS:BBB", "ONMS:AAA"]), ("places", ["NMS:BBB", "NMS:AAA", "PSGID:1"])):
    (tmp_path / coll).mkdir()
    pq.write_table(pa.table({"place_id": ids, "geometry": pa.array([wkb("square")] * len(ids), pa.binary())}),
                   tmp_path / coll / "places.parquet")
  seen = []

  def fake(dataset_id, variables, place_ids, out, **kw):
    seen.append((place_ids, kw["coll"]))
    return []
  monkeypatch.setattr(parity_mod, "run_batch", fake)
  args = ["parity", "--dataset", "sst_deg1", "--variable", "sst", "--place", "all", "--base", str(tmp_path),
          "--out", str(tmp_path / "out")]
  assert main(args) == 0 and main([*args, "--coll", "places"]) == 0
  assert seen == [(["ONMS:AAA", "ONMS:BBB"], None), (["NMS:AAA", "NMS:BBB"], "places")]


def test_tries_rest_between_failures_and_raise_the_last():
  calls, sleeps = [], []

  def fn():
    calls.append(1)
    raise OSError("down")
  with pytest.raises(OSError, match="down"):
    run_with_tries(fn, 3, rest_s=(600, 1800), sleep=sleeps.append)
  assert len(calls) == 3 and sleeps == [600, 1800]


def test_the_summary_shows_columns_that_are_not_exact():
  c = compare_rows(table(mean=(1.0, math.nextafter(2.0, 3.0), 3.0)), table())
  r = {"variable": "v", "place_id": "P", "rows": c, "rows_verdict": rows_verdict(c), "provenance": {"differ": {}},
       "bytes": {"equal": False}, "chunks": {"compared": 0}, "engine_seconds": 1.0}
  assert "mean (max 4.4e-16 (1 ulp), 1 rows)" in summary_markdown([r])


def test_a_try_that_finishes_chunks_resets_the_count():
  # schedule.ts: a place is given up only after `attempts` tries in a row that finish no chunk
  done, sleeps = [0], []

  def fn():
    done[0] += 1 if len(sleeps) < 3 else 0      # the first three tries each finish a chunk, then none do
    raise OSError("down")
  with pytest.raises(OSError):
    run_with_tries(fn, 2, rest_s=(1, 2), sleep=sleeps.append, progress=lambda: done[0])
  assert sleeps == [1, 1, 1, 1]   # three tries with progress, then two without: the second gives up
