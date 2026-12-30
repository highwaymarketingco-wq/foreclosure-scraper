"""Invented values only."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import fix_value_splits as F  # noqa: E402
from foreclosure_scraper import land_labels as L  # noqa: E402


def split(land, bldg, basis="assessor"):
    return {"land_value": land, "building_value": bldg, "basis": basis, "source": "x"}


def test_capped_taxable_split_below_market_is_kept():
    cache = {"market_value": 300000, "tax_value": 160000}
    s = split(80000, 80000, "taxable (capped)")
    assert L.sound_split(s, {}, cache) == s
    assert L.sound_split(split(80000, 80000), {}, cache) is None
    assert L.sound_split(split(20000, 20000, "taxable (capped)"), {}, cache) is None
    assert L.sound_split(s, {"market_value": 300000}) == s
    assert L.sound_split(split(300000, 200000, "taxable (capped)"), {"market_value": 300000}) is None


def test_cleanup_decisions():
    house = {"property_kind": "house", "market_value": 100, "raw": {"value_split": split(100, 0)}}
    house["property_kind"] = next(iter(L.HOUSE_KINDS))
    reason, new = F.decide(house, {"market_value": 100}, None)
    assert reason.startswith("building 0") and new["building_value"] is None
    row = {"market_value": 1000, "raw": {"value_split": split(100, 100)}}
    assert F.decide(row, {"market_value": 1000}, None)[1] is None
    assert F.decide(row, None, None)[0].startswith("left")
    assert F.decide(row, None, 210)[0] == ""


def test_cleanup_leaves_the_countys_own_halves_and_sc_assessed_totals():
    row = {"state": "SC", "market_value": 2000, "raw": {"value_split": split(None, 30000)}}
    assert F.decide(row, {"market_value": 2000}, None)[0].startswith("left: county total")
    assert F.decide(row, {"market_value": 2000, "improvement_value": 30000}, None)[0].startswith("left: same")
    nc = dict(row, state="NC")
    assert F.decide(nc, {"market_value": 2000}, None)[1] is None
