"""scripts/enrich_landed.py: fill-only enrichment of pull-landed rows, dry run, apply, undo. All data made up."""
from __future__ import annotations

import json
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import enrich_landed as el  # noqa: E402
from foreclosure_scraper import board_db, parcel_cache as pc  # noqa: E402
from foreclosure_scraper import web_artifact as wa  # noqa: E402
from foreclosure_scraper.models import Listing  # noqa: E402

LANDED = {"landed_by": "scripts/run_scoped_scrapers.py"}


def _row(i, landed=True, **kw):
    kw.setdefault("county", "Wake")
    return Listing(source="counties_nc.example", source_url=f"https://example.invalid/{i}", state="NC",
                   first_seen=datetime(2026, 12, 30), raw=dict(LANDED) if landed else {}, **kw)


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.delenv(board_db.ENV, raising=False)
    board_db._BOUND_CACHE.clear()
    cache = tmp_path / "cache"
    cache.mkdir()
    monkeypatch.setattr(pc, "CACHE_DIR", cache)
    pc._CONN.clear()
    pc._CONN_COLS.clear()
    con = sqlite3.connect(pc._db_path("Wake", "NC"))
    con.execute(f"CREATE TABLE parcels (id TEXT, {','.join(pc._COLS)})")
    for pid, street in (("0123456789", "12 EXAMPLE ST"), ("9999999999", "40 TAKEN RD")):
        con.execute("INSERT INTO parcels (id, owner, address, owner_mailing, market_value, land_use) "
                    "VALUES (?,?,?,?,?,?)",
                    (pid, "DOE PAT", street, "PO BOX 1 ELSEWHERE VA 20000", 150000, "Vacant Land"))
    con.commit()
    con.close()
    docs = tmp_path / "docs"
    docs.mkdir()
    wa.write_artifact([
        _row(1, street_address="12 Example St", city="Raleigh", county="Wake County"),
        _row(2, street_address="40 Taken Rd", city="Raleigh"),
        _row(3, landed=False, parcel_id="9999999999"),       # already holds that parcel
        _row(4),                                             # nothing to work from
    ], {"notes": "seed"}, docs_dir=docs)
    monkeypatch.setenv(board_db.ENV, str(tmp_path / "board.db"))
    board_db.import_from_docs(docs)
    import fetch_parcel_points
    monkeypatch.setattr(fetch_parcel_points, "fetch_missing", lambda *a, **k: 0)
    monkeypatch.setattr(el, "census_batch", _geo)
    monkeypatch.setattr(el, "fema_query", _fema)
    yield tmp_path
    board_db._BOUND_CACHE.clear()
    pc._CONN.clear()
    pc._CONN_COLS.clear()


def _geo(rows):
    return {r[0]: (f"{r[1].upper()}, RALEIGH, NC, 27601", True, 35.77, -78.64) for r in rows}


async def _fema(client, lat, lon):
    return "ok", {"FLD_ZONE": "AE", "SFHA_TF": "T"}


def _rows(tmp):
    con = sqlite3.connect(tmp / "board.db")
    out = {json.loads(d)["source_url"][-1]: json.loads(d) for (d,) in con.execute("SELECT doc FROM listings")}
    con.close()
    return out


def _run(tmp, *a, monkeypatch=None):
    # the federal calls are bound as default arguments, so hand the fakes in explicitly
    orig = el.plan_chunk
    el.plan_chunk = lambda *x, **k: orig(*x, **{**k, "geocode": _geo, "query": _fema})
    try:
        assert el.main(list(a)) == 0
    finally:
        el.plan_chunk = orig


def test_dry_run_writes_nothing(db):
    before = _rows(db)
    _run(db)
    assert _rows(db) == before
    assert not (db / "data" / "undo").exists()


def test_apply_fills_only_and_undo_restores(db):
    before = _rows(db)
    _run(db, "--apply")
    r = _rows(db)
    one = r["1"]
    assert one["county"] == "Wake" and one["parcel_id"] == "0123456789"
    assert one["market_value"] == 150000 and one["owner_name"] == "DOE PAT"
    assert one["latitude"] == 35.77 and one["zip_code"] == "27601"
    assert one["property_kind"] == "land"
    assert one["raw"]["flood_zone"]["zone"] == "AE"
    assert one["raw"]["landed_enrich"]["retry"] is False
    # a parcel another row already has is reported, never written twice
    two = r["2"]
    assert two["parcel_id"] is None
    assert "another row already has this parcel" in two["raw"]["landed_enrich"]["parcel"]
    assert r["3"] == before["3"]                        # not a landed row: untouched
    four = r["4"]["raw"]["landed_enrich"]
    for step in ("parcel", "location", "kind", "flood", "mailing", "value"):
        assert four[step].startswith("unknown: "), step
    assert r["4"]["property_kind"] == "unknown"         # no guessed default

    undo = next((db / "data" / "undo").glob("enrich_landed_undo_*.jsonl"))
    _run(db, "--apply")                                 # second run: nothing left to do
    assert _rows(db) == r
    _run(db, "--undo", str(undo), "--apply")
    back = _rows(db)
    for k in before:
        for f in ("county", "parcel_id", "zip_code", "latitude", "owner_name", "market_value", "property_kind"):
            assert back[k].get(f) == before[k].get(f), (k, f)
        assert set(back[k]["raw"]) == set(before[k]["raw"]), k


