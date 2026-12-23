"""The streaming pass puts county-confirmed late years on the row, and the trivial-balance floor
covers standing tax_sale rows too."""
from __future__ import annotations

import importlib.util
import json
from datetime import date
from pathlib import Path

import pytest

from foreclosure_scraper import board_db
from foreclosure_scraper.distress_score import score_board
from foreclosure_scraper.models import Listing

_spec = importlib.util.spec_from_file_location(
    "sbs_floor", Path(__file__).resolve().parents[1] / "scripts" / "score_board_streaming.py")
sbs = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sbs)

TODAY = date(2026, 12, 23)


def _record(verdict, **evidence):
    return {"signal": "tax_lien", "verdict": verdict, "checked_at": "2026-12-20T00:00:00Z",
            "expires_at": "2027-03-01T00:00:00+00:00", "verifier": "t",
            "evidence": {"tax_parcel_row_own": True, **evidence}}


def _run_pass(tmp_path, monkeypatch, raw):
    """One row in a temporary board database, scored and written by the script itself."""
    docs = tmp_path / "docs"
    docs.mkdir()
    db = tmp_path / "board.db"
    doc = {"source": "counties_nc.nc_its_public_tax", "source_url": "https://x/1", "state": "NC",
           "county": "Wake", "parcel_id": "0123456789", "listing_type": "tax_lien",
           "street_address": "12 Example St", "raw": raw}
    li = Listing.model_validate(doc)
    conn = board_db.connect(db)
    conn.execute("INSERT INTO listings (id, dedupe_key, state, county, source, parcel_id, doc, updated_at)"
                 " VALUES (1,?,?,?,?,?,?,0)",
                 (li.dedupe_key(), "NC", "Wake", li.source, li.parcel_id, json.dumps(doc)))
    conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('docs_dir', ?)", (str(docs.resolve()),))
    conn.commit()
    conn.close()
    monkeypatch.setenv("BOARD_DB", str(db))
    monkeypatch.setattr(sbs, "REPO", tmp_path)
    monkeypatch.setattr(sbs, "UNDO_DIR", tmp_path / "undo")
    assert sbs.main(["--sample-rows", "10", "--apply", "--by-id", "--no-verification",
                     "--as-of", TODAY.isoformat(), "--ledger-dir", str(tmp_path / "led")]) == 0
    conn = board_db.connect(db)
    out = json.loads(conn.execute("SELECT doc FROM listings WHERE id=1").fetchone()[0])
    conn.close()
    return out["raw"]


def test_streaming_pass_writes_the_county_confirmed_late_years_to_the_row(tmp_path, monkeypatch):
    raw = _run_pass(tmp_path, monkeypatch, {"verification": [_record(
        "confirmed", total_delinquent=1500.0, delinquent_by_year={"2023": 500, "2024": 1000})]})
    assert raw["tax_owed"]["years_delinquent"] == 2
    assert raw["tax_owed"]["source"] == "county_site_verified"
    assert raw["tax_county_check"]["verdict"] == "confirmed"
    assert raw["distress_stack"]["tax_years_late"] == 2


def test_streaming_pass_removes_a_balance_the_county_shows_as_paid(tmp_path, monkeypatch):
    raw = _run_pass(tmp_path, monkeypatch, {
        "tax_owed": {"balance": 900.0, "kind": "delinquent_tax", "source": "roll"},
        "verification": [_record("stale", total_delinquent=0)]})
    assert "tax_owed" not in raw
    assert raw["tax_county_check"]["verdict"] == "stale"


def _sale_row(**kw):
    fields = dict(source="counties_sc.york_delinquent_tax", source_url="https://x/2", state="SC",
                  county="York", parcel_id="5551112222", listing_type="tax_sale",
                  street_address="14 Example St", raw={})
    fields.update(kw)
    return Listing(**fields)


def _score(*rows):
    score_board(list(rows), previous_path=Path("/nonexistent"), today=TODAY)
    return rows[0].raw["distress_stack"]


def test_a_standing_tax_sale_row_under_the_floor_earns_no_tax_credit():
    ds = _score(_sale_row(raw={"tax_owed": {"balance": 6.65},
                               "amount_owed": {"value": 6.65, "source": "judgment"}}))
    assert ds["signals"] == []
    assert _score(_sale_row(source=CHARLESTON, county="Charleston", opening_bid=12.0))["signals"] == []


CHARLESTON = "counties_sc.charleston_tax_sale_xlsx"


@pytest.mark.parametrize("source", ["counties_sc.york_delinquent_tax", "counties_sc.spartanburg_delinquent_tax",
                                    "counties_sc.qpaybill_delinquent_roll"])
def test_an_opening_bid_that_is_not_the_amount_owed_is_not_a_tax_amount(source):
    ds = _score(_sale_row(source=source, opening_bid=1.0))
    assert "tax_sale" in ds["signals"]
    assert ds["tax_sale_no_amount"] is True


def test_a_tax_sale_row_at_or_over_the_floor_or_with_a_sale_date_keeps_its_signal():
    assert "tax_sale" in _score(_sale_row(raw={"tax_owed": {"balance": 25.0}}))["signals"]
    assert "tax_sale" in _score(_sale_row(opening_bid=5.0, sale_date=date(2027, 1, 10)))["signals"]
    # the largest amount on the row decides
    assert "tax_sale" in _score(_sale_row(source=CHARLESTON, county="Charleston", opening_bid=900.0,
                                          raw={"tax_owed": {"balance": 3.0}}))["signals"]


def test_a_tax_sale_row_with_no_amount_is_scored_as_before_and_reported():
    ds = _score(_sale_row())
    assert "tax_sale" in ds["signals"]
    assert ds["tax_sale_no_amount"] is True
    assert "tax_sale_no_amount" not in _score(_sale_row(source=CHARLESTON, county="Charleston",
                                                        opening_bid=900.0))
    # a sibling row on the parcel that states the amount answers for it
    bare, roll = _sale_row(), _sale_row(source_url="https://x/3", listing_type="tax_lien",
                                        raw={"tax_owed": {"balance": 400.0}})
    assert "tax_sale_no_amount" not in _score(bare, roll)
