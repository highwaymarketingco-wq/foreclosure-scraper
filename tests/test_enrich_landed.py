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


def test_failed_federal_call_is_marked_for_retry(db, monkeypatch):
    async def down(client, lat, lon):
        return "failed", None
    orig = el.plan_chunk
    monkeypatch.setattr(el, "plan_chunk", lambda *x, **k: orig(*x, **{**k, "geocode": _geo, "query": down}))
    assert el.main(["--apply"]) == 0
    st = _rows(db)["1"]["raw"]["landed_enrich"]
    assert st["flood"] == "unknown: FEMA request failed" and st["retry"] is True
