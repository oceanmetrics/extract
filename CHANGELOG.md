# om-extract 0.7.1 (2026-12-22)

- `om-extract compare --allow-filled DAYS` (`parity.gate(filled=)`, `compare_files(filled=)`): the days named are set
  aside when the published file lacks them and listed as `filled_dates`. Coral Reef Watch's ERDDAP did not serve 1996-04-03
  when nine sanctuaries' published files were made; a fresh fetch adds it inside their window, which the criterion refuses
  as a middle day, so a lost chunk store would have stopped those 18 series for good. A day not named still fails; a named
  day the published file has is compared as any other.
- `om-extract run --refetch DAYS` (`engine.extract_chunked(refetch=)`, `chunks.holding()`): with `--chunks`, the chunks that
  hold those days are fetched again, so a unit whose chunks predate the day can add it. Tests for both.

# om-extract 0.7.0 (2026-12-22)

- **The statistics of a Copernicus Marine dataset come from Copernicus Marine's own ARCO store** (README "Readers:
  Copernicus Marine ARCO stores"): `om-extract run --cmems <dataset id> --chunks DIR [--stats-dir DIR]`
  (`run.run(cmems=)`, `engine_arco.extract_arco()`), in place of `--collection`. The dataset of the newest version is
  found in Copernicus Marine's STAC and its `geoChunked` Zarr store is read anonymously over HTTPS
  (`readers/arco.py`: `describe()`, `ZarrStore`, `decode_time()`, `surface_index()`, `final_end()`): no login, no
  Toolbox and no ERDDAP. The rule, the mask, the chunk store, the SQL and the files are the chunked engine's; the
  parity test gives the same mask and statistics from a Zarr store as from an ERDDAP on one grid. The surface level is
  the level nearest 0 m; an analysis-forecast dataset (`_anfc_`) ends at the last step whose period ended 15 days
  before the run (its forecast and the two weeks its analysis revises are left out); a chunk the store lacks reads as
  fill. Every request carries `x-cop-client=oceanmetrics-extract` and the version.
- Such a run's provenance has a `copernicus_marine` block (product, dataset, version, DOI, citation, STAC item, store,
  asset, level, the record's end) in place of the griddap keys; its Item has `copernicus-marine:*` properties and links
  the dataset's STAC item; its values are the metric `copernicus:<dataset>:<variable>:mean` (`values.ARCO_FAMILY`)
  with the product cited. `stats-collection` describes a Copernicus Marine dataset from its STAC, never from an ERDDAP
  collection. The ERDDAP path is unchanged.
