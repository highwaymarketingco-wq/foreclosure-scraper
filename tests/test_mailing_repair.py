"""Damaged Anson and Lee mailing lines. Invented data."""
import json
import sqlite3
import sys
from collections import Counter
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import repair_damaged_mailings as R  # noqa: E402
from foreclosure_scraper import board_db, mailing_repair as M, parcel_cache as pc  # noqa: E402
from foreclosure_scraper import publish_internal  # noqa: E402
from foreclosure_scraper import web_artifact as wa  # noqa: E402
from foreclosure_scraper.models import Listing, ListingType  # noqa: E402

CITIES = {("NC", "27332"): {"TESTWOOD", "TEST SPRINGS"}, ("NC", ""): {"TESTWOOD", "TEST SPRINGS"}}
QUOTED = '12 MILL RD" "TESTWOOD" "28170-0001 TESTWOOD NC 28170-0001'


def lee(s):
    return M.repair(s, "Lee County", "NC", CITIES)


def test_anson_quoting():
    assert M.repair(QUOTED, "Anson", "NC") == "12 MILL RD TESTWOOD NC 28170-0001"
    assert M.repair('5 oak ct" "testwood" " testwood nc', "Anson", "NC") == "5 oak ct testwood nc"
    assert M.repair('C/O A PERSON" "TESTWOOD" "28170 TESTWOOD NC 28170', "Anson", "NC") is None
    assert M.repair('" "" "', "Anson", "NC") is None


def test_lee_street_type_goes_back_after_the_name():
    assert lee("467 RD TRIPLE LAKES TESTWOOD NC 27332") == "467 TRIPLE LAKES RD TESTWOOD NC 27332"
    assert lee("507 ST FOURTH S TESTWOOD NC 27332") == "507 FOURTH ST S TESTWOOD NC 27332"
    assert lee("308 ST 2ND E TEST SPRINGS NC 27332") == "308 2ND ST E TEST SPRINGS NC 27332"
    assert lee("12 RD COLON TESTWOOD NC") == "12 COLON RD TESTWOOD NC"
    assert lee("12 RD COLON NOWHERE NC 27332") is None
    assert lee("12 RD COLON TESTWOOD NC 99999") is None       # the ZIP does not name that town


@pytest.mark.parametrize("line", [
    "401 ST ANDREWS CHURCH RD TESTWOOD NC 27332", "5171 HWY 87 SOUTH TESTWOOD NC 27332",
    "215 E MAIN ST TESTWOOD NC 27332", "PO BOX 4 TESTWOOD NC 27332", "467 TRIPLE LAKES RD TESTWOOD NC"])
def test_sound_lines_are_left_alone(line):
    assert lee(line) == line


def test_other_places_are_left_alone():
    for county, state in (("Union", "NC"), ("Lee", "SC")):
        assert M.repair("467 RD TRIPLE LAKES TESTWOOD NC 27332", county, state, CITIES) \
            == "467 RD TRIPLE LAKES TESTWOOD NC 27332"


def test_out_of_state_and_missing_city_list_change_nothing():
    away = "3137 RD DOVER ELSEWHERE OH 44224"
    assert lee(away) == away
    line = "467 RD TRIPLE LAKES TESTWOOD NC 27332"
    assert M.repair(line, "Lee", "NC", {}) == line


def test_kept_value_is_never_published():
    assert "mailing_repair" in publish_internal.INTERNAL_BLOCKS and "mailing_repair" in wa.RAW_KEEP


@pytest.fixture
def board(tmp_path, monkeypatch):
    monkeypatch.delenv(board_db.ENV, raising=False)
    board_db._BOUND_CACHE.clear()
    board_db._SEEN_SEQ.clear()
    wa._LOAD_STAMPS.clear()
    docs = tmp_path / "docs"
    docs.mkdir()
    damaged = "467 RD TRIPLE LAKES TESTWOOD NC 27332"
    wa.write_artifact([Listing(
        source="counties_nc.sample", source_url="https://example.invalid/1", listing_type=ListingType.TAX_LIEN,
        state="NC", county="Lee", parcel_id="900000000001", street_address="467 TRIPLE LAKES RD",
        raw={"owner_mailing": {"mailing": damaged, "absentee": True, "mail_state": "NC"},
             "gis": {"mailing": damaged}, "heir_estate": {"mailing": damaged, "care_of": "KEPT"}})],
        {"notes": "seed"}, docs_dir=docs)
    db = tmp_path / "board.db"
    monkeypatch.setenv(board_db.ENV, str(db))
    board_db.import_from_docs(docs, db)
    d = tmp_path / "data" / "parcel_cache"
    d.mkdir(parents=True)
    con = sqlite3.connect(d / "lee_nc.sqlite")
    con.execute("create table parcels (id, address, owner_mailing)")
    con.execute("insert into parcels values ('900000000001', '467 TRIPLE LAKES RD', ?)", (damaged,))
    con.execute("insert into parcels values ('2', 'X', 'PO BOX 7 TESTWOOD NC 27332')")
    con.commit()
    con.close()
    monkeypatch.setattr(pc, "CACHE_DIR", d)
    pc._CONN.clear()
    pc._CONN_COLS.clear()
    yield tmp_path
    board_db._BOUND_CACHE.clear()
    pc._CONN.clear()
    pc._CONN_COLS.clear()


def record():
    ro = board_db.connect_ro()
    shared = board_db._Shared(ro)
    (d, r), = ro.execute("select doc,shared_refs from listings").fetchall()
    out = shared.inflate(json.loads(d), r)
    ro.close()
    return out["raw"]


def test_cache_reads_are_repaired(board):
    assert pc.lookup("Lee", "900000000001", "NC")["owner_mailing"] == "467 TRIPLE LAKES RD TESTWOOD NC 27332"


def test_dry_run_apply_again_and_undo(board):
    plan = str(board / "plan.json")
    before = record()
    assert R.main(["--plan", plan]) == 0 and record() == before
    assert R.main(["--apply", "--plan", plan]) == 0
    raw = record()
    good = "467 TRIPLE LAKES RD TESTWOOD NC 27332"
    assert [raw[k]["mailing"] for k in R.BLOCKS] == [good] * 3
    assert raw["owner_mailing"]["absentee"] is False and raw["heir_estate"]["care_of"] == "KEPT"
    assert raw["mailing_repair"]["owner_mailing"]["mailing"] == before["owner_mailing"]["mailing"]
    assert R.change({"state": "NC", "county": "Lee", "raw": raw}, Counter(), CITIES, "x") is None
    undo = next((board / "data" / "undo").glob("*.jsonl"))
    assert R.main(["--undo", str(undo), "--apply"]) == 0
    back = record()
    for k in (*R.BLOCKS, "mailing_repair"):
        assert back.get(k) == before.get(k), k
