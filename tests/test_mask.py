"""om_extract.mask: the rules of gridMask.ts one at a time, on small synthetic fixtures.

The full parity (every row and weight of the TypeScript's own output on the sanctuary polygons) is in
test_mask_parity.py; these pin the individual rules so a break says which one."""
import gzip
import json
import math
import random
from pathlib import Path

import numpy as np
import pyarrow as pa
import pytest

from om_extract import mask as mask_module
from om_extract._v8math import fma_exact, v8_sin
from om_extract.geom import parts_of, place_lobes
from om_extract.mask import (MaskTable, _Axis, _batches, _crossed, _Part, axis_edges, clip_polygon, grid_mask,
                             polygon_area, reduce_ring, reduce_rings, ring_area)

FIX = Path(__file__).parent / "fixtures" / "mask"


def sq(x0, y0, x1, y1):
  return [(x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0)]


def poly(*rings):
  return {"type": "Polygon", "coordinates": [list(r) for r in rings]}


def wavy_ring(n, cx=0.013, cy=0.007, r=1.5):
  """gridMask.test.ts ring(): a circle with a 0.01 degree ripple, closed."""
  pts = []
  for i in range(n):
    a = (2 * math.pi * i) / n
    rr = r + 0.01 * math.sin(a * 997)
    pts.append((cx + rr * math.cos(a), cy + rr * math.sin(a)))
  pts.append(pts[0])
  return pts


# ── axes ──────────────────────────────────────────────────────────────────────
def test_axis_edges_midpoints_and_extrapolated_ends():
  assert axis_edges([0, 1, 2]) == [-0.5, 0.5, 1.5, 2.5]


def test_axis_edges_descending_and_irregular():
  assert axis_edges([10, 6, 4]) == [12, 8, 5, 3]
  assert axis_edges([0, 1, 3, 7]) == [-0.5, 0.5, 2, 5, 9]


def test_axis_edges_single_value_assumes_unit_spacing():
  assert axis_edges([5]) == [4.5, 5.5]
  assert axis_edges([]) == []


def test_latitude_order_does_not_change_the_rows():
  g = poly(sq(0.1, 0.1, 2.7, 1.6))
  lon, lat = [0.5, 1.5, 2.5], [0.25, 0.75, 1.25, 1.75]
  a, b = grid_mask(g, lat, lon), grid_mask(g, lat[::-1], lon)
  assert a == b and len(a) == 12


def test_lat_descending_is_checked_not_applied():
  g = poly(sq(0, 0, 1, 1))
  assert len(grid_mask(g, [0.75, 0.25], [0.25, 0.75], lat_descending=True)) == 4
  with pytest.raises(ValueError, match="lat_descending=False"):
    grid_mask(g, [0.75, 0.25], [0.25, 0.75], lat_descending=False)


# ── candidates, method, centres ───────────────────────────────────────────────
def test_auto_picks_turf_for_a_small_place():
  # gridMask.test.ts: the unit square on a 3 x 3 lattice, 9 centres inside
  m = grid_mask(poly(sq(0, 0, 1, 1)), [0.75, 0.5, 0.25], [0.25, 0.5, 0.75], weights=False)
  assert (m.method, m.n_inside, m.n_candidates) == ("turf", 9, 9)


def test_auto_picks_scan_at_5000_vertices():
  ring = wavy_ring(5_000, r=0.3)  # 5,001 positions
  m = grid_mask(poly(ring), [0.0], [0.0], weights=False)
  assert m.method == "scan"
  assert grid_mask(poly(wavy_ring(4_000, r=0.3)), [0.0], [0.0], weights=False).method == "turf"


def test_scan_and_turf_agree_on_centres():
  g = poly(wavy_ring(600, r=1.2), [(p[0] * 0.3, p[1] * 0.3) for p in wavy_ring(80, r=1.0)][::-1])
  ax = [round(-1.6 + 0.1 * k, 3) for k in range(33)]
  s, t = grid_mask(g, ax, ax, method="scan", weights=False), grid_mask(g, ax, ax, method="turf", weights=False)
  assert s.n_inside == t.n_inside > 0
  assert s.lon.tolist() == t.lon.tolist() and s.lat.tolist() == t.lat.tolist()