- `numcodecs` is a dependency (the stores' blosc chunks).

# om-extract 0.6.11 (2026-12-21)

- The accept list may end with a column `dates_filled` (`parity.ACCEPT_FILLED`): the days the published file lacks inside
  its window that the unit's new file may add. Coral Reef Watch's 1996-04-03 is missing from published files whose
  chunks were fetched before the ERDDAP served it; a listed unit's new mask fetches fresh chunks that have it, with more
  cells than the mask gained, so 0.6.10's rule does not cover it and the list refused all ten listed `dhw_5km` units
  (the Dashboards' daily run 50854571956). A day not named is still refused; a named day still fits the listed mask. A
  list without the column reads as before. Tests for the reader and the rule.

# om-extract 0.6.10 (2026-12-21)

- `parity.mask_change()`: a date only the engine's file has is part of the listed change when the gained cells alone can
  hold it (no more than the listed cells gained and their weight). With the old mask five sanctuaries had no data on Coral
  Reef Watch's 1996-04-03 and their gained cells have some, so the list refused all ten of their listed units for
  "1 date(s) added" (the Dashboards' daily run of 2026-12-21). A new date with more cells or weight is still refused.
  Regression test.

# om-extract 0.6.9 (2026-12-20)

- `om-extract compare --accept-mask LIST` (`parity.gate(accept=, mask_cells=)`, `parity.compare_files(accept=)`,
  `parity.read_accept_list()`, `parity.mask_change()`): a reviewed list of the units whose mask gained cells (0.6.8) lets
  each of them replace its published file once. A unit that passes the criterion never reaches the list, and a unit
  that is not listed has the verdict it had. A listed unit passes only when the two files show the listed change and
  nothing else: `mask_cells` of the two provenances is the listed old and new count, the dates are the same, every date
  gains between none and all of the listed cells and weight, and the published cells are still there (README "The
  accept list"). The verdict reads `PASS -> the mask change accepted by the list (230 -> 233 cells, weight 122.457 ->
  122.866)`. Without the option nothing changes.
- The words say "metric" for a dataset summarised over a place, where they said "indicator" (the README, the package
  description). No name, path, id or field changes: the `indicator` column and the `indicators/` folder are the same.

# om-extract 0.6.8 (2026-12-20)

- The mask no longer leaves out partial cells of a narrow outline. `grid_mask()` weighs every cell a ring of the place
  passes through, where it weighed the 8 neighbours of the cells whose centre is inside (and, when no centre was
  inside, the cells a part's bbox overlaps). Where an outline is narrower than a grid cell (a coastal strip), a partly
  covered cell with no such neighbour was left out with its share. What changes for a user: the statistics of such a
  place gain the cells that were missing. Nothing else changes: no cell that was in a mask has another weight, the
  cells whose centre is inside are the same, and a place that gains no cell has the same rows, bit for bit.
- Measured on the parity fixtures: the Hawaiian Islands Humpback Whale sanctuary gains 3 cells on the 0.05 deg grid
  (230 to 233 rows; 15, 14 and 12 % of a cell; the sum of the weights 122.457 to 122.866) and 2 on the 1/12 deg grid (109
  to 111 rows; 28 and 29 %; 43.666 to 44.232). Florida Keys, Channel Islands and Papahānaumokuākea gain none on the
  grids they are tested on.
- A unit whose mask gains cells has another mask key, so its chunk store starts over (`chunks.mask_key()`), and where
  a gained cell has data its statistics differ from a file published by an earlier version (`n`, `mean_wt`,
  `weight_sum` and the columns over the cells). The parity criterion does not allow that, so `om-extract compare`
  fails for such a unit until its record is recomputed. A unit whose mask is unchanged keeps its key and its chunks.
- It is the engine's fix of 0.1.4 (`@oceanmetrics/engine`, `mask.ts` `crossed()`), ported operation for operation, and
  the engine is now what the port is held to: `tests/fixtures/mask/make_expected.mjs --engine <platform>/packages/engine`
  writes the parity fixtures from the engine's own `mask.ts`, `wkb.ts` and `lobes.ts` (erddap-places' files before;
  `--lib` still reads that layout). Regenerated from engine 0.1.3, the old rule, all 15 cases are the rows the
  erddap-places fixtures held; from 0.1.4 the two Humpback Whale cases gain their cells and the other 13 are unchanged.
- Tests: the regression case of the engine (a block with an arm a fifth of a cell high through four more cells, both
  methods); `tests/test_mask_crosscheck.py`, the mask against R's `exactextractr` coverage fractions for three
  sanctuary outlines (each weight within 1e-3, the sum within 2e-5; `tests/fixtures/crosscheck/`, a copy of the
  engine's fixture); the cells a segment passes through, computed with arrays, held to the TypeScript loop written
  out. The stale-fixture test reads a platform checkout (`$OM_PLATFORM_DIR`, else the sibling `../platform`). A checkout
  whose engine is older than the one the fixtures were written from is skipped, not failed: it is the checkout that
  is behind.

# om-extract 0.6.7 (2026-12-19)

- One sanctuary collection. The gazetteer's sanctuaries are `noaa_sanctuaries` (the 18 sites of NOAA's Office of
  National Marine Sanctuaries, ids `ONMS:<CODE>`); it replaces the legacy `places` (the same 18 codes, ids
  `NMS:<CODE>`), which stays published beside it during the transition. `om-extract run --place ONMS:FKNMS ...` needs
  no `--coll`: the collection of an `ONMS:` id defaults to `noaa_sanctuaries` (it was `onms`, which is no collection),
  so the geometry is read there and the values file is `coll=noaa_sanctuaries`. An `NMS:` id still defaults to
  `places`, and such a unit is written as before.
- `places.default_coll()` is the one statement of that default (`engine.default_coll` is the same function, and
  `places.default_coll_rule()` is the words the `--coll` help prints). `places.place_geometry()`,
  `places.place_record()` and `parity.run_parity()` take `coll=None` and resolve it from the place id (they defaulted
  to `places` whatever the id); `places.place_ids()` defaults to `noaa_sanctuaries`.
- `om-extract parity --place all` lists the sanctuaries of the collection it is given (`places.sanctuary_ids()`,
  by the collection's own prefix, `places.coll_prefix()`): the `ONMS:` ids of `noaa_sanctuaries` by default, the `NMS:`
  ids of `--coll places` as before, every id of any other collection. `--coll` no longer defaults to `places`: without
  it each place's collection comes from its id.
- `places.canonical_place_id()` (`NMS:FKNMS` is `ONMS:FKNMS`; only the `NMS:` prefix is rewritten, any other id is
  returned unchanged) and `places.canonical_coll()` (`places` is `noaa_sanctuaries`): the alias for callers that
  migrate (a units list, an adapter). No run applies them: a unit asked for `NMS:<CODE>` in `places` is still that unit.
- The stats Item (`stac.build_item()`, `stac.write_stats()`, `om-extract run --stats-dir`): with no collection given,
  `gazetteer:collection` and the link to the place's collection are those of the place id (they were `places` whatever
  the id); the link to `noaa_sanctuaries` is titled `NOAA National Marine Sanctuaries` (`stac.collection_title()`);
  the example id of the `place_id` column in `table:columns` is `ONMS:HIHWNMS` for every collection but `places`
  (`stac.table_columns()`). The Item of a `places` unit is the same bytes as before.
- The stats collection (`om-extract stats-collection`, `stats_collection.rebuild()`) lists the units of
  `noaa_sanctuaries` as well as those of `places` (`stats_collection.is_listed()`); its `related` links to the place
  collections, the collection named in its description and the example id of its `table:columns` follow the
  collections of the listed units. From a list of `places` units alone it is the same bytes as before.

# om-extract 0.6.6 (2026-12-03)

- The S3 bucket is retired (read-only, then deleted): no run reads it. `om_extract.storage.read_host(*candidates)` is
  `resolve_storage_host()` for a host that is READ, and never returns a retired host (`RETIRED_HOSTS`: the path-style
  and virtual-hosted S3 addresses): a setting that names one (`OM_STORAGE=s3`, `--host s3`, the url) warns and reads
  `https://storage.oceanmetrics.io`. `storage_host_from_env()` and `om-extract stats-collection --host` go through it,
  so the rollback `OM_STORAGE=s3` of 0.6.3 is gone.
- `S3_PATH_STYLE` and `S3_VIRTUAL_HOST` stay, as the `from_` hosts of `rewrite_storage_urls()` only: hrefs that older
  published files carry are still moved to the storage host at read time.
- Tests: `tests/test_no_s3.py` fails when executed code (the package, the workflow, `pyproject.toml`) names the S3 host
  or the bucket outside its two-entry allow-list (those two constants); the README's DuckDB example reads the storage host.

# om-extract 0.6.5 (2026-10-24)

- `om_extract.stats_collection`: the stats STAC Collection `gazetteer/stats/collection.json` and `stats.thumb.png`,
  erddap-places' `buildCollection()`, `writeThumbnail()` and `listedItems()` (`precompute/src/stac.ts`, ec67849) in
  Python, rebuilt from the published Items (`rebuild()`, `build_collection()`, `listed_refs()`, `order_refs()`,
  `dataset_providers()`, `dataset_via()`, `write_thumbnail()`, `read_units()`). Why: since 2026-10-24 the engine
  publishes every Item and erddap-places' precompute is off, so its collection froze (ledger week 6).
- `om-extract stats-collection --units TSV --out DIR [--items DIR ...] [--host URL]`: what indicators' daily job runs
  after the Items; exit 1 and nothing written on a read error.
- Tests: one per rule on synthetic Items, and the rebuild from the 346 published Items reproduces erddap-places' last
  collection.json byte for byte but `updated`, and its thumbnail.

# om-extract 0.6.4 (2026-10-24)

- The publish gate: `parity.gate(engine, ref, allow_newer=False)` and `split_newer()`. With `allow_newer` the engine's
  rows dated after the published table's last date (the engine caught up) are set aside and listed as `newer_dates`,
  and the rest must meet the criterion; a key only in the engine's table on or before that date (a missing middle day)
  fails, as does any key only in the published table; `ref` None is the first publish and passes; a published table
  with no rows has no last date, so an engine row against it fails. `compare_files(engine, ref, allow_newer=)` takes
  `ref=None`, and `verdict_line()` is the one line a workflow prints.
- `om-extract compare ENGINE [REF] --allow-newer --first-publish`: the gate of indicators' `requests.yml` (ledger
  2026-10-24, week 1); `--first-publish` in place of REF when there is no published file; REF and `--first-publish`
  together, or neither, exit 2. The text output adds a `window:` line under `--allow-newer`.

# om-extract 0.6.3 (2026-10-23)

- `om_extract.storage.DEFAULT_STORAGE_HOST` is now `STORAGE_HOST` (`https://storage.oceanmetrics.io`), flipped with
  `@oceanmetrics/catalog` 0.6.0. Why: the storage cutover of 2026-10-23 is done (`storage.oceanmetrics.io` is served by
  the om-gazetteer Worker from R2, and `platform/scripts/storage-check.sh` passes 21 of 21 on it), so every
  `storage_url()` without a host, and every run without `OM_STORAGE`, reads the bucket from the storage host. Rollback:
  `OM_STORAGE=s3` per run.
- tests: `OM_STORAGE_CASES` points `tests/test_storage.py` at another copy of the platform's case table (a branch in a
  worktree); the default stays the sibling checkout.

# om-extract 0.6.2 (2026-10-23)

- DuckDB pinned to exactly 1.5.5 (was `>=1.4`, resolved to 2.0.0), the runner's version: the parity criterion asks for
  byte-identical stats files under the same DuckDB with one thread, and a parquet records its writer's version.
- The parity criterion Ben accepted for build week 1 is the harness's verdict: `parity.verdict(cmp)` passes when the
  schema and the keys are the same with one row per key in the engine's file, every column but the sums (`SUM_COLUMNS`:
  `mean`, `mean_wt`, `sd`, `weight_sum`, categorical `weight`, `frac_area`) is `==`, and the sums are within `SUM_REL`
  = 1e-9 relative; a key the published file carries twice (the duplicated-date bug) is counted, not failed.
  `rows_verdict()` now says `exact`, `within the criterion (...)` or `differs` (was `float sums differ`, 1e-12), and
  `parity.json` carries the `verdict`. `compare_rows()` adds `keys_only_ref` and `keys_only_engine` (distinct keys).
