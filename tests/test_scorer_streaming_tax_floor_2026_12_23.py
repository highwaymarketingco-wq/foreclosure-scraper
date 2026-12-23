"""The streaming pass puts county-confirmed late years on the row."""
from __future__ import annotations

import importlib.util
import json
from datetime import date
from pathlib import Path

from foreclosure_scraper import board_db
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

