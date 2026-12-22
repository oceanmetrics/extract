"""om_extract.readers.arco and engine_arco: the statistics of a Copernicus Marine dataset from its own STAC and ARCO Zarr
store (no ERDDAP), one test per rule, on the synthetic store of fixtures_arco (no network). The anchor is parity: the
same grid and values served as a fake ERDDAP and as a Zarr store give the same mask and the same statistics."""
import datetime as dt
import json

import numpy as np
import pyarrow.parquet as pq
import pytest

from fixtures_arco import FILL, PRODUCT, FakeArco
from fixtures_chunks import FakeErddap
from fixtures_engine import collection, wkb
from om_extract.engine import extract, stats_provenance
from om_extract.engine_arco import extract_arco
from om_extract.readers import arco
from om_extract.stac import write_stats
from om_extract.values import provenance_for, values_rows

PID = "TEST:square"
DS = "synth_mod_glo_phy_my_1deg_P1D-m"
TODAY = dt.date(2026, 12, 22)
STATS = ("date", "n", "mean", "mean_wt", "sd", "min", "max", "p10", "p90", "weight_sum")


def run_arco(tmp_path, fake, *, place="square", var="sst", ds=DS, today=TODAY, **kw):
  return extract_arco(ds, PID, wkb(place), var, tmp_path / "chunks", product=PRODUCT, fetch=fake, today=today, **kw)


def rows(x):
  return x.stats.select(list(STATS)).to_pylist()


# ---- the dataset and its product --------------------------------------------------------------------------------------
@pytest.mark.parametrize("ds,product", [
  ("cmems_mod_glo_bgc-car_anfc_0.25deg_P1M-m", "GLOBAL_ANALYSISFORECAST_BGC_001_028"),
  ("cmems_mod_glo_bgc-plankton_anfc_0.25deg_P1M-m", "GLOBAL_ANALYSISFORECAST_BGC_001_028"),
  ("cmems_mod_glo_bgc-co2_anfc_0.25deg_P1M-m", "GLOBAL_ANALYSISFORECAST_BGC_001_028"),   # regression: a digit in the subset
  ("cmems_mod_glo_phy_anfc_0.083deg_P1D-m", "GLOBAL_ANALYSISFORECAST_PHY_001_024"),
  ("cmems_mod_glo_phy-so_anfc_0.083deg_P1M-m", "GLOBAL_ANALYSISFORECAST_PHY_001_024"),
  ("cmems_mod_glo_phy_my_0.083deg_P1M-m", "GLOBAL_MULTIYEAR_PHY_001_030"),
  ("cmems_mod_glo_bgc_my_0.25deg_P1M-m", "GLOBAL_MULTIYEAR_BGC_001_029"),
])
def test_the_product_of_a_dataset_comes_from_its_id(ds, product):
  assert arco.product_of(ds) == product and arco.is_cmems(ds)


def test_usf_erddap_ids_are_not_copernicus_marine_datasets_and_an_unknown_product_is_refused():
  assert not arco.is_cmems("cmems_salinity") and not arco.is_cmems("cmems_biogeochem_carbon")
  with pytest.raises(ValueError, match="no Copernicus Marine product"):
    arco.product_of("cmems_mod_arc_phy_anfc_6km_P1D-m")


def test_the_newest_version_is_read_and_a_part_is_not_a_version():
  doc = FakeArco(versions=("202311", "202406", "202211")).product_doc()
  assert arco.newest_item(doc, DS) == (f"{DS}_202406/dataset.stac.json", "202406")
  with pytest.raises(arco.ArcoError, match="lists no item"):
    arco.newest_item(doc, "other_dataset")