def test_centre_on_the_boundary_is_inside():
  # turf booleanPointInPolygon counts the boundary as inside (point-in-polygon-hao returns 0 there)
  m = grid_mask(poly(sq(0, 0, 1, 1)), [0.5], [1.0], method="turf", weights=False)
  assert m.n_inside == 1


def test_unweighted_rows_are_the_inside_centres_with_weight_1():
  m = grid_mask(poly(sq(0.3, 0.3, 1.7, 0.7)), [0.5], [0.5, 1.5, 2.5], weights=False)
  assert m.lon.tolist() == [0.5, 1.5] and m.weight.tolist() == [1.0, 1.0]


def test_empty_inputs_give_an_empty_mask():
  assert len(grid_mask({"type": "Point", "coordinates": (0, 0)}, [0.5], [0.5])) == 0
  assert len(grid_mask(poly(sq(0, 0, 1, 1)), [], [0.5])) == 0


def test_bad_method_raises():
  with pytest.raises(ValueError, match="method"):
    grid_mask(poly(sq(0, 0, 1, 1)), [0.5], [0.5], method="raster")


# ── weights ───────────────────────────────────────────────────────────────────
def test_weight_is_geodesic_overlap_over_cell_area():
  # a square covering the left half of one 1 x 1 cell: the weight is the ratio of turf's spherical areas,
  # 0.5 on the plane; on the sphere the halves are equal too (same latitudes)
  m = grid_mask(poly(sq(0, 10, 0.5, 11)), [10.5], [0.5])
  assert len(m) == 1 and m.weight[0] == pytest.approx(0.5, abs=1e-12)
  # a cell of the same size nearer the pole has the same weight; the areas themselves shrink with cos(lat)
  assert abs(ring_area(sq(0, 60, 1, 61))) < 0.6 * abs(ring_area(sq(0, 10, 1, 11)))


def test_weights_include_outside_centre_neighbours():
  # the square reaches 0.3 into the cell east of the one holding its centre: that cell's centre is outside
  m = grid_mask(poly(sq(0.2, 0.2, 1.3, 0.8)), [0.5], [0.5, 1.5, 2.5])
  assert m.n_inside == 1 and m.lon.tolist() == [0.5, 1.5]
  assert 0 < m.weight[1] < m.weight[0] < 1


def test_polygon_smaller_than_a_cell_keeps_its_partial_cells():
  # mask.test.ts Gray's Reef: no centre inside, the cells its outline passes through get their fraction
  g = poly(sq(-80.95, 31.3, -80.85, 31.4))
  m = grid_mask(g, [31.25, 31.5], [-81, -80.75])
  assert m.n_inside == 0 and len(m) == 4
  assert float(m.weight.sum()) == pytest.approx(0.16, abs=5e-3)
  assert len(grid_mask(g, [31.25, 31.5], [-81, -80.75], weights=False)) == 0


@pytest.mark.parametrize("method", ["scan", "turf"])
def test_an_outline_narrower_than_a_cell_keeps_every_cell_it_passes_through(method):
  # regression (0.6.8; the engine's mask.test.ts 'an outline narrower than a cell', found against exactextractr): a
  # block one cell wide with an arm a fifth of a cell high running east through four more cells, between their
  # centres. only the first of the four touches the cell whose centre is inside, and the other three were left out
  # of the mask with a fifth of a cell each, when partial cells were the 8 neighbours of the inside cells
  arm = [(-0.5, -0.5), (0.5, -0.5), (0.5, 0.1), (4.5, 0.1), (4.5, 0.3), (0.5, 0.3), (0.5, 0.5), (-0.5, 0.5), (-0.5, -0.5)]
  m = grid_mask(poly(arm), [2, 1, 0, -1], [0, 1, 2, 3, 4, 5], method=method)
  assert (m.method, m.n_inside) == (method, 1)
  got = {(lon, lat): round(w, 3) for lon, lat, w in zip(m.lon.tolist(), m.lat.tolist(), m.weight.tolist())}
  assert got == {(0, 0): 1, (1, 0): 0.2, (2, 0): 0.2, (3, 0): 0.2, (4, 0): 0.2}