- New `om-extract compare ENGINE.parquet REF.parquet [--json FILE]` (`parity.compare_files()`, `compare_text()`):
  two stats files by the criterion and their bytes; exit 1 when the criterion fails.

# om-extract 0.6.1 (2026-10-23)

- New `om_extract.storage`, the python twin of `@oceanmetrics/catalog/storage` (platform catalog 0.5.1, build week 6
  step 0): the hosts `STORAGE_HOST`, `S3_PATH_STYLE`, `S3_VIRTUAL_HOST`, `WORKER_PREVIEW` (`STORAGE_HOSTS` by name),
  `DEFAULT_STORAGE_HOST` (path-style S3 until the DNS cutover flips it), `storage_url(key, host=, api_key=)`,
  `rewrite_storage_urls(value, from_, to)` (text, or a JSON value walked; any other host untouched),
  `rewrite_storage_urls_counted()`, `count_storage_urls()`, `parse_storage_host()`, `resolve_storage_host()` and
  `storage_host_from_env()` (the `OM_STORAGE` override). Held to the platform's case table
  (`packages/catalog/fixtures/storage/cases.json`) by `tests/test_storage.py`.

# om-extract 0.6.0 (2026-10-23)

- New Copernicus Marine reader `readers.copernicus.CopernicusReader(dataset_id, variable, *, info=None, subset=None,
  version=None)` and `extract_place()`: the Toolbox subset of the surface layer per window (one per side of +-180), the
  mean and sample SD of the cells whose centres fall inside the polygon (eco-indicators' method), month rows (`n = 1`)
  and year rows (complete years, `n = 12`), `build_provenance()` with the Copernicus product as `provenance.dataset` and
  the dataset id and version as the data source. Moved from oceanmetrics/indicators' `cmems_place` producer with its
  rules and test fixture. New extra `cmems` (copernicusmarine, xarray, NetCDF backends); xarray joins the dev group.
- `om-extract run --reader copernicus --dataset <id> --var <v> --place <id> [--coll] [--geometry] [--t0 --t1]
  [--max-values]` writes the values file and `provenance.json`.
- New `om_extract.stac`: `build_item()` (erddap-places' `buildItem()`: id, lobe-box geometry, bbox across +-180,
  properties, status, assets with `file:size` and multihash `file:checksum`, links), `write_stats()` (the `stats/`
  layout: parquet, provenance, `items/<id>.json`), `item_text()`, `union_bbox()`, `item_id()`, `stats_href()`. The
  published NMS:CINMS x CRW_SST Item is rebuilt byte for byte from its files, the asset hrefs aside (`../`, erddap-places'
  fix of 2026-10-22).
- `om-extract run` gains `--chunks` (the chunked engine; the window is then optional), `--stats-dir` (the `stats/`
  layout and its Item), `--base` and `--places-internal`; `--geometry` is optional (the place from the gazetteer, or
  the private copy of a reference collection, `places.place_record()`). A place with no rows writes its stats but no
  values file.
- New `places.place_record(place_id, coll, base, internal)` (geometry, name, where it was read) and
  `places.internal_dir()`.

# om-extract 0.5.0 (2026-10-23)

- New `om_extract.chunks`: erddap-places' chunk store (`<root>/<dataset>/<variable>/<place>/<mask_key>/<start>_<end>.parquet`,
  the runner's `PRECOMPUTE_CHUNKS` layout), `mask_key()` (the TS `maskKey()`, so a key names the runner's directory),
  `plan_chunks(existing, window, chunk_days)` (keep / todo / drop / supersede as `planChunks()`), `window()` (`window(ext,
  'all')`), `ChunkStore`, `write_atomic()`.
