"""A parcel's cleared tax verdict answers a sibling roll row (2026-12-30)."""
from datetime import datetime, timezone

from foreclosure_scraper.models import Listing
from foreclosure_scraper.tax_binding import SHARED_PARCEL, restore_verified_tax, share_parcel_verdicts

NOW = datetime(2026, 12, 30, tzinfo=timezone.utc)
PIN = "000000000100000"
SRC = "counties_nc.buncombe_delinquent_tax"


def row(address, raw, parcel=PIN, source=SRC):
    return Listing(source=source, source_url="https://example.invalid/r", listing_type="tax_lien",
                   state="NC", county="Buncombe", street_address=address, parcel_id=parcel, raw=raw)


def verdict(word="stale", total=0, checked="2026-12-22T00:00:00Z"):
    return {"signal": "tax_lien", "verdict": word, "checked_at": checked, "expires_at": "2027-01-21T00:00:00Z",
            "verifier": "t", "evidence": {"pin": PIN, "total_delinquent": total, "address_relation": "match"}}


def owed(parcel=PIN):
    return {"tax_owed": {"balance": 250.85, "kind": "delinquent_tax", "basis": "own_record",
                         "year": 2025, "parcel": parcel}}


def pair(sibling_raw=None, record=None, **kw):
    a = row("1 Example Rd", {"verification": [record or verdict()]})
    b = row("2 Sample Ln", sibling_raw if sibling_raw is not None else owed(), **kw)
    return a, b


def test_cleared_verdict_reaches_the_sibling_and_removes_its_balance():
    a, b = pair()
    assert share_parcel_verdicts([a, b], NOW)["shared"] == 1
    assert b.raw["verification"][0][SHARED_PARCEL] is True
    restore_verified_tax([a, b], NOW)
    assert "tax_owed" not in b.raw and b.raw["tax_county_check"]["verdict"] == "stale"
    assert share_parcel_verdicts([a, b], NOW)["shared"] == 0


def test_confirmed_or_balance_left_is_not_shared():
    for rec in (verdict("confirmed", 100), verdict("stale", 100)):
        a, b = pair(record=rec)
        assert share_parcel_verdicts([a, b], NOW)["shared"] == 0


def test_own_record_other_number_and_mobile_home_are_left_alone():
    unconfirmed = dict(verdict("unconfirmed"), evidence={})
    for raw in (dict(owed(), verification=[unconfirmed]), owed("999999999900000"),
                dict(owed(), dillon_delinquent_tax={"real_or_mh": "M"})):
        a, b = pair(raw)
        assert share_parcel_verdicts([a, b], NOW)["shared"] == 0


def test_copy_is_withdrawn_when_a_newer_answer_confirms_a_balance():
    a, b = pair()
    share_parcel_verdicts([a, b], NOW)
    a.raw["verification"] = [verdict("confirmed", 100, "2026-12-29T00:00:00Z")]
    assert share_parcel_verdicts([a, b], NOW)["withdrawn"] == 1
    assert b.raw["verification"] == []


def test_expired_verdict_is_not_shared():
    a, b = pair(record=dict(verdict(), expires_at="2026-12-01T00:00:00Z"))
    assert share_parcel_verdicts([a, b], NOW)["shared"] == 0
