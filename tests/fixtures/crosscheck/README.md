# Cross-check of the mask against R (`exactextractr`)

`exactextract.json` is a copy of `packages/engine/fixtures/crosscheck/exactextract.json` of
[oceanmetrics/platform](https://github.com/oceanmetrics/platform) (engine 0.1.4, sha256 `458c0da9…84af9f6`). It
records what an implementation that shares no code with this package computes: for three NOAA sanctuary outlines
(Florida Keys, Channel Islands, Hawaiian Islands Humpback Whale) on the Coral Reef Watch 5 km grid,
`exactextractr::exact_extract()`'s `coverage_fraction` of every cell, as `[lon, lat, fraction]`, with the axes used.
(Its `stats` of one day for the Florida Keys are the engine's own cross-check of `stats_daily`; no test here reads
them.)

It is built there, by `packages/engine/fixtures/crosscheck/build_exactextract.R` (R 4.6.1, exactextractr 0.10.1,
terra 1.9.50, sf 1.1.3). Never edit the JSON by hand and never rebuild it here: a change is made in the platform
repository and copied.

`tests/test_mask_crosscheck.py` asserts that `grid_mask()` gives the same cells with the same weights on the same
outlines and axes: each weight within 1e-3, the sum of the weights within 2e-5 (relative). The two measure a cell's
share a little differently (exactextractr in the plane of longitude and latitude, the mask by area on the sphere), at
most 8e-5 on one cell and 1.4e-6 on the sum here.

The outlines are `tests/fixtures/mask/{fknms,cinms,hihwnms}.wkb.gz`, which `tests/fixtures/mask/make_expected.mjs`
writes from the engine's `fixtures/{FKNMS,CINMS,HIHWNMS}.geojson`, the files the R script reads. Checked on
2026-12-20, the same parts and rings in the same order and every coordinate equal:

| Outline | Parts | Rings | Vertices | Bounding box (west, south, east, north) |
|---|--:|--:|--:|---|
| FKNMS | 13 | 1,399 | 39,645 | -83.14988520535039, 24.300408048820362, -80.0664706789072, 25.65045758027118 |
| CINMS | 2 | 13 | 7,883 | -120.64208, 33.36241000000013, -118.90712, 34.20707 |
| HIHWNMS | 5 | 7 | 18,278 | -159.59984770627045, 19.72766050912058, -155.8223412638846, 22.284810257638238 |

The test holds each outline to its row of this table before it compares a weight. The outlines are NOAA Office of
National Marine Sanctuaries boundaries (public domain).

What it found: written for the engine on 2026-12-20, the check failed on its first run. The mask left out three
boundary cells of the Humpback Whale sanctuary (15, 14 and 12 % inside the outline), because partial cells were looked
for among the neighbours of the cells whose centre is inside, and a coastal strip narrower than a cell has none.
Fixed in om-extract 0.6.8 (`CHANGELOG.md`), as in the engine's 0.1.4.
