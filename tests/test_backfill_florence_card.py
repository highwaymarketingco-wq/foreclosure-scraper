import importlib.util
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_board_db import _id_of, _lead, boards  # noqa: F401  (fixture)

from foreclosure_scraper import board_db
from foreclosure_scraper import web_artifact as wa

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"


def _mod():
    sys.path.insert(0, str(SCRIPTS))
    spec = importlib.util.spec_from_file_location("bfc", SCRIPTS / "backfill_florence_assessor_card.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def _card(**over):
    e = {"mbp": "00001-01-001", "status": "card", "owner": None, "residential": True, "sales": [],
         "sale_price": None, "living_sqft": 1000.0, "year_built": 1990, "bedrooms": 3.0,
         "bathrooms": 1.0, "market_value": 50000.0, "fetched": "2026-01-01"}
    e.update(over)
    return e


def _build(m, monkeypatch, doc, entry):
    monkeypatch.setattr(m, "rows", lambda: [(7, "k", "00001-01-001", doc)])
    monkeypatch.setattr(m, "load_cache", lambda: {entry["mbp"]: entry})
    return m.build()[0]


def test_fills_only_empty_fields_and_undo_restores(monkeypatch):
    m = _mod()
    plan = _build(m, monkeypatch, {"market_value": 9.0}, _card())
    p = plan[7]
    assert "market_value" not in p["set"] and p["set"]["living_sqft"] == 1000.0
    after = {"market_value": 9.0, "raw": dict(p["raw"]), **p["set"]}
    after["year_built"] = 2001                      # changed by someone else since
    entry = {"id": 7, "key": "k", "set": p["set"], "old": p["old"], "raw_added": sorted(p["raw"])}
    back = m.undo_patches([entry], {7: ("k", after)})[7]
    assert back["living_sqft"] is None and "year_built" not in back and "market_value" not in back
    assert "assessor_card" in back["raw"]


def test_land_and_commercial_rows_get_no_living_area(monkeypatch):
    m = _mod()
    land = _build(m, monkeypatch, {"property_kind": "land"}, _card())[7]["set"]
    assert set(land) == {"market_value"}
    shop = _build(m, monkeypatch, {}, _card(residential=False))[7]["set"]
    assert "living_sqft" not in shop


def test_card_must_name_the_requested_parcel():
    m = _mod()
    assert m.parse("No Property Info Found", "00001-01-001")["status"] == "no_card"


def test_apply_and_undo_round_trip_on_a_temp_database(boards, monkeypatch):
    """The plan's shape goes through the real by-id writer and comes back off again."""
    m = _mod()
    _, docs = boards
    lead = _lead(1)
    key = lead.dedupe_key()
    lid = _id_of(docs, key)

    def row():
        return next(r for r in board_db.iter_records() if r["source_url"] == lead.source_url)

    before = row()
    monkeypatch.setattr(m, "rows", lambda: [(lid, key, "00001-01-001", row())])
    monkeypatch.setattr(m, "load_cache", lambda: {"00001-01-001": _card()})
    p = m.build()[0][lid]
    wa.patch_rows_by_id({lid: {"_expect_key": key, **p["set"], "raw": p["raw"]}}, {}, docs_dir=docs)
    assert row()["market_value"] == 50000.0 and row()["raw"]["assessor_card"]
    entry = {"id": lid, "key": key, "set": p["set"], "old": p["old"], "raw_added": sorted(p["raw"])}
    wa.patch_rows_by_id(m.undo_patches([entry], {lid: (key, row())}), {}, docs_dir=docs)
    after = row()
    assert "assessor_card" not in after["raw"]
    assert after.get("market_value") == before.get("market_value")
    assert after.get("year_built") == before.get("year_built")
