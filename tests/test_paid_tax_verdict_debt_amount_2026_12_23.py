"""A paid or not-owed tax verdict takes the tax balance out of the debt credit even when the
amount is labelled "judgment" (found 2026-12-23: 34 rows stayed scored on tax the county
shows as paid, three of them HOT)."""
from datetime import date
from pathlib import Path

import pytest

from foreclosure_scraper import distress_score as D
from foreclosure_scraper.models import Listing

TODAY = date(2026, 12, 23)
PAID = {"signal": "tax_lien", "verdict": "stale", "checked_at": "2026-12-18T16:00:00Z",
        "expires_at": "2027-01-17T16:00:00Z",
        "governs": ["tax_lien:property_tax", "tax_sale:property_tax", "recorded_debt:tax"]}


def row(amount, verification=(PAID,), listing_type="estate_lead", **raw):
    raw = {"tax_owed": {"balance": 1246.77, "kind": "delinquent_tax", "year": 2025},
           "amount_owed": {"value": amount, "source": "judgment", "label": "Judgment / indebtedness",
                           "is_actual_debt": True},
           "verification": list(verification), **raw}
    return Listing(source="counties_nc.nc_heir_estate_parcels", source_url="https://example.test/p",
                   listing_type=listing_type, state="NC", county="Buncombe", parcel_id="9647949993",
                   owner_name="DOE JANE HEIRS", raw=raw)


def signals(li):
    D.score_board([li], previous_path=Path("/nonexistent/previous.json"), today=TODAY)
    return set(li.raw["distress_stack"].get("signals") or [])


def test_an_amount_equal_to_the_tax_balance_goes_with_a_paid_verdict_whatever_its_label():
    assert "recorded_debt" not in signals(row(1246.77))
    assert "recorded_debt" in signals(row(1246.77, verification=()))          # no verdict: the debt stands


def test_a_real_court_or_lien_row_keeps_its_judgment_even_when_the_amounts_are_equal():
    assert "recorded_debt" in signals(row(1246.77, listing_type="lis_pendens"))
    assert "recorded_debt" in signals(row(1246.77, liens=[{"type": "judgment", "amount": 1246.77}]))


def test_without_the_rule_the_mislabelled_balance_kept_its_credit(monkeypatch):
    monkeypatch.setattr(D, "RULE_PAID_VERDICT_COVERS_EQUAL_AMOUNT", False)
    assert "recorded_debt" in signals(row(1246.77))


def test_a_different_amount_is_left_alone_until_the_second_rule_is_approved(monkeypatch):
    assert D.RULE_JUDGMENT_LABEL_NEEDS_A_RECORD is False                       # held 2026-12-23
    assert "recorded_debt" in signals(row(431.36))
    monkeypatch.setattr(D, "RULE_JUDGMENT_LABEL_NEEDS_A_RECORD", True)
    assert "recorded_debt" not in signals(row(431.36))
    # a row that does carry a court or lien record keeps its judgment
    assert "recorded_debt" in signals(row(431.36, liens=[{"type": "judgment", "amount": 431.36}]))


def test_what_counts_as_a_court_or_lien_record():
    assert not D.has_court_or_lien_record(row(1.0))
    assert D.has_court_or_lien_record(row(1.0, listing_type="lis_pendens"))
    assert D.has_court_or_lien_record(row(1.0, liensnc={"filing": "x"}))
