"""The four tests of docs/DPA_LEAD_RULES.md 1.2 (scope guard for the year rule). Invented data."""
from datetime import date
from pathlib import Path

from foreclosure_scraper import distress_score as S
from foreclosure_scraper.models import Listing, ListingType

TODAY = date(2026, 12, 29)
NOPE = Path("/nonexistent/listings.json")


def li(raw, lt=ListingType.TAX_LIEN, **kw):
    base = dict(source="counties_nc.nc_tax_lien_ads", source_url="u", listing_type=lt, state="NC",
                county="Gaston", parcel_id="P1", street_address="1 Test Rd", raw=raw)
    base.update(kw)
    return Listing(**base)


def one_year(balance=2500.0):
    return {"tax_owed": {"balance": balance},
            "multi_year_delinquent_tax": {"matured_years": [2025]}}


def score(row):
    S.score_board([row], previous_path=NOPE, today=TODAY)
    return row.raw["distress_stack"]


def held(ds):
    return S.TAX_HELD_ONE_YEAR in ds.get("held_signals", [])


def test_one_year_with_a_dead_owner_and_no_probate_still_counts():
    ds = score(li(one_year(), owner_name="DOE JOHN HEIRS"))
    assert "tax_lien" in ds["signals"] and not held(ds)


def test_one_year_with_a_filed_tax_foreclosure_is_not_held():
    ds = score(li(one_year(), lt=ListingType.LIS_PENDENS, source="counties_nc.nc_tax_foreclosure_test"))
    assert not held(ds)


def test_six_year_tax_only_lead_ranks_as_without_the_label():
    six = {"tax_owed": {"balance": 9000.0},
           "multi_year_delinquent_tax": {"matured_years": [2020, 2021, 2022, 2023, 2024, 2025]}}
    a = score(li(dict(six)))
    monkey = S.one_year_rule_on
    S.one_year_rule_on = lambda: False
    try:
        b = score(li(dict(six)))
    finally:
        S.one_year_rule_on = monkey
    assert (a["tier"], a["score"]) == (b["tier"], b["score"])


def test_gate_result_does_not_change_with_the_dollar_balance():
    assert held(score(li(one_year(50.0)))) == held(score(li(one_year(500000.0))))