def test_saved_plan_applies_and_undoes(db):
    before = _rows(db)
    plan = db / "plan.jsonl"
    _run(db, "--save-plan", str(plan))
    assert _rows(db) == before                          # saving a plan writes no row
    _run(db, "--plan", str(plan), "--apply")
    one = _rows(db)["1"]
    assert one["parcel_id"] == "0123456789" and one["market_value"] == 150000
    assert one["raw"]["flood_zone"]["zone"] == "AE"
    undo = next((db / "data" / "undo").glob("enrich_landed_undo_*.jsonl"))
    _run(db, "--undo", str(undo), "--apply")
    back = _rows(db)
    for k in before:
        for f in ("parcel_id", "latitude", "market_value", "property_kind"):
            assert back[k].get(f) == before[k].get(f), (k, f)
        assert set(back[k]["raw"]) == set(before[k]["raw"]), k


def test_failed_federal_call_is_marked_for_retry(db, monkeypatch):
    async def down(client, lat, lon):
        return "failed", None
    orig = el.plan_chunk
    monkeypatch.setattr(el, "plan_chunk", lambda *x, **k: orig(*x, **{**k, "geocode": _geo, "query": down}))
    assert el.main(["--apply"]) == 0
    st = _rows(db)["1"]["raw"]["landed_enrich"]
    assert st["flood"] == "unknown: FEMA request failed" and st["retry"] is True


# --- parcel point step (invented values) -----------------------------------------------------------
def _li(**kw):
    from foreclosure_scraper.models import Listing, ListingType
    base = dict(source="counties_nc.x", source_url="https://example.test/p", state="NC", county="Gaston",
                listing_type=ListingType.TAX_SALE, parcel_id="123456789", owner_name="DOE JOHN")
    base.update(kw)
    return Listing(**base)


class _Fit:
    def __init__(self, ok):
        self.ok = ok

    def in_county(self, *a):
        return self.ok


def _answers(**attrs):
    import enrich_landed as E
    return {E.point_key("NC", "Gaston", "123456789"): ({"lat": 35.3, "lon": -81.2, "attrs": attrs},
                                                       "NC OneMap parcels")}


def test_point_step_fills_from_the_parcel_record_and_types_bare_land():
    import enrich_landed as E
    li, st = _li(), [{}]
    pts = _answers(parval=900, landval=900, improvval=0, ownname="DOE JOHN", mailadd="1 Any St", mcity="X")
    records = E.step_point([li], st, points=pts, fit=_Fit(True))
    assert (li.latitude, li.market_value) == (35.3, 900)
    assert li.raw["owner_mailing"]["mailing"] == "1 Any St X"
    E.step_kind([li], st, records)
    assert li.property_kind_value() == "land"


def test_point_step_refuses_a_point_outside_the_county_or_a_built_parcel_as_land():
    import enrich_landed as E
    li, st = _li(), [{}]
    E.step_point([li], st, points=_answers(parval=900), fit=_Fit(False))
    assert li.latitude is None and li.market_value is None
    assert not E.no_building({"parval": 900, "landval": 100, "improvval": 800})
    assert not E.no_building({"parval": 900, "landval": 900, "improvval": 0, "structyear": 1990})


def test_use_wording_needs_to_name_the_structure():
    import enrich_landed as E
    assert E.kind_from_use("1.01-SFD Dwelling").value == "single_family"
    assert E.kind_from_use("RA 01-SFR-CONST(01-SFR)").value == "single_family"
    assert E.kind_from_use("VAC RES/ RURAL < 10").value == "land"
    assert E.kind_from_use("Residential") is None and E.kind_from_use("RA") is None


def test_fetch_missing_asks_only_for_new_numbers(tmp_path):
    import json
    import fetch_parcel_points as F
    out = tmp_path / "p.jsonl"
    out.write_text(json.dumps({"state": "NC", "county": "Gaston", "id": "1", "answer": None}) + "\n")
    assert F.fetch_missing({("NC", "Gaston"): {"1": "1"}, ("SC", "York"): {"2": "2"}}, out) == 0


def test_saved_plan_skips_what_changed():
    import enrich_landed as E
    p = {"id": 1, "key": "k", "source_url": "u", "identity": {}, "fields": {"latitude": 1.0, "city": "A"},
         "raw": {"a": 1, "b": 2}, "before": {"latitude": None, "city": None}, "raw_before": {"b": 0}}
    got = E.still_applies(p, {"latitude": 5.0, "city": None, "raw": {"b": 9}})
    assert got["fields"] == {"city": "A"} and got["raw"] == {"a": 1}


def test_assessed_only_county_cache_gives_no_value(monkeypatch, tmp_path):
    """Barnwell/Saluda caches hold the SC assessed figure; it must not come out as a value."""
    from foreclosure_scraper import parcel_cache as pc
    f = tmp_path / "x.sqlite"
    f.write_text("")
    monkeypatch.setattr(pc, "_db_path", lambda county, state: f)
    monkeypatch.setattr(pc, "roll_db_path", lambda county, state: tmp_path / "none")
    monkeypatch.setattr(pc, "cache_is_stale", lambda county, state: False)
    monkeypatch.setattr(pc, "_query_file",
                        lambda *a: ({"owner": "A B", "market_value": 100.0, "tax_value": 100.0}, "exact"))
    assert pc.lookup("Barnwell", "0930000009", "SC") == {"owner": "A B"}
    assert pc.lookup("Kershaw", "0930000009", "SC")["market_value"] == 100.0