# ── the cells a ring passes through (mask.ts crossed) ─────────────────────────
def crossed_ts(ax, ay, a, b, into: set) -> None:
  """mask.ts `crossed()` line for line, on the scalar lookups: what `_crossed()` computes with arrays."""
  xa, ya = a
  xb, yb = b
  i0, i1 = max(0, ax.lower_index(min(xa, xb))), min(ax.n - 1, ax.upper_index(max(xa, xb)))
  unit = lambda t: 0 if t < 0 else 1 if t > 1 else t
  for i in range(i0, i1 + 1):
    y0, y1 = ya, yb
    if xa != xb:
      y0 = ya + unit((ax.lo[i] - xa) / (xb - xa)) * (yb - ya)
      y1 = ya + unit((ax.hi[i] - xa) / (xb - xa)) * (yb - ya)
    j0, j1 = max(0, ay.lower_index(min(y0, y1))), min(ay.n - 1, ay.upper_index(max(y0, y1)))
    for j in range(j0, j1 + 1):
      into.add((i, j))


def crossed_cells(rings_of_parts, ax, ay) -> set:
  """the cells `_crossed()` sets, as (i, j)."""
  into = np.zeros((ax.n, ay.n), dtype=bool)
  _crossed([_Part(r) for r in rings_of_parts], ax, ay, into)
  return set(zip(*(v.tolist() for v in np.nonzero(into))))


def test_a_diagonal_segment_crosses_the_cells_along_it_not_its_box():
  # unit cells 0..4 by 0..3; from (0.2, 0.2) to (3.7, 2.9) the segment is at y 0.82, 1.59 and 2.36 on the column
  # edges x 1, 2 and 3: column by column the rows it spans, 6 cells of the 12 its box covers
  ax, ay = _Axis([0.5, 1.5, 2.5, 3.5]), _Axis([0.5, 1.5, 2.5])
  along = {(0, 0), (1, 0), (1, 1), (2, 1), (2, 2), (3, 2)}
  assert crossed_cells([[[(0.2, 0.2), (3.7, 2.9)]]], ax, ay) == along
  assert crossed_cells([[[(3.7, 2.9), (0.2, 0.2)]]], ax, ay) == along  # either direction


def test_vertical_horizontal_and_outside_segments():
  ax, ay = _Axis([0.5, 1.5, 2.5, 3.5]), _Axis([0.5, 1.5, 2.5])
  assert crossed_cells([[[(1.5, 0.2), (1.5, 2.9)]]], ax, ay) == {(1, 0), (1, 1), (1, 2)}  # vertical: xa == xb
  assert crossed_cells([[[(0.2, 1.5), (3.9, 1.5)]]], ax, ay) == {(0, 1), (1, 1), (2, 1), (3, 1)}
  assert crossed_cells([[[(1.2, 1.4), (1.3, 1.6)]]], ax, ay) == {(1, 1)}  # inside one cell
  # beyond the lattice on either axis: no cell; one that enters it: the cells from where it enters
  assert crossed_cells([[[(-3.0, 1.5), (-1.0, 1.5)]]], ax, ay) == set()
  assert crossed_cells([[[(5.0, 0.5), (6.0, 2.5)]]], ax, ay) == set()
  assert crossed_cells([[[(1.5, 4.0), (2.5, 5.0)]]], ax, ay) == set()
  assert crossed_cells([[[(-2.0, 0.5), (1.5, 0.5)]]], ax, ay) == {(0, 0), (1, 0)}


def test_the_array_lookups_are_the_scalar_lookups():
  # uniform (by division) and not (by binary search on the upper edges, as the 5-decimal CMEMS axis)
  rnd = random.Random(11)
  for vals in ([round(-179.975 + 0.05 * k, 3) for k in range(40)], [round(-180 + k / 12, 5) for k in range(40)],
               [0.0, 1.0, 3.0, 7.0, 7.5], [4.0]):
    a = _Axis(vals)
    xs = a.lo + a.hi + a.val + [a.min - 1, a.max + 1] + [rnd.uniform(a.min - 0.2, a.max + 0.2) for _ in range(2_000)]
    x = np.array(xs)
    assert a.lower_indices(x).tolist() == [a.lower_index(v) for v in xs]
    assert a.upper_indices(x).tolist() == [a.upper_index(v) for v in xs]


