"""Guard (2026-12-22, owner decision e): a tax source whose own rows list 2+ unpaid years has
demonstrated it enumerates every year -- but until it is actually added to distress_score.
YEAR_ENUMERATING_SOURCES, its one-year rows silently read as years_unknown instead of
tax_one_year_late. Found live this way for counties_nc.nc_columbus_tax: the apply's own output
had no tax_ingest_guard.one_year_late line at all for that source, easy to read as "no one-year
rows exist" rather than "the allowlist gap is silently eating them." withhold() now surfaces
this every run via stats["unenumerated_sources"], so it cannot be silent again.
"""
from __future__ import annotations

from datetime import date, datetime

from foreclosure_scraper import distress_score as ds
from foreclosure_scraper import tax_ingest_guard as guard
from foreclosure_scraper.models import Listing, ListingType, PropertyKind

TODAY = date(2026, 12, 22)
_NOW = datetime(2026, 12, 22)


def _row(years, source, *, state="NC", county="Columbus"):
    raw = {"some_future_tax": {"years_unpaid": years, "balance_owed": 900.0}}
    return Listing(source=source, source_url="https://x.invalid/1", listing_type=ListingType.TAX_LIEN,
                   property_kind=PropertyKind.UNKNOWN, state=state, county=county,
                   parcel_id="1", street_address="1 TEST LN", judgment_amount=900.0,
                   first_seen=_NOW, last_seen=_NOW, raw=raw)


def test_a_new_multiyear_source_outside_the_allowlist_is_flagged():
    src = "counties_nc.not_yet_added_to_allowlist"
    assert src not in ds.YEAR_ENUMERATING_SOURCES
    li = _row([2015, 2016, 2017], src)
    _kept, stats = guard.withhold([li], today=TODAY)
    assert stats["unenumerated_sources"] == {src: 1}


def test_an_allowlisted_multiyear_source_is_not_flagged():
    src = "counties_nc.nc_its_public_tax"
    assert src in ds.YEAR_ENUMERATING_SOURCES
    li = _row([2015, 2016, 2017], src)
    _kept, stats = guard.withhold([li], today=TODAY)
    assert stats["unenumerated_sources"] == {}


def test_a_single_year_row_is_not_flagged_even_outside_the_allowlist():
    # One year is not evidence the source enumerates every year -- only 2+ proves it.
    src = "counties_nc.not_yet_added_to_allowlist"
    li = _row([2015], src)
    _kept, stats = guard.withhold([li], today=TODAY)
    assert stats["unenumerated_sources"] == {}
