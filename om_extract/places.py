"""Place geometry from the gazetteer: one WKB row of `<base>/<coll>/places.parquet`, read by range.

erddap-places reads the published `places/places.parquet` (`stats.ts:51-54`, the 18 `NMS:*` rows, WKB in the GeoParquet
`geometry` column); the app reads one row of any collection by range with hyparquet (`placeGeometry()`,
`readParquetPlace()`). Here DuckDB's `read_parquet` with a `place_id =` filter does the same: the filter is pushed down
to the row groups whose `place_id` statistics admit the id, and over HTTP only those byte ranges are read. `base` is a
URL (`https://storage.oceanmetrics.io/gazetteer`) or a local directory.

`places_index` (`<base>/index/places_index.parquet`) names each place's collection (`collection`), so
`place_collection()` finds where a place's geometry lives when the id alone does not say.

**The collection of a place id** is stated once, here: `default_coll()` (`AUTHORITY_COLLECTIONS`, else the authority
lowercased). Every default of the package goes through it (`engine.extract()`'s values rows, `run()`, the CLI's
`--coll`, `place_geometry()`, `place_record()`, the parity harness, the Item's `gazetteer:collection`), and
`coll_prefix()` is its inverse, so the ids `--place all` lists (`sanctuary_ids()`) cannot disagree with their
collection.

**The sanctuaries** are one collection, `noaa_sanctuaries` (the 18 sites of NOAA's Office of National Marine
Sanctuaries, ids `ONMS:<CODE>`). It replaces the legacy `places` collection (the same 18, ids `NMS:<CODE>`), which is
published beside it during the transition and then retired: an `NMS:` id keeps resolving to `places` for as long as
that collection exists, and a unit asked for `NMS:<CODE>` in `places` is still that unit. `canonical_place_id()` and
`canonical_coll()` are the alias for callers that migrate (a units list, an adapter); no run applies them.
"""
from __future__ import annotations

from pathlib import Path

GAZETTEER_BASE = "https://storage.oceanmetrics.io/gazetteer"

# -- the collection of a place id --------------------------------------------------------------------------------------
#: the one sanctuary collection of the gazetteer: the Office of National Marine Sanctuaries' 18 sites, `ONMS:<CODE>`
SANCTUARIES_COLLECTION = "noaa_sanctuaries"
#: the legacy collection of the same 18 (`NMS:<CODE>`), published during the transition, then retired
LEGACY_COLLECTION = "places"
#: the collection of an id authority where it is not the authority lowercased (the one statement of the default)
AUTHORITY_COLLECTIONS = {"ONMS": SANCTUARIES_COLLECTION, "NMS": LEGACY_COLLECTION}
#: a superseded id authority, and a superseded collection, to the one that replaces it
SUPERSEDED_AUTHORITIES = {"NMS": "ONMS"}
SUPERSEDED_COLLECTIONS = {LEGACY_COLLECTION: SANCTUARIES_COLLECTION}


def default_coll(place_id: str) -> str:
  """The gazetteer collection of a place id by its authority (the text before the first colon): `ONMS:` is
  `noaa_sanctuaries`, `NMS:` is `places` (the legacy collection, for as long as it is published), any other the
  authority lowercased (`MRGID:8371` is `mrgid`). The one statement of the default (`AUTHORITY_COLLECTIONS`)."""
  auth = place_id.split(":", 1)[0]
  return AUTHORITY_COLLECTIONS.get(auth, auth.lower())


def default_coll_rule() -> str:
  """`default_coll()` in words, for a help text: `ONMS: is noaa_sanctuaries, NMS: is places, any other authority
  lowercased` (built from `AUTHORITY_COLLECTIONS`, so the words cannot drift from the rule)."""
  return ", ".join([*(f"{a}: is {c}" for a, c in AUTHORITY_COLLECTIONS.items()), "any other authority lowercased"])


def coll_prefix(coll: str) -> str:
  """The id prefix of a collection's own places, the inverse of `default_coll()`: `ONMS:` for `noaa_sanctuaries`,
  `NMS:` for `places`, and `""` (every id) for a collection no authority is mapped to."""
  return next((f"{a}:" for a, c in AUTHORITY_COLLECTIONS.items() if c == coll), "")


def canonical_place_id(place_id: str) -> str:
  """A place id in the id space that is kept: `NMS:<CODE>` is `ONMS:<CODE>` (a pure prefix change, the code kept as
  it is); every other id (`ONMS:FKNMS`, `MRGID:8371`, an id without a colon) is returned unchanged."""
  auth, sep, rest = place_id.partition(":")
  return f"{SUPERSEDED_AUTHORITIES[auth]}:{rest}" if sep and auth in SUPERSEDED_AUTHORITIES else place_id


def canonical_coll(coll: str) -> str:
  """A collection slug as the one that is kept: `places` is `noaa_sanctuaries`; any other slug is returned unchanged."""
  return SUPERSEDED_COLLECTIONS.get(coll, coll)


class PlaceNotFound(LookupError):
  """No row for the place id in the collection (or the index)."""


