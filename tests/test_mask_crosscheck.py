"""om_extract.mask against exactextractr (R), an implementation none of this code shares anything with.

tests/fixtures/crosscheck/exactextract.json holds, for three NOAA sanctuary outlines on the Coral Reef Watch 5 km
grid, the fraction of every cell inside the outline as exactextractr's `coverage_fraction` says it. It is a copy of
the platform engine's fixture, built there by `packages/engine/fixtures/crosscheck/build_exactextract.R` (see the
README beside it); this is the engine's `test/crosscheck.test.ts` for the mask, with the same bounds.

The outlines here are tests/fixtures/mask/<place>.wkb.gz. They are the outlines the R script read: make_expected.mjs
writes each from the engine's `fixtures/<PLACE>.geojson`, and on 2026-12-20 the two were compared directly, the
same parts and rings in the same order and every coordinate equal (FKNMS 39,645 vertices, CINMS 7,883, HIHWNMS
18,278). `OUTLINES` holds each to its vertex count and bounding box, so another outline under the same name fails
here before a weight is compared.
"""
import gzip
import json
from pathlib import Path

import pytest

from om_extract.geom import parts_of, place_lobes
from om_extract.mask import count_vertices, grid_mask

FIX = Path(__file__).parent / "fixtures"
R = json.loads((FIX / "crosscheck" / "exactextract.json").read_text())

# the two measure a cell's share a little differently: exactextractr in the plane of longitude and latitude, the
# mask by area on the sphere, where the north of a cell is narrower than its south. measured on these outlines: at
# most 8e-5 on one cell and 1.4e-6 on the sum. the bounds are about ten times that, far under the 0.12 to 0.15 of
# the cells the mask left out until 0.6.8
CELL = 1e-3  # one cell's fraction
SUM = 2e-5   # the sum of the fractions, relative

# vertices (every ring position) and bbox of the engine's GeoJSON outline the R fixture was built on
OUTLINES = {
  "FKNMS": (39_645, (-83.14988520535039, 24.300408048820362, -80.0664706789072, 25.65045758027118)),
  "CINMS": (7_883, (-120.64208, 33.36241000000013, -118.90712, 34.20707)),
  "HIHWNMS": (18_278, (-159.59984770627045, 19.72766050912058, -155.8223412638846, 22.284810257638238)),
}


def key(lon: float, lat: float) -> str:
  return f"{lon:.3f},{lat:.3f}"


def test_the_fixture_has_the_three_outlines():
  assert sorted(R["cases"]) == sorted(OUTLINES)


@pytest.mark.parametrize("name", sorted(OUTLINES))
def test_mask_equals_exactextractr(name: str):
  case = R["cases"][name]
  wkb = gzip.decompress((FIX / "mask" / f"{name.lower()}.wkb.gz").read_bytes())
  lobes = place_lobes(wkb, f"TEST:{name}")
  assert len(lobes) == 1  # none of the three spans +-180
  n_vertices, bbox = OUTLINES[name]
  assert (count_vertices(parts_of(lobes[0])), tuple(lobes[0].bbox)) == (n_vertices, bbox), "not the outline R read"

  m = grid_mask(lobes[0], case["axes"]["lat"], case["axes"]["lon"])
  theirs = {key(lon, lat): f for lon, lat, f in case["cells"]}
  ours = {key(lon, lat): w for lon, lat, w in zip(m.lon.tolist(), m.lat.tolist(), m.weight.tolist())}
  assert len(theirs) == len(case["cells"]) and len(ours) == len(m)

  # each cell's weight, a cell one of the two leaves out counting as 0
  worst, at = max((abs(ours.get(k, 0.0) - theirs.get(k, 0.0)), k) for k in set(ours) | set(theirs))
  assert worst < CELL, f"largest difference {worst:.6f}, at cell {at}"
  # the sum of the weights
  assert abs(sum(ours.values()) - sum(theirs.values())) / sum(theirs.values()) < SUM
  # a cell either implementation leaves out is one the other gives next to nothing
  for k in set(ours) ^ set(theirs):
    assert max(ours.get(k, 0.0), theirs.get(k, 0.0)) < CELL, f"cell {k} in one mask only"