def test_describe_reads_the_product_and_the_item_and_tags_every_request():
  fake = FakeArco()
  seen = []
  info = arco.describe(DS, lambda u: seen.append(u) or fake(u), product=PRODUCT)
  assert (info.version, info.store, info.doi) == ("202501", fake.store, "10.0000/synth")
  assert info.variables["sst"] == {"unit": "degree_C", "standard_name": "sea_surface_temperature",
                                   "long_name": "Temperature"}
  assert info.citation == "E.U. Copernicus Marine Service Information; Synthetic Ocean Analysis; https://doi.org/10.0000/synth"
  assert all("x-cop-client=oceanmetrics-extract" in u and "x-cop-client-version=" in u for u in seen)
  doc = arco.dataset_collection(info)
  assert not any(k.startswith("erddap") for k in doc)
  assert [lk["rel"] for lk in doc["links"]] == ["self", "via", "cite-as", "license"]


# ---- the store ---------------------------------------------------------------------------------------------------------
def test_a_chunk_the_store_does_not_hold_reads_as_fill_and_fill_reads_as_nan():
  fake = FakeArco(missing={("sst", (0, 0, 0))})
  st = arco.ZarrStore(fake.store, fake)
  v = st.read("sst", ((0, 2), (0, 2), (14, 18)))          # columns 14, 15 in chunk 0; 16, 17 in chunk 1
  assert np.isnan(v[:, :, :2]).all()
  assert (v[0, :, 2:] == 1.0).all() and (v[1, :, 2:] == 2.0).all()
  assert st.reads == 2


def test_values_are_decoded_as_xarray_decodes_them():
  fake = FakeArco()
  st = arco.ZarrStore(fake.store, fake)
  st.meta["sst/.zattrs"].update({"scale_factor": 0.5, "add_offset": 10.0, "missing_value": 1.0})
  v = st.read("sst", ((0, 3), (0, 1), (0, 1)))            # days 1, 2, 3: 1 is the missing value
  assert np.isnan(v[0, 0, 0]) and v[1, 0, 0] == 11.0 and v[2, 0, 0] == 11.5
  raw = st.read_raw("sst", ((0, 1), (0, 1), (0, 1)))
  assert raw.dtype == np.float32 and raw[0, 0, 0] == 1.0
  assert FILL == np.float32(9.969209968386869e36)


def test_time_is_cf_decoded_to_whole_seconds():
  assert arco.decode_time(np.array([0, 24.0, 649128.0], dtype="float32"), "hours since 1950-01-01") == [
    dt.datetime(1950, 1, 1, tzinfo=dt.timezone.utc), dt.datetime(1950, 1, 2, tzinfo=dt.timezone.utc),
    dt.datetime(2024, 1, 20, tzinfo=dt.timezone.utc)]
  assert arco.decode_time(np.array([1.5]), "days since 2000-01-01 00:00:00")[0] == dt.datetime(
    2000, 1, 2, 12, tzinfo=dt.timezone.utc)
  with pytest.raises(arco.ArcoError):
    arco.decode_time(np.array([1]), "months since 2000-01-01")


def test_the_surface_is_the_level_nearest_zero():
  assert arco.surface_index(np.array([-5727.9, -2.6, -0.494])) == 2
  assert arco.surface_index(np.array([0.494, 1.5, 2.6])) == 0


# ---- the record's end -------------------------------------------------------------------------------------------------
def test_an_analysis_forecast_record_ends_fifteen_days_before_the_run():
  days = [dt.date(2026, 11, 20) + dt.timedelta(days=i) for i in range(41)]        # to 2026-12-30, the forecast
  assert days[arco.final_end("cmems_mod_glo_phy_anfc_0.083deg_P1D-m", days, 1.0, TODAY)] == dt.date(2026, 12, 7)
  assert arco.final_end("cmems_mod_glo_phy_my_0.083deg_P1D-m", days, 1.0, TODAY) == 40
  months = [dt.date(2026, m, 1) for m in range(9, 13)]
  assert months[arco.final_end("cmems_mod_glo_bgc-car_anfc_0.25deg_P1M-m", months, 30.5, TODAY)] == dt.date(2026, 11, 1)
  assert arco.final_end("cmems_mod_glo_bgc-car_anfc_0.25deg_P1M-m", months, 30.5, dt.date(2026, 12, 14)) == 1


