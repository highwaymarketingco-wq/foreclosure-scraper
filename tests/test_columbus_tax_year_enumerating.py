"""counties_nc.nc_columbus_tax was added to distress_score.YEAR_ENUMERATING_SOURCES on
2026-12-22 (Hermes's 10/10 live cross-check against the county's own tax-card pages). This
locks in both the membership and the behavior it unlocks: a genuinely one-year-late Columbus
row gets retyped, the same as the other FULL HISTORY sources already in the allowlist."""
from __future__ import annotations

from datetime import date

from foreclosure_scraper import distress_score as ds
from foreclosure_scraper.enrichment_tax_owed import enrich_tax_owed
from foreclosure_scraper.models import Listing, ListingType

TODAY = date(2026, 12, 22)
SOURCE = "counties_nc.nc_columbus_tax"


def _columbus_row(years, balance=900.0):
    raw = {"nc_columbus_tax": {"years_unpaid": years, "total_due": balance}}
    li = Listing(source=SOURCE, source_url="https://secure.webtaxpay.com/?county=columbus&state=NC",
                 listing_type=ListingType.TAX_LIEN, state="NC", county="Columbus",
                 parcel_id="83730", street_address="1 Main St", owner_name="DOE JOHN Q",
                 judgment_amount=balance, raw=raw)
    enrich_tax_owed([li], today=TODAY)
    return li


def test_columbus_is_in_the_allowlist():
    assert SOURCE in ds.YEAR_ENUMERATING_SOURCES


def test_a_genuinely_one_year_late_columbus_row_is_retyped():
    assert ds.tax_years_standing(_columbus_row([2025]), TODAY) == ("one_year_late", 1)


def test_a_multi_year_columbus_row_still_scores_by_count_either_way():
    # 2+/5+ year scoring never depended on the allowlist -- only the one-year retype does.
    # Confirming that stays true for Columbus too (not a regression this entry could cause).
    assert ds.tax_years_standing(_columbus_row([2021, 2022, 2023, 2024, 2025]), TODAY) == (
        "5_plus_years", 5)