- `engine.extract()` gains `chunks=DIR` (and `stats_path=`, `existing=`, `threads=`, `should_stop=`): precompute
  `computeOne()` through the chunk store. The live extent is required (5 tries, then an error), axes come from the
  server, the largest lobe sets the chunk size for every lobe, only missing chunks are fetched, each chunk is
  aggregated by DuckDB `COPY` and written atomically, slabs are deleted, and the stats file is
  `COPY (SELECT DISTINCT * ... ORDER BY date[, class])` with ZSTD in one row group, zero rows included.
  `t0`/`t1` are optional with `chunks=` (default: the whole record). New `engine.live_extent()`, `download()`,
  `select_list()`, `ts_sql()`, `provenance_text()`, `StopRequested`.
- `engine.stats_provenance()`: the TS key order, `griddap_chunks` from the chunk instants of a chunked run, `sql`
  rendered with the TS slab placeholder, `erddap_version` left out when the collection has none.
- New `om_extract.places`: `place_geometry(place_id, coll, base)` reads one WKB row of `<base>/<coll>/places.parquet`
  (DuckDB, `place_id` pushed down, HTTP ranges), `place_ids()`, `place_collection()` from `places_index`.
- New `om_extract.parity` and CLI `om-extract parity --dataset --variable --place [--chunks] [--out] [--base] [--coll]
  [--reference-chunks] [--fetch all|none|last:N] [--window published|live] [--tries]`: the engine against
  erddap-places' published stats (rows per column exact or max abs / ulp difference, provenance keys, item properties,
  parquet bytes, fetched chunks against the runner's); several places or variables write
  `<out>/<variable>/parity_<place>.json` and `<out>/summary.md`.