def test_a_period_ends_on_its_day_its_month_or_its_last_step_day():
  assert arco.period_end(dt.date(2026, 2, 1), 30.4) == dt.date(2026, 2, 28)
  assert arco.period_end(dt.date(2026, 12, 1), 30.4) == dt.date(2026, 12, 31)
  assert arco.period_end(dt.date(2026, 3, 5), 1.0) == dt.date(2026, 3, 5)
  assert arco.period_end(dt.date(2026, 3, 5), 8.0) == dt.date(2026, 3, 12)


# ---- the engine --------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("place", ["square", "square_am"])
def test_parity_the_same_grid_from_a_zarr_store_and_from_erddap_gives_the_same_mask_and_statistics(tmp_path, place):
  erd = FakeErddap(end="2026-04-10T12:00:00Z")
  xe = extract(collection(), PID, wkb(place), "sst", chunks=tmp_path / "e", fetch=erd, sleep=lambda s: None)
  xa = run_arco(tmp_path / "a", FakeArco(end="2026-04-10"), place=place)
  key = lambda t: sorted(zip(t["latitude"].to_pylist(), t["longitude"].to_pylist(), t["weight"].to_pylist()))
  assert key(xa.mask) == key(xe.mask) and xa.mask_cells == xe.mask_cells > 0
  ra, re_ = rows(xa), rows(xe)
  assert len(ra) == len(re_) == 100
  for a, e in zip(ra, re_):
    assert (a["date"], a["n"], a["mean"], a["min"], a["max"]) == (e["date"], e["n"], e["mean"], e["min"], e["max"])
    for k in ("mean_wt", "sd", "p10", "p90", "weight_sum"):
      assert a[k] == pytest.approx(e[k], rel=1e-12, abs=1e-12)


def test_the_next_run_reads_only_the_new_last_chunk(tmp_path):
  x = run_arco(tmp_path, FakeArco(end="2026-04-10"))
  assert [c.split("_")[0] for c in sorted(p.name for p in __import__("pathlib").Path(x.chunk_dir).iterdir())] == [
    "2026-01-01", "2026-01-31", "2026-03-02", "2026-04-01"]                      # the store's time chunk: 30 days
  fake = FakeArco(end="2026-04-20")
  x2 = run_arco(tmp_path, fake)
  assert x2.fetched == [("2026-04-01", "2026-04-20")] and x2.rows == 110
  assert {r.split("/")[1].split(".")[0] for r in fake.chunk_reads()} == {"3"}    # only time chunk 3 was read
  assert rows(x2)[109]["mean"] == 110


def test_an_analysis_forecast_dataset_leaves_out_its_last_fifteen_days(tmp_path):
  x = run_arco(tmp_path, FakeArco(dataset="synth_mod_glo_phy_anfc_1deg_P1D-m", end="2026-04-10"),
               ds="synth_mod_glo_phy_anfc_1deg_P1D-m", today=dt.date(2026, 4, 12))
  assert x.end_date == "2026-03-28" and x.arco["stable_days"] == 15 and x.arco["record_end"] == "2026-03-28"


def test_a_3d_variable_is_read_at_its_surface_level(tmp_path):
  x = run_arco(tmp_path, FakeArco(end="2026-01-10", levels=3), var="sst3")
  assert x.arco["level_m"] == pytest.approx(0.494, abs=1e-6) and x.dataset.depth == pytest.approx(0.494, abs=1e-6)
  assert [r["mean"] for r in rows(x)][:3] == [201.0, 202.0, 203.0]              # + 100 x the surface's index, 2


def test_monthly_steps_are_dated_at_the_first_of_their_month(tmp_path):
  x = run_arco(tmp_path, FakeArco(start="2025-01-01", end="2025-12-01", monthly=True))
  assert [r["date"].isoformat() for r in rows(x)][:3] == ["2025-01-01", "2025-02-01", "2025-03-01"]
  assert x.dataset.time_step == "P1M" and x.rows == 12
  assert values_rows(x)[0]["time_grain"] == "month"