@pytest.mark.parametrize("case", ["fknms_crw005", "cinms_crw005_desc", "hihwnms_crw005", "hihwnms_cmems083",
                                  "pmnm_crw005", "pmnm_cmems083"])
def test_crossed_with_arrays_is_crossed_segment_by_segment(case):
  # every segment of every ring of the sanctuary outlines, on the axes of the parity fixtures: the cells the
  # arrays give are the cells of the TS loop written out (crossed_ts), the long straight edges of PMNM included
  exp = json.loads(gzip.decompress((FIX / f"{case}.json.gz").read_bytes()))
  wkb = gzip.decompress((FIX / exp["place_wkb"]).read_bytes())
  for lobe, e in zip(place_lobes(wkb, "TEST"), exp["lobes"]):
    ax, ay = _Axis(e["lon"]), _Axis(e["lat"])
    parts = parts_of(lobe)
    want: set = set()
    for rings in parts:
      for ring in rings:
        for a, b in zip(ring[:-1], ring[1:]):
          crossed_ts(ax, ay, a, b, want)
    assert crossed_cells(parts, ax, ay) == want and len(want) > 0


def test_crossed_with_arrays_on_random_segments():
  # segments of every kind, many on the cell edges and the centres, some outside, on a uniform and an uneven axis
  rnd = random.Random(20261220)
  for vx, vy in (([round(0.5 + k, 1) for k in range(12)], [round(9.5 - k, 1) for k in range(10)]),
                 ([0.0, 0.4, 1.1, 2.0, 3.5, 3.6, 5.0, 8.0], [-2.0, -1.0, 0.5, 0.75, 4.0])):
    ax, ay = _Axis(vx), _Axis(vy)
    px = ax.lo + ax.hi + ax.val + [ax.min - 2, ax.max + 2]
    py = ay.lo + ay.hi + ay.val + [ay.min - 2, ay.max + 2]
    pick = lambda vals, lo, hi: rnd.choice(vals) if rnd.random() < 0.4 else rnd.uniform(lo - 1, hi + 1)
    for _ in range(3_000):
      a = (pick(px, ax.min, ax.max), pick(py, ay.min, ay.max))
      b = (a[0] if rnd.random() < 0.1 else pick(px, ax.min, ax.max), a[1] if rnd.random() < 0.1 else pick(py, ay.min, ay.max))
      want: set = set()
      crossed_ts(ax, ay, a, b, want)
      assert crossed_cells([[[a, b]]], ax, ay) == want, (a, b)


def test_batches_are_slices_within_the_budget_in_order_without_a_gap():
  count = np.array([3, 0, 4, 9, 1, 1, 0, 2])
  assert list(_batches(count, 100)) == [(0, 8)]  # the whole fits: one slice
  # 3 + 0 + 4 = 7 > 5, so [3, 0]; 4; 9 is above the budget, a slice of its own; 1 + 1 + 0 + 2 = 4
  assert list(_batches(count, 5)) == [(0, 2), (2, 3), (3, 4), (4, 8)]
  assert list(_batches(np.array([], dtype=np.int64), 5)) == []


def test_crossed_in_slices_is_crossed_at_once(monkeypatch):
  # the segments of an outline are taken in slices of _CROSSED_BATCH entries: the cells are the same at any size
  exp = json.loads(gzip.decompress((FIX / "pmnm_cmems083.json.gz").read_bytes()))
  lobe, e = place_lobes(gzip.decompress((FIX / exp["place_wkb"]).read_bytes()), "TEST")[0], exp["lobes"][0]
  ax, ay, parts = _Axis(e["lon"]), _Axis(e["lat"]), parts_of(lobe)
  at_once = crossed_cells(parts, ax, ay)
  for budget in (1, 7, 100):
    monkeypatch.setattr(mask_module, "_CROSSED_BATCH", budget)
    assert crossed_cells(parts, ax, ay) == at_once and len(at_once) > 0


def test_weight_is_capped_at_1():
  m = grid_mask(poly(sq(-5, -5, 5, 5)), [0.0], [0.0])
  assert m.weight.tolist() == [1.0]


