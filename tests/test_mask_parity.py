"""Parity of om_extract.mask with the platform engine's mask.ts, measured on output the TypeScript wrote itself.

tests/fixtures/mask/make_expected.mjs imports the engine's own mask.ts / wkb.ts / lobes.ts (@oceanmetrics/engine,
`packages/engine/src` of oceanmetrics/platform; erddap-places' gridMask.ts / wkb.ts / gazetteer.ts until
2026-12-20) and, per case, writes the place as WKB (`<place>.wkb.gz`) and `<case>.json.gz`: the lobes placeLobes()
made, the axes used per lobe and the gridMask() rows. Here the same WKB goes through `geom.place_lobes()` and
`mask.grid_mask()` with the same axes, and every row must be equal: same lobes, same rows in the same order,
same counts and method, and `weight` equal with `==` (bit for bit, no tolerance).

The fixtures were generated with node 24.9 on arm64 (the Mac mini runner's architecture; node 26.10 on arm64
wrote the same numbers before), where V8's Math.sin is fdlibm with fused multiply-adds; om_extract reproduces
that exactly on every platform (see _v8math.py), so these pass on x86 CI too. Regenerate with the command in
make_expected.mjs.
"""
import gzip
import hashlib
import json
import os
import time
from pathlib import Path

import pytest

from om_extract.geom import place_lobes
from om_extract.mask import grid_mask

FIX = Path(__file__).parent / "fixtures" / "mask"
CASES = sorted(p.name[:-len(".json.gz")] for p in FIX.glob("*.json.gz") if p.name != "v8_sin.json.gz")
# a checkout of oceanmetrics/platform: $OM_PLATFORM_DIR, else the sibling of this repo (as CI checks it out)
PLATFORM = Path(os.environ.get("OM_PLATFORM_DIR", Path(__file__).resolve().parents[2] / "platform"))
ENGINE_SRC = PLATFORM / "packages" / "engine" / "src"


def load(name: str) -> dict:
  return json.loads(gzip.decompress((FIX / f"{name}.json.gz").read_bytes()))


def place_wkb(exp: dict) -> bytes:
  return gzip.decompress((FIX / exp["place_wkb"]).read_bytes())


def test_the_parity_fixtures_are_all_there():
  assert CASES == sorted([
    "cinms_crw005_asc", "cinms_crw005_centres", "cinms_crw005_desc", "cinms_crw005_turf", "fknms_crw005",
    "hihwnms_cmems083", "hihwnms_crw005", "holed_deg1", "pmnm_cmems083", "pmnm_crw005", "square_am_deg1",
    "square_deg1", "subcell_q025", "subcell_q025_centres", "unit_q025"])


@pytest.mark.parametrize("name", CASES)
def test_mask_equals_the_typescript(name: str):
  exp = load(name)
  lobes = place_lobes(place_wkb(exp), f"TEST:{exp['place']}")
  assert [(lb.id, list(lb.bbox), lb.n_parts) for lb in lobes] == [(e["id"], e["bbox"], e["n_parts"]) for e in exp["lobes"]]
  for lobe, e in zip(lobes, exp["lobes"]):
    m = grid_mask(lobe, e["lat"], e["lon"], **exp["opts"])
    assert (m.method, m.n_candidates, m.n_inside) == (e["method"], e["n_candidates"], e["n_inside"])
    assert m.lat.tolist() == e["cells"]["lat"]
    assert m.lon.tolist() == e["cells"]["lon"]
    assert m.weight.tolist() == e["cells"]["weight"]  # exact float equality, row by row


def test_the_antimeridian_cases_split_into_two_lobes():
  for name in ("pmnm_crw005", "pmnm_cmems083", "square_am_deg1"):
    assert [e["id"].rsplit(":", 1)[1] for e in load(name)["lobes"]] == ["W", "E"]


def test_fknms_masks_in_under_two_seconds():
  # maskPerf.test.ts: decode -> lobes -> weighted mask, 0.24 s in node (67 s through a Svelte proxy)
  exp = load("fknms_crw005")
  wkb = place_wkb(exp)
  t0 = time.perf_counter()
  lobes = place_lobes(wkb, "NMS:FKNMS")
  m = grid_mask(lobes[0], exp["lobes"][0]["lat"], exp["lobes"][0]["lon"])
  dt = time.perf_counter() - t0
  assert (len(lobes), lobes[0].n_parts, m.n_inside, len(m)) == (1, 13, 352, 462)
  assert dt < 2.0, f"FKNMS mask took {dt:.2f} s"


def _sha(text: str) -> str:
  return hashlib.sha256(text.encode()).hexdigest()


def test_the_fixtures_name_one_engine():
  # every case was written in one run of make_expected.mjs from the engine's sources (not erddap-places')
  srcs = {json.dumps(load(name)["sources"], sort_keys=True) for name in CASES}
  assert len(srcs) == 1
  assert sorted(json.loads(srcs.pop())) == ["engine", "lobes.ts placeLobes()", "mask.ts", "turf", "wkb.ts"]


def _older(a: str | None, b: str | None) -> bool:
  """whether version `a` is older than `b` ("0.1.3" < "0.1.4"); False when either is not three numbers."""
  try:
    return tuple(int(x) for x in str(a).split(".")) < tuple(int(x) for x in str(b).split("."))
  except ValueError:
    return False


def test_an_older_checkout_is_told_from_a_newer_one():
  assert _older("0.1.3", "0.1.4") and _older("0.1.9", "0.1.10") and _older("0.1.4", "0.2.0")
  assert not _older("0.1.4", "0.1.4") and not _older("0.1.5", "0.1.4") and not _older(None, "0.1.4")


@pytest.mark.skipif(not (ENGINE_SRC / "mask.ts").is_file(), reason=f"no platform checkout at {PLATFORM}")
def test_fixtures_are_from_the_current_typescript():
  # a change to the TS rule makes the fixtures stale: regenerate them (make_expected.mjs) and port the change
  lobes = (ENGINE_SRC / "lobes.ts").read_text()
  a = lobes.index("export function placeLobes(")
  lobe_src = lobes[a:lobes.index("\n}\n", a) + 3]
  now = {"mask.ts": _sha((ENGINE_SRC / "mask.ts").read_text()), "wkb.ts": _sha((ENGINE_SRC / "wkb.ts").read_text()),
         "lobes.ts placeLobes()": _sha(lobe_src)}
  version = json.loads((ENGINE_SRC.parent / "package.json").read_text())["version"]
  # a checkout older than the engine the fixtures were written from cannot say they are stale: it is the checkout
  # that is behind (CI checks out the platform's default branch, which holds a new engine only once it is merged)
  written = {load(name)["sources"].get("engine") for name in CASES}
  if all(_older(version, w) for w in written):
    pytest.skip(f"the checkout at {PLATFORM} holds engine {version}, older than the fixtures' {sorted(written)}")
  for name in CASES:
    src = load(name)["sources"]
    assert {k: src.get(k) for k in now} == now, (
      f"{name}: written from engine {src.get('engine')}, and the mask sources of the checkout at {PLATFORM} "
      f"(engine {version}) are others: regenerate the fixtures and port the change, or update the checkout")
