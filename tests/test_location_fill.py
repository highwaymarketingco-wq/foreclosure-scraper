"""scripts/location_fill.py: county check on geocodes, date/year rules, fill-only entries. All data made up."""
from __future__ import annotations

import json
import sqlite3
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import location_fill as lf  # noqa: E402
from foreclosure_scraper import board_db  # noqa: E402
from foreclosure_scraper import web_artifact as wa  # noqa: E402
from foreclosure_scraper.models import Listing  # noqa: E402


def _row(**kw):
    r = {"state": "NC", "county": "Wake", "street_address": "12 EXAMPLE ST", "zip": "", "city": "",
         "fills": {}}
    r.update(kw)
    return r


def _got(county="183", exact=True, street="12 EXAMPLE ST"):
    return (f"{street}, RALEIGH, NC, 27601", exact, 35.77, -78.64, "37", county)


def test_geocode_must_land_in_the_rows_county_and_keep_the_number():
    fips = {("NC", "Wake"): "183"}
    assert lf.accept(_row(), _got(), fips) == ("Raleigh", "27601")
    assert lf.accept(_row(), _got(county="063"), fips) is None
    assert lf.accept(_row(), _got(street="14 EXAMPLE ST"), fips) is None
    assert lf.accept(_row(zip="28801"), _got(), fips) is None
    assert lf.accept(_row(), _got(exact=False, street="12 OTHER ST"), fips) is None


def test_mc_counties_sort_first(tmp_path):
    (tmp_path / "census").mkdir()
    (tmp_path / "census" / "nc_sc_county_population_2024.csv").write_text(
        "state,county\nNC,Macon\nNC,McDowell\nNC,Lincoln\n")
    assert lf.county_fips(tmp_path) == {("NC", "Lincoln"): "001", ("NC", "McDowell"): "003",
                                        ("NC", "Macon"): "005"}


def test_wrong_state_zip_dates_and_years():
    assert lf.wrong_state_zip("NC", "29601") and lf.wrong_state_zip("SC", "28801")
    assert not lf.wrong_state_zip("SC", "29601") and not lf.wrong_state_zip("NC", "")
    assert lf.clean_date("2024-12-16T00:00:00Z") == "2024-12-16"
    assert lf.clean_date("3/5/2001") == "2001-03-05"
    assert lf.clean_date("1900-01-01") is None and lf.clean_date("2099-01-01") is None
    assert lf.clean_year("0.0") is None and lf.clean_year(1987.0) == 1987


def test_entry_fills_blanks_only_and_records_unknown():
    ro = sqlite3.connect(":memory:")
    ro.execute("create table listings(id integer, dedupe_key text)")
    rec = {"source": "x.y", "source_url": "https://example.invalid/1", "state": "NC", "county": "Wake",
           "parcel_id": "0123456789", "city": "Cary", "year_built": None, "raw": {}}
    plan = {"id": 1, "key": "parcel:NC:wake:0123456789", "owner": None,
            "fills": {"city": "Raleigh", "year_built": 1960, "sale": {"date": "2001-03-05", "amount": 90000.0}},
            "src": {"sale": "parcel_cache"}, "why": {"street": "not published"}}
    e = lf.build_entry(plan, rec, plan["key"], ro, set(), "2026-12-29", Counter())
    assert e["fields"] == {"year_built": 1960} and not e["identity"]
    assert e["raw"]["last_sale"]["basis"] == "recorded_sale" and e["raw"]["gis"]["last_sale"]["amount"] == 90000.0
    assert e["raw"]["location_fill"]["unknown"] == {"street": "not published"}


def test_apply_and_undo_on_a_scratch_board(tmp_path, monkeypatch):
    monkeypatch.delenv(board_db.ENV, raising=False)
    board_db._BOUND_CACHE.clear()
    docs = tmp_path / "docs"
    docs.mkdir()
    wa.write_artifact([Listing(source="counties_nc.example", source_url="https://example.invalid/1", state="NC",
                               county="Wake", street_address="12 EXAMPLE ST", zip_code="29601")],
                      {"notes": "seed"}, docs_dir=docs)
    monkeypatch.setenv(board_db.ENV, str(tmp_path / "board.db"))
    board_db.import_from_docs(docs)

    def read():
        con = sqlite3.connect(tmp_path / "board.db")
        i, k, d = con.execute("select id, dedupe_key, doc from listings").fetchone()
        con.close()
        return i, k, json.loads(d)

    i, key, _ = read()
    plan = tmp_path / "plan.jsonl"
    plan.write_text(json.dumps({"id": i, "key": key, "owner": None, "why": {}, "src": {"zip": "us_census_geocoder"},
                                "fills": {"clear_zip": "29601", "zip_code": "27601", "city": "Raleigh"}}) + "\n")
    undo = tmp_path / "undo.jsonl"
    assert lf.main(["apply", "--plan", str(plan), "--undo", str(undo)]) == 0
    assert read()[2]["zip_code"] == "29601" and not undo.exists()          # dry run by default
    assert lf.main(["apply", "--plan", str(plan), "--undo", str(undo), "--apply"]) == 0
    _, new_key, doc = read()
    assert doc["zip_code"] == "27601" and doc["city"] == "Raleigh" and new_key != key
    assert doc["raw"]["location_fill"]["removed_zip"]["zip"] == "29601"
    assert lf.main(["undo", "--undo", str(undo), "--apply"]) == 0
    _, back_key, doc = read()
    assert doc["zip_code"] == "29601" and not doc.get("city") and back_key == key
    board_db._BOUND_CACHE.clear()