def test_hole_is_subtracted():
  hole = sq(0.25, 0.25, 0.75, 0.75)[::-1]
  m = grid_mask(poly(sq(-1, -1, 2, 2), hole), [0.5], [0.5])
  assert m.n_inside == 0  # the centre sits in the hole: the cell is weighed because the hole's ring passes through it
  assert m.weight[0] == pytest.approx(0.75, abs=1e-4)


def test_rows_sorted_by_lat_then_lon():
  m = grid_mask(poly(sq(0, 0, 3, 2)), [1.5, 0.5], [2.5, 1.5, 0.5])
  assert list(zip(m.lat.tolist(), m.lon.tolist())) == [(0.5, 0.5), (0.5, 1.5), (0.5, 2.5), (1.5, 0.5), (1.5, 1.5),
                                                       (1.5, 2.5)]


def test_to_arrow_is_the_sql_mask_table():
  m = grid_mask(poly(sq(0, 0, 1, 1)), [0.5], [0.5])
  t = m.to_arrow()
  assert t.column_names == ["latitude", "longitude", "weight"]
  assert t.schema.field("weight").type == pa.float64()
  assert isinstance(m, MaskTable) and len(m) == 1


# ── reduceRing (the TS cases) ─────────────────────────────────────────────────
def test_reduce_ring_keeps_short_ring_drops_far_ring_keeps_surrounding_ring():
  square = np.array(sq(0, 0, 1, 1), dtype=float)
  assert reduce_ring(square, (0.2, 0.2, 0.3, 0.3)) is square  # under 8 vertices: untouched
  assert reduce_ring(np.array(wavy_ring(100, 10, 10, 1)), (0, 0, 0.1, 0.1)) is None
  around = reduce_ring(np.array(wavy_ring(100, 0, 0, 1)), (-0.1, -0.1, 0.1, 0.1))
  assert around is not None and len(around) < 100
  r = (-0.1, -0.1, 0.1, 0.1)
  clipped = polygon_area(clip_polygon([around.tolist()], r))
  assert clipped / abs(ring_area(sq(-0.1, -0.1, 0.1, 0.1))) == pytest.approx(1, abs=1e-9)


def test_reduce_ring_never_changes_the_clipped_area():
  # gridMask.test.ts: an outer ring and a hole, 40 rectangles; the TS asserts 3 decimals, the port is exact
  rings = [np.array(wavy_ring(5_000)), np.array(wavy_ring(400, 0.2, 0.1, 0.4)[::-1])]
  for k in range(40):
    x0, y0 = -1.8 + (k % 8) * 0.45, -1.8 + (k // 8) * 0.7
    r = (x0, y0, x0 + 0.05, y0 + 0.05)
    red = reduce_rings(rings, r)
    a0 = polygon_area(clip_polygon([x.tolist() for x in rings], r))
    a1 = polygon_area(clip_polygon([x.tolist() for x in red], r)) if red else 0.0
    assert a1 == a0
    if red:
      assert len(red[0]) < len(rings[0])


# ── V8 Math.sin ───────────────────────────────────────────────────────────────
def test_v8_sin_matches_node_bit_for_bit():
  d = json.loads(gzip.decompress((FIX / "v8_sin.json.gz").read_bytes()))
  assert [v8_sin(x) for x in d["x"]] == d["sin"]
  # and the platform libm does not, which is why the port exists
  assert sum(math.sin(x) != s for x, s in zip(d["x"], d["sin"])) > 0 or d["generator"]["arch"] != "arm64"


def test_v8_sin_refuses_outside_its_range():
  with pytest.raises(ValueError):
    v8_sin(3.0)


def test_fma_exact_is_a_single_rounding():
  rnd = random.Random(7)
  for _ in range(2_000):
    a, b, c = rnd.uniform(-2, 2), rnd.uniform(-2, 2), rnd.uniform(-1, 1)
    want = math.fma(a, b, c) if hasattr(math, "fma") else None
    got = fma_exact(a, b, c)
    if want is not None:
      assert got == want
  # 0.1 * 10 - 1 is 5.55e-17 exactly once rounded, 0 when the product is rounded first
  assert fma_exact(0.1, 10.0, -1.0) == 5.551115123125783e-17
