"""Invented values only."""
import json
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import fix_value_splits as F  # noqa: E402
from foreclosure_scraper import board_db  # noqa: E402
from foreclosure_scraper import land_labels as L  # noqa: E402
from test_board_db import boards  # noqa: E402,F401  (fixture)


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


def test_zero_is_kept_when_land_is_the_whole_total():
    row = {"property_kind": "land", "year_built": 1990, "market_value": 100}
    assert L.sound_split(split(100, 0), row)["building_value"] == 0
    assert L.sound_split(split(60, 0), row)["building_value"] is None
    house = dict(row, property_kind="single_family")
    assert L.sound_split(split(100, 0), house)["building_value"] is None


def test_cleanup_keeps_splits_their_own_record_agrees_with():
    s = dict(split(60000, 40000), source="land_ratio")
    row = {"state": "NC", "market_value": 5, "raw": {"value_split": s, "land_ratio": {"total_value": 101000}}}
    assert F.decide(row, {"market_value": 300000}, None)[0].startswith("left: agrees")
    assert F.decide(dict(row, county="Buncombe"), {"market_value": 300000}, None)[0].startswith("left: Buncombe")


def test_apply_and_undo_round_trip(boards, tmp_path, monkeypatch):
    _, docs = boards
    root = docs.parent
    monkeypatch.setattr(F, "ROOT", root)
    with board_db.closing(board_db.connect()) as c:
        lid, key = c.execute("select id,dedupe_key from listings order by id limit 1").fetchone()
    old = split(100, 0)

    def stored():
        return next(iter(board_db.iter_records()))["raw"].get("value_split")

    def plan_file(o, n):
        p = tmp_path / "plan.jsonl"
        p.write_text(json.dumps({"id": lid, "key": key, "why": "x", "old": o, "new": n}) + "\n")
        return str(p)

    board_db.transform_rows(lambda conn, shared: _set(conn, shared, lid, old))
    F.write(SimpleNamespace(apply=True, undo=None, plan=plan_file(old, None)))
    assert stored() is None
    log = next((root / "data" / "undo").iterdir())
    F.write(SimpleNamespace(apply=False, undo=str(log), plan=None))
    assert stored() == old
    F.write(SimpleNamespace(apply=True, undo=None, plan=plan_file(split(1, 1), None)))
    assert stored() == old          # the value was not what the plan saw


def _set(conn, shared, lid, value):
    doc, refs = conn.execute("select doc,shared_refs from listings where id=?", (lid,)).fetchone()
    rec = shared.inflate(json.loads(doc), refs)
    rec.setdefault("raw", {})["value_split"] = value
    return {lid: rec}