def _href(base: str | Path, *parts: str) -> str:
  b = str(base).rstrip("/")
  return "/".join([b, *parts])


def _connect():
  import duckdb
  con = duckdb.connect(":memory:")
  con.execute("SET enable_progress_bar = false")
  # the geometry column as the stored WKB bytes, not DuckDB's GEOMETRY type (1.5 cannot cast that back to BLOB)
  con.execute("SET enable_geoparquet_conversion = false")
  return con


def places_href(coll: str, base: str | Path = GAZETTEER_BASE) -> str:
  """`<base>/<coll>/places.parquet`."""
  return _href(base, coll, "places.parquet")


def place_geometry(place_id: str, coll: str | None = None, base: str | Path = GAZETTEER_BASE) -> bytes:
  """The WKB geometry of `place_id` in `<base>/<coll>/places.parquet` (`coll` default: `default_coll(place_id)`), the
  stored bytes (GeoParquet conversion is off, so DuckDB reads the column as BLOB). Raises `PlaceNotFound`."""
  coll = coll or default_coll(place_id)
  con = _connect()
  try:
    row = con.execute(f"SELECT geometry FROM read_parquet('{places_href(coll, base)}') WHERE place_id = ? LIMIT 1",
                      [place_id]).fetchone()
  finally:
    con.close()
  if row is None:
    raise PlaceNotFound(f"no place {place_id} in the {coll} collection ({places_href(coll, base)})")
  return bytes(row[0])


def place_ids(coll: str | None = None, base: str | Path = GAZETTEER_BASE, prefix: str = "") -> list[str]:
  """Every place id of a collection (default `noaa_sanctuaries`) that starts with `prefix`, sorted."""
  coll = coll or SANCTUARIES_COLLECTION
  con = _connect()
  try:
    rows = con.execute(f"SELECT place_id FROM read_parquet('{places_href(coll, base)}') WHERE starts_with(place_id, ?) "
                       "ORDER BY place_id", [prefix]).fetchall()
  finally:
    con.close()
  return [r[0] for r in rows]


def sanctuary_ids(coll: str | None = None, base: str | Path = GAZETTEER_BASE) -> list[str]:
  """The ids `--place all` stands for: the places of `coll` (default `noaa_sanctuaries`) under the collection's own
  prefix (`coll_prefix()`), sorted: the 18 `ONMS:` ids of `noaa_sanctuaries`, the 18 `NMS:` ids of `places`, every id
  of any other collection."""
  coll = coll or SANCTUARIES_COLLECTION
  return place_ids(coll, base, coll_prefix(coll))


def place_collection(place_id: str, base: str | Path = GAZETTEER_BASE) -> str:
  """The collection slug of a place from `<base>/index/places_index.parquet` (its `collection` column)."""
  con = _connect()
  try:
    row = con.execute(f"SELECT collection FROM read_parquet('{_href(base, 'index', 'places_index.parquet')}') "
                      "WHERE place_id = ? LIMIT 1", [place_id]).fetchone()
  finally:
    con.close()
  if row is None:
    raise PlaceNotFound(f"no place {place_id} in the places index")
  return str(row[0])


def internal_dir() -> Path:
  """The build machine's private copies of the reference collections (`$PLACES_INTERNAL`, else
  `~/data/oceanmetrics/places-internal`): `<slug>/places.parquet` at full resolution, never published, read in place
  (as erddap-places' `internalParquet()` and the Copernicus Marine place producer read them)."""
  import os
  return Path(os.environ.get("PLACES_INTERNAL") or Path.home() / "data" / "oceanmetrics" / "places-internal")


def place_record(place_id: str, coll: str | None = None, base: str | Path = GAZETTEER_BASE,
                 internal: str | Path | None = None) -> dict:
  """A place's geometry, name and where they were read: the private full-resolution copy
  `<internal>/<coll>/places.parquet` when this machine holds one (a reference collection, `mr_*`), else the published
  `<base>/<coll>/places.parquet` (`coll` default: `default_coll(place_id)`). Returns `{"wkb", "name", "coll", "href",
  "copy"}` (`copy` is `internal` or `published`; the name is the place id when the file has no `name`). Raises
  `PlaceNotFound`."""
  coll = coll or default_coll(place_id)
  own = Path(internal if internal is not None else internal_dir()) / coll / "places.parquet"
  href, copy = (str(own), "internal") if own.is_file() else (places_href(coll, base), "published")
  con = _connect()
  try:
    cols = [r[0] for r in con.execute(f"DESCRIBE SELECT * FROM read_parquet('{href}')").fetchall()]
    name = "name" if "name" in cols else "place_id"
    row = con.execute(f"SELECT geometry, {name} FROM read_parquet('{href}') WHERE place_id = ? LIMIT 1",
                      [place_id]).fetchone()
  finally:
    con.close()
  if row is None:
    raise PlaceNotFound(f"no place {place_id} in the {coll} collection ({href})")
  return {"wkb": bytes(row[0]), "name": str(row[1] if row[1] is not None else place_id), "coll": coll, "href": href,
          "copy": copy}
