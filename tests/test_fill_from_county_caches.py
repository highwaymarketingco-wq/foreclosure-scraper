"""Filling board rows from the five NC county caches. Invented data."""
import json
import sqlite3
import sys
from collections import Counter
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import fill_from_county_caches as F  # noqa: E402
from foreclosure_scraper import board_db, parcel_cache as pc  # noqa: E402
from foreclosure_scraper import web_artifact as wa  # noqa: E402
from foreclosure_scraper.models import Listing, ListingType  # noqa: E402

QUOTED = '12 MILL RD" "TESTWOOD" "28170-0001 TESTWOOD NC 28170-0001'


def test_broken_mailing_is_rebuilt_or_dropped():
    assert F.clean_mailing(QUOTED) == "12 MILL RD TESTWOOD NC 28170-0001"
    assert F.clean_mailing("PO BOX 4 TESTWOOD NC 28170") == "PO BOX 4 TESTWOOD NC 28170"
    assert F.clean_mailing('C/O A PERSON" "TESTWOOD" "28170 TESTWOOD NC 28170') is None
    assert F.clean_mailing('" "" "') is None


def test_town_tail_comes_off_an_upper_case_street_only():
    assert F.street_of("12 MILL RD Gulledge Township") == "12 MILL RD"
    assert F.street_of("12 Mill Road") == "12 Mill Road"
    assert F.street_of("12 MILL RD") == "12 MILL RD"


def test_mailings_that_are_not_written():
    for bad in ("377 PT KITTERY TESTWOOD NC 27332", "1950 LN DUFFERS TESTWOOD NC 27332"):
        assert "owner_mailing" not in F.usable_hit({"raw": {}}, {"owner_mailing": bad}, "Lee", Counter())
    good = {"owner_mailing": "377 KITTERY PT TESTWOOD NC 27332"}
    assert F.usable_hit({"raw": {}}, good, "Lee", Counter()) == good
    held = {"raw": {"owner_mailing": {"mailing": "PO BOX 9 ELSEWHERE NC 28000"}}}
    assert "owner_mailing" not in F.usable_hit(held, good, "Lee", Counter())


def test_what_is_held_back():
    hit = {"owner": "OTHER BUYER", "address": "90 MILL RD", "owner_mailing": "1 A ST X NC 28000",
           "market_value": 90000.0, "year_built": 1990, "acreage": 2.0, "bldg_value": 50000.0}
    rec = {"owner_name": "SAMPLE PERSON", "street_address": "12 MILL RD", "raw": {}}
    got = F.usable_hit(rec, hit, "Lee", Counter())
    assert not {"market_value", "year_built", "acreage", "owner_mailing"} & set(got)
    no_street = F.usable_hit(dict(rec, street_address=None), hit, "Lee", Counter())
    assert no_street["market_value"] == 90000.0 and "owner_mailing" not in no_street
    junk = F.usable_hit({"raw": {"junk_removed": {"market_value": 5}}}, hit, "Lee", Counter())
    assert "market_value" not in junk
    assert "market_value" not in F.usable_hit({"raw": {}}, dict(hit, market_value=600), "Lee", Counter())
    assert "year_built" not in F.usable_hit({"raw": {}}, dict(hit, bldg_value=0), "Beaufort", Counter())
    assert F.usable_hit({"raw": {}}, dict(hit, bldg_value=0), "Union", Counter())["year_built"] == 1990


def row(n, pid, **kw):
    base = dict(source="counties_nc.sample", source_url=f"https://example.invalid/{n}",
                listing_type=ListingType.TAX_LIEN, state="NC", county="Lee", parcel_id=pid, raw={})
    base.update(kw)
    return Listing(**base)


def cache(path, rows):
    cols = ["id", "owner", "address", "owner_mailing", "market_value", "acreage", "year_built",
            "land_value", "bldg_value"]
    con = sqlite3.connect(path)
    con.execute(f"create table parcels ({','.join(cols)})")
    con.executemany(f"insert into parcels values ({','.join('?' * len(cols))})", rows)
    con.commit()
    con.close()


@pytest.fixture
def board(tmp_path, monkeypatch):
    monkeypatch.delenv(board_db.ENV, raising=False)
    board_db._BOUND_CACHE.clear()
    board_db._SEEN_SEQ.clear()
    wa._LOAD_STAMPS.clear()
    docs = tmp_path / "docs"
    docs.mkdir()
    wa.write_artifact([row(1, "900000000001", owner_name="SAMPLE PERSON"),
                       row(2, "900000000002", market_value=75000.0, owner_name="KEPT NAME")],
                      {"notes": "seed"}, docs_dir=docs)
    db = tmp_path / "board.db"
    monkeypatch.setenv(board_db.ENV, str(db))
    board_db.import_from_docs(docs, db)
    d = tmp_path / "data" / "parcel_cache"
    d.mkdir(parents=True)
    for county in F.COUNTIES:
        cache(d / f"{county.lower()}_nc.sqlite", [
            ("900000000001", "SAMPLE PERSON", "12 MILL RD", "12 MILL RD TESTWOOD NC 28170",
             100000.0, 1.5, 1990, 20000.0, 80000.0),
            ("900000000002", "SOMEONE ELSE", "14 MILL RD", None, 200000.0, 2.0, 0, 200000.0, 0.0),
        ] if county == "Lee" else [])
    monkeypatch.setattr(pc, "CACHE_DIR", d)
    pc._CONN.clear()
    pc._CONN_COLS.clear()
    yield tmp_path
    board_db._BOUND_CACHE.clear()
    pc._CONN.clear()
    pc._CONN_COLS.clear()


def records():
    ro = board_db.connect_ro()
    shared = board_db._Shared(ro)
    out = {i: shared.inflate(json.loads(d), r)
           for i, r, d in ro.execute("select id,shared_refs,doc from listings order by id")}
    ro.close()
    return list(out.values())


def test_dry_run_apply_and_undo(board):
    plan = str(board / "plan.json")
    before = records()
    assert F.main(["--plan", plan]) == 0
    assert records() == before
    assert F.main(["--apply", "--plan", plan]) == 0
    first, second = records()
    assert first["market_value"] == 100000.0 and first["year_built"] == 1990
    assert first["street_address"] == "12 MILL RD"
    assert first["raw"]["value_split"]["building_value"] == 80000.0
    assert first["raw"]["owner_mailing"]["mailing"].startswith("12 MILL RD")
    # a value the row holds is never replaced, and a split far from it is not written
    assert second["market_value"] == 75000.0 and second["owner_name"] == "KEPT NAME"
    assert not second["raw"].get("value_split")
    undo = next((board / "data" / "undo").glob("*.jsonl"))
    assert F.main(["--undo", str(undo), "--apply"]) == 0
    for old, new in zip(before, records()):
        for f in (*F.TOP, "street_address", "parcel_id"):
            assert old.get(f) == new.get(f), f
        for k in ("value_split", "owner_mailing", "gis"):
            assert (old.get("raw") or {}).get(k) == (new.get("raw") or {}).get(k), k