- The chunked engine runs DuckDB with one thread (`threads=1`), so two runs of one slab write identical bytes (the
  runner's multi-threaded sums differ from run to run in the last bits).
- The stats file keeps a day only from the chunk whose span holds it, one row per key (`engine.assemble_sql()`): a chunk
  ending on a day missing from the ERDDAP time axis is answered up to the next day, and erddap-places' published files
  carry that day twice (six of the 36 dhw_5km files). Files without such a day are written exactly as erddap-places
  writes them (30 of 30 byte for byte under DuckDB 1.5.5).
- Tests marked `live` reach real servers and run only with `OM_LIVE=1`.
- New COG reader `readers.cog.CogReader(item, *, asset="cog", fetch=None, item_href=None)`: a STAC Item that passes the
  `cog` profile, read with rasterio (local path, or range requests over HTTP); `axes(bbox)` the native pixel centres
  over the bbox with one pixel of margin, `slab()` / `slice()` one band (name, number or `atlas:bidx`) with nodata and
  NaN as null and `raster:scale` / `raster:offset` applied, the item's one time step (none outside its span, a null
  time for a timeless item), `source_block()` the href, band, nodata and `proj:code`. EPSG:4326 only: any other CRS
  raises `UnsupportedCrs` (3857 copies are for display).
