"""om_extract.places: one WKB row of a GeoParquet places file, read by place_id (a synthetic two-row file in a tmp dir),
and the collection of a place id: the one default, its inverse, and the alias of the superseded sanctuary ids."""
import json

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from shapely.geometry import box

from om_extract.places import (AUTHORITY_COLLECTIONS, PlaceNotFound, canonical_coll, canonical_place_id, coll_prefix,
                               default_coll, default_coll_rule, place_collection, place_geometry, place_ids,
                               place_record, places_href, sanctuary_ids)

A = box(10, 20, 11, 21).wkb
B = box(-180, 0, -179, 1).wkb


def write_places(base, coll="places", ids=("NMS:AAA", "NMS:BBB"), geoms=(A, B), row_group_size=None):
  d = base / coll
  d.mkdir(parents=True)
  geo = {"version": "1.1.0", "primary_column": "geometry",
         "columns": {"geometry": {"encoding": "WKB", "geometry_types": ["Polygon"]}}}
  t = pa.table({"place_id": list(ids), "name": [i.split(":")[1] for i in ids], "geometry": pa.array(geoms, pa.binary())})
  t = t.replace_schema_metadata({"geo": json.dumps(geo)})
  pq.write_table(t, d / "places.parquet", row_group_size=row_group_size)


def test_one_place_is_its_stored_wkb(tmp_path):
  write_places(tmp_path)
  assert place_geometry("NMS:AAA", "places", tmp_path) == A
  assert place_geometry("NMS:BBB", "places", tmp_path) == B


def test_one_row_group_per_place_still_finds_each(tmp_path):
  write_places(tmp_path, row_group_size=1)
  assert pq.ParquetFile(tmp_path / "places" / "places.parquet").metadata.num_row_groups == 2
  assert place_geometry("NMS:BBB", "places", tmp_path) == B


def test_an_unknown_place_raises(tmp_path):
  write_places(tmp_path)
  with pytest.raises(PlaceNotFound, match="no place NMS:ZZZ in the places collection"):
    place_geometry("NMS:ZZZ", "places", tmp_path)


def test_the_ids_of_a_collection_by_prefix(tmp_path):
  write_places(tmp_path, ids=("NMS:BBB", "PSGID:1"), geoms=(A, B))
  assert place_ids("places", tmp_path, "NMS:") == ["NMS:BBB"]
  assert place_ids("places", tmp_path) == ["NMS:BBB", "PSGID:1"]


def test_the_href_is_base_coll_places_parquet():
  assert places_href("places", "https://storage.oceanmetrics.io/gazetteer/") == \
    "https://storage.oceanmetrics.io/gazetteer/places/places.parquet"


def test_the_index_names_a_place_collection(tmp_path):
  (tmp_path / "index").mkdir()
  pq.write_table(pa.table({"place_id": ["NMS:AAA", "MRGID:1"], "collection": ["places", "mr_eez"]}),
                 tmp_path / "index" / "places_index.parquet")
  assert place_collection("MRGID:1", tmp_path) == "mr_eez"
  with pytest.raises(PlaceNotFound):
    place_collection("MRGID:2", tmp_path)


# -- the collection of a place id ---------------------------------------------------------------------------------------
def test_the_default_collection_of_onms_is_noaa_sanctuaries_of_nms_places_else_the_authority_lowercased():
  assert [default_coll(p) for p in ("ONMS:FKNMS", "NMS:FKNMS", "MRGID:8371", "TEST:square")] == [
    "noaa_sanctuaries", "places", "mrgid", "test"]
  assert default_coll("ONMS:florida-keys-national-marine-sanctuary") == "noaa_sanctuaries"


def test_the_default_is_one_function_wherever_it_is_imported_from():
  import om_extract.engine as engine
  import om_extract.values as values
  assert engine.default_coll is default_coll and values.default_coll is default_coll


def test_the_default_in_words_is_built_from_the_rule():
  assert default_coll_rule() == "ONMS: is noaa_sanctuaries, NMS: is places, any other authority lowercased"


def test_the_prefix_of_a_collection_is_the_inverse_of_the_default():
  assert (coll_prefix("noaa_sanctuaries"), coll_prefix("places"), coll_prefix("mr_eez")) == ("ONMS:", "NMS:", "")
  assert all(default_coll(coll_prefix(c) + "X") == c for c in AUTHORITY_COLLECTIONS.values())


def test_the_canonical_id_rewrites_the_nms_prefix_and_nothing_else():
  assert canonical_place_id("NMS:FKNMS") == "ONMS:FKNMS"
  assert [canonical_place_id(p) for p in ("ONMS:FKNMS", "MRGID:8371", "NERRS:NMS:1", "XNMS:A", "nms:fknms", "NMS", "")] == [
    "ONMS:FKNMS", "MRGID:8371", "NERRS:NMS:1", "XNMS:A", "nms:fknms", "NMS", ""]
  assert canonical_place_id("NMS:A:B") == "ONMS:A:B"                  # only the prefix: the rest is kept as it is
  assert default_coll(canonical_place_id("NMS:FKNMS")) == canonical_coll(default_coll("NMS:FKNMS"))


def test_the_canonical_collection_of_places_is_noaa_sanctuaries_and_any_other_is_itself():
  assert canonical_coll("places") == "noaa_sanctuaries"
  assert [canonical_coll(c) for c in ("noaa_sanctuaries", "mr_eez", "noaa_nerrs")] == ["noaa_sanctuaries", "mr_eez", "noaa_nerrs"]


def two_sanctuary_collections(base):
  """the transition: the new collection and the legacy one published side by side (the legacy with a row of another
  authority, as it once held)"""
  write_places(base, "noaa_sanctuaries", ids=("ONMS:BBB", "ONMS:AAA"), geoms=(B, A))
  write_places(base, "places", ids=("NMS:BBB", "NMS:AAA", "PSGID:1"), geoms=(A, B, A))


def test_a_geometry_is_read_from_the_collection_of_its_id_unless_one_is_given(tmp_path):
  two_sanctuary_collections(tmp_path)
  assert place_geometry("ONMS:AAA", base=tmp_path) == A and place_geometry("NMS:AAA", base=tmp_path) == B
  assert place_geometry("NMS:AAA", "places", tmp_path) == B
  r = place_record("ONMS:BBB", None, tmp_path, tmp_path / "none")
  assert (r["wkb"], r["name"], r["coll"]) == (B, "BBB", "noaa_sanctuaries")
  assert place_record("NMS:BBB", None, tmp_path, tmp_path / "none")["coll"] == "places"
  with pytest.raises(PlaceNotFound, match="no place NMS:AAA in the noaa_sanctuaries collection"):
    place_geometry("NMS:AAA", "noaa_sanctuaries", tmp_path)                   # no alias is applied on a read


def test_all_places_are_the_sanctuaries_of_the_collection_given_by_default_noaa_sanctuaries(tmp_path):
  two_sanctuary_collections(tmp_path)
  write_places(tmp_path, "noaa_nerrs", ids=("NERRS:WEL", "ONMS:ODD"), geoms=(A, B))
  assert sanctuary_ids(base=tmp_path) == ["ONMS:AAA", "ONMS:BBB"]
  assert sanctuary_ids("places", tmp_path) == ["NMS:AAA", "NMS:BBB"]        # the legacy collection: its NMS: ids, as before
  assert sanctuary_ids("noaa_nerrs", tmp_path) == ["NERRS:WEL", "ONMS:ODD"]  # no authority of its own: every id
  assert place_ids(base=tmp_path) == ["ONMS:AAA", "ONMS:BBB"]
