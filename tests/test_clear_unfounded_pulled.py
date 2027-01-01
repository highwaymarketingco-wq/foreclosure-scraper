"""Which "presumed withdrawn" tags are cleared, and what the clearing writes."""
from __future__ import annotations

from datetime import date, datetime, timezone

import clear_unfounded_pulled as C
from foreclosure_scraper import board_db

TODAY = datetime(2027, 1, 1, tzinfo=timezone.utc)
FAILED = {"counties_nc.gaston_vacant"}


def _row(source="counties_nc.gaston_vacant", stamp=C.RUN_STAMP, ltype="distressed", **raw):
    return {"source": source, "source_url": "https://example.test/1", "state": "NC", "county": "Gaston",
            "parcel_id": "3579343732", "listing_type": ltype, "auction_status": "presumed_withdrawn",
            "raw": {"pulled_sale": {"first_missed_at": stamp, "consecutive_misses": 1,
                                    "presumed_withdrawn": True}, "stale_case": True, **raw}}


def _check(verdict="confirmed", at="2026-12-20T00:00:00Z"):
    return {"signal": "tax_lien", "verifier": "tax_lien_ptscloud", "verdict": verdict,
            "checked_at": at, "expires_at": "2099-01-01T00:00:00Z",
            "evidence": {"tax_parcel_row_own": True}}


def test_a_failed_source_of_the_recorded_run_is_cleared():
    assert C.reason(_row(), FAILED, TODAY) == "run"


def test_another_run_or_a_source_that_ran_is_left():
    assert C.reason(_row(stamp="2026-09-22T15:59:20.950113Z"), FAILED, TODAY) is None
    assert C.reason(_row(source="counties_nc.other"), FAILED, TODAY) is None


def test_a_later_confirmed_county_check_clears_a_tax_roll_row_only():
    row = _row(source="counties_nc.x", ltype="tax_lien", verification=[_check()])
    assert C.reason(row, FAILED, TODAY) == "county"
    assert C.reason(dict(row, listing_type="tax_sale"), FAILED, TODAY) is None
    for rec in (_check("stale"), _check(at="2026-10-01T00:00:00Z")):
        row["raw"]["verification"] = [rec]
        assert C.reason(row, FAILED, TODAY) is None
    other = _check()
    other["evidence"]["owner_match"] = "different"
    row["raw"]["verification"] = [other]
    assert C.reason(row, FAILED, TODAY) is None


def test_clearing_removes_the_tag_and_status_and_can_be_put_back():
    c = C.cleared(_row(), date(2027, 1, 1))
    assert c["raw"]["pulled_sale"] is board_db.DELETE_RAW_FIELD
    assert c["raw"]["stale_case"] is board_db.DELETE_RAW_FIELD
    assert c["fields"] == {"auction_status": None}
    assert c["before"] == {"auction_status": "presumed_withdrawn"}
    assert c["raw_before"]["pulled_sale"]["first_missed_at"] == C.RUN_STAMP
    assert c["raw_before"]["stale_case"] is True


def test_a_newer_run_record_is_refused():
    try:
        C.failed_sources({"generated_at": "2027-02-01T00:00:00+00:00", "sources": []})
    except SystemExit:
        return
    raise AssertionError("accepted")