- `engine.extract()` takes a COG Item or a reader object in place of the collection and hands it to the new
  `engine_reader.extract_reader()`: the same lobes, mask, `stats_daily` SQL and `Extraction` on the raster's own grid.
  It needs `t0` and `t1`, and `chunks=` with a COG or reader raises ValueError (the chunk store is the ERDDAP precompute).
  `values_rows()` of a COG extraction raises `NotImplementedError` until the atlas indicators fix their ids.
- New H3 reader `readers.h3.H3Reader(collection, *, resolution=None, fetch=None, root=None, keys=None)`: a collection
  that passes the `h3` profile; `cells(res, h3_ids)` reads the whole file of an unsplit resolution or only the parent
  partitions of a split one (`h3_parent()`), with periods from the path or a column; `period_date()`.
- New `om_extract.membership.load_membership(slug, place_id, res, base=GAZETTEER)`: the gazetteer's place x H3
  membership (`membership.json`, then the res file or the place's parent partitions from `parents.parquet`) in DuckDB.
- New `om_extract.engine_h3.extract_h3(collection, place_id, membership, var, res)`: the layer's cells joined with the
  membership, share-weighted (`sql/stats_h3.sql`), one row per period (`H3_STATS_COLUMNS`); `values.values_rows()`
  gives `h3:<collection>:<var>:mean` rows at the periods' grain or `all`; `h3_provenance_for()`.
- `readers.for_collection()` dispatches `h3:resolutions` to H3 and a Feature with a data COG asset to COG; the profile
  errors of both are `readers.InvalidProfile` (a subclass of `InvalidCollection`).
- New dependency: `rasterio>=1.4`.

# om-extract 0.4.0 (2026-10-22)

- New `om_extract.engine`: `extract(collection, place_id, geometry_wkb, var, t0, t1, *, fetch=None, coll=None,
  categorical=None)` runs one place x variable x window end to end (erddap-places' precompute `computeOne()`): lobes,
  axes, mask (0..360 grids masked in -180..180 and joined in the dataset's frame), the chunked slab requests, the
  DISTINCT slab and `stats_daily` / `stats_categorical`. It returns an `Extraction` with the stats table in
  erddap-places' published columns (`STATS_COLUMNS`, `CATEGORICAL_COLUMNS`: `frac_area`, `pct_cells`) and its identity
  columns, the request URLs, the mask, the mask cell and lobe counts, the SQL, the source block, the dataset record and
  the window. `value_expr()` converts a Kelvin variable to deg C as erddap-places does; `stats_provenance()` gives the
  stats file's provenance with erddap-places' keys.
- New `om_extract.values`: `values_rows(extraction, *, stat="mean_wt", grain=None)` turns the stats into contract rows at
  the native grain (indicator `erddap:<dataset>:<variable>:<stat>`, categorical `...:share`; `n` the cells with data;
  `sd` the cell SD for `mean_wt` and `mean`); another grain raises "aggregation to a coarser grain is build week 1".
  `provenance_for(extraction, code_version)` states producer, dataset (from the collection's providers, licence and
  links), one `data` source per request URL plus the collection as `product`, method, code, licence and source version.
- New CLI `om-extract run --collection --place --geometry --var --t0 --t1 --out [--stat] [--coll] [--slab-dir]`
  (`om_extract.run.run()`): writes `stats.parquet`, `provenance.json` and the values file, validates it and prints the
  row count; exit 1 with the message on any contract error. `--slab-dir` serves each URL from `<sha1 of the URL>.parquet`.

# om-extract 0.3.0 (2026-10-22)

- New `om_extract.geom`: `wkb_to_geojson()` / `from_wkb()` (a port of erddap-places `wkb.ts`) and `place_lobes()` /
  `lobes()` (gazetteer.ts `placeLobes()`: one lobe per side of +-180, parts untouched).
- New `om_extract.mask`: `grid_mask(lobe, lat_axis, lon_axis)` returns a `MaskTable` (`lon`, `lat`, `weight`,
  `n_candidates`, `n_inside`, `method`; `to_arrow()` gives the SQL's `mask` table), a port of gridMask.ts: cells by
  centre with partial-area weights by turf's spherical area. Equal to the TypeScript bit for bit on 15 fixtures
  (CINMS, FKNMS, HIHWNMS, PMNM on 0.05 and 1/12 deg grids, and synthetic squares), written by the TypeScript itself.
- New `om_extract.stats`: `stats(slab, mask, template)` runs erddap-places' `stats_daily.sql`, `stats_categorical.sql`
  and `last_step.sql` (shipped byte-identical in `om_extract/sql/`) in DuckDB; `render()` / `lit()` follow `sql.ts`.
- New dependency: `shapely>=2.0`.

# om-extract 0.2.0 (2026-10-22)

- New `om_extract.contract`: the values contract 1.2.0, moved from oceanmetrics/indicators `om_indicators/contract.py`
  with every name and signature kept (`CONTRACT_VERSION`, `ARROW_SCHEMA`, `CORE`, `SD_MIN_N`, `ContractError`,
  `period_start()`, `validate_rows()`, `validate_provenance()`, `validate_table()`, `values_path()`, `validate_file()`,
  `validate_tree()`, `to_table()`, `write_values()`, `read_values()`, `utc_now()`), so callers change only the import.
  Its schemas are the platform's `values-row` and `values-provenance`, read through `om_extract.schemas.load_schema()`
  (`contract.load_schema(name)` takes those names). `validate_coverage()` stays in indicators (its coverage table).
- README: a "Contract" section (the values file, the 1.2 columns, the provenance).
- New `om_extract.readers`: the reader interface (`Reader` protocol: `extent()`, `axes(bbox, depth)`,
  `slab(bbox, t0, t1, var)`, `slice(bbox, t, var)`, `source_block()`; dataclasses `Extent` and `Axes`) and a registry,
  `readers.for_collection(collection)`, that dispatches on the profile (`erddap:protocol` present means ERDDAP).
- New ERDDAP reader `readers.erddap.ErddapGrid`, ported from erddap-places: `griddap_url`, `tabledap_url` (byte-identical
  to the TypeScript), `pick_format`, `chunk_days_for` (90 days or 100,000 values a request), the live time extent from
  `/info/<id>/index.json`, axes from `cube:dimensions` or the server, and `slab()` as chunked Parquet requests
  (injectable `fetch`, one retry, a per-attempt timeout, errors naming the host) returned as the long table
  `time, lat, lon, value`.
- New `om_extract.layers`: `load_collection(path_or_url)` and `dataset_of(collection)` (erddap-places' `toDataset()`).
- New CLI `om-extract layer info <collection.json> [--info info.json] [--json]`.
- New dependency: `httpx>=0.28`.
- `schemas.schema_dir()` also looks relative to the working directory (`node_modules/@oceanmetrics/catalog/schemas`, then `../platform/...`), so an app that installs om-extract from git finds the schemas without `OM_SCHEMAS_DIR`.

# om-extract 0.1.0 (2026-10-22)

- New `om_extract.schemas`: `schema_dir()` finds the platform schemas (`$OM_SCHEMAS_DIR`, the npm package in
  `node_modules`, or the sibling `../platform` checkout), `load_schema(name)` and `validate(name, doc)`.
- New `om_extract.notebooks`: reads the `om:` front-matter block of workflow notebooks, validates it against the
  `om-notebook` schema, checks the graph (duplicate target, unknown dependency, cycle) and generates the run order,
  the mermaid DAG and the index page.
- New CLI subcommands `om-extract notebooks check <dir>` (exit 1 on any error) and
  `om-extract notebooks index <dir> [--title ...]` (writes `index.qmd`, `_om/order.json`, `_om/dag.mmd`); new
  `--version` flag.
- New dependencies: `jsonschema>=4.23`, `pyyaml>=6`.
- CI checks out `oceanmetrics/platform` beside the repo so the schemas resolve.