# ---- what is written --------------------------------------------------------------------------------------------------
def test_the_provenance_and_the_item_name_copernicus_marine_and_no_erddap(tmp_path):
  x = run_arco(tmp_path, FakeArco(end="2026-02-10"))
  files = write_stats(x, tmp_path / "stats", wkb("square"), "Square")
  prov = json.loads(files["provenance"].read_text())
  assert prov == stats_provenance(x, bytes_=prov["bytes"], generated=prov["generated"])
  cm = prov["copernicus_marine"]
  assert (cm["product"], cm["dataset"], cm["version"], cm["asset"]) == (PRODUCT, DS, "202501", "geoChunked")
  assert cm["stac_item"].endswith(f"{PRODUCT}/{DS}_202501/dataset.stac.json")
  assert not any("griddap" in k or "erddap" in k for k in prov)
  item = json.loads(files["item"].read_text())
  p = item["properties"]
  assert p["copernicus-marine:product"] == PRODUCT and p["copernicus-marine:dataset_version"] == "202501"
  assert not any("griddap" in k for k in p)
  related = [lk for lk in item["links"] if lk["rel"] == "related"]
  assert related[0]["href"] == cm["stac_item"]
  assert [lk["href"] for lk in item["links"] if lk["rel"] == "via"] == [
    f"https://data.marine.copernicus.eu/product/{PRODUCT}/description"]
  assert pq.read_table(files["parquet"]).num_rows == 41


def test_the_values_of_an_arco_run_are_a_copernicus_metric_with_the_dataset_cited(tmp_path):
  x = run_arco(tmp_path, FakeArco(end="2026-01-31"))
  vr = values_rows(x)
  assert vr[0]["indicator"] == f"copernicus:{DS}:sst:mean" and vr[0]["unit"] == "degree_C"
  pv = provenance_for(x, "0.0.0")
  assert pv["dataset"]["id"] == DS and pv["dataset"]["citation"].startswith("E.U. Copernicus Marine Service Information")
  assert pv["code"]["adapter"] == "om_extract.engine_arco" and "ARCO Zarr store" in pv["method"]
  assert pv["source_version"] == f"Copernicus Marine {PRODUCT} {DS}_202501"


def test_the_stats_collection_describes_a_copernicus_marine_dataset_from_its_stac(tmp_path, monkeypatch):
  from om_extract import stats_collection as sc
  cds = "cmems_mod_glo_phy_my_1deg_P1D-m"                  # a Copernicus Marine id, served by the synthetic product
  monkeypatch.setattr(arco, "product_of", lambda d: PRODUCT)
  x = run_arco(tmp_path, FakeArco(dataset=cds, end="2026-02-10"), ds=cds)
  files = write_stats(x, tmp_path / "stats", wkb("square"), "Square", coll="noaa_sanctuaries")
  fake = FakeArco(dataset=cds, end="2026-02-10")
  asked = []

  def fetch(url):
    asked.append(url.split("?")[0])
    return fake(url) if url.startswith("https://stac.") else None
  unit = {"place_id": PID, "coll": "noaa_sanctuaries", "dataset_id": cds, "variable": "sst"}
  res = sc.rebuild([unit], tmp_path / "out", local_items=[files["item"]], fetch=fetch, updated="2026-12-22T00:00:00Z")
  c = json.loads(res["collection"].read_text())
  assert not any("/erddap/" in u for u in asked)
  src = [lk for lk in c["links"] if lk["rel"] == "related" and lk["title"].startswith("source dataset")]
  assert src[0]["href"].endswith(f"{PRODUCT}/{cds}_202501/dataset.stac.json")
  assert {"name": "Synthetic Ocean Centre", "roles": ["producer"]} in c["providers"]
