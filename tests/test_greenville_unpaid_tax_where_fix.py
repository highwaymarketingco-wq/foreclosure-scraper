"""greenville_unpaid_tax_parcels (DISABLED 2026-12-06): the real prior-year-only predicate.

Live-verified 2026-12-21: `ACCTNO`'s leading 4 digits are the billing year. With the plain
filter `TOTTAX > 0 AND PAIDDATE IS NULL`, the layer matched 195,380 of its parcels that day (the
broken, 92%-of-the-county behaviour the 2026-12-06 disable comment describes). Adding
`AND ACCTNO NOT LIKE '2026%'` (the not-yet-due cycle on that date) brought it down to 2 rows,
both genuine small leftover prior-year balances. This file tests the predicate's date logic
only (no live network call); the layer itself stays disabled -- see its own comment for why a
~2-row real pool isn't worth re-enabling.
"""
from __future__ import annotations

from datetime import date

from foreclosure_scraper.scrapers.counties_generic.arcgis_distress_layers import (
    _greenville_unpaid_tax_where,
)

_BASE = "TOTTAX > 0 AND PAIDDATE IS NULL"


def test_inside_the_not_yet_due_window_excludes_the_current_cycle():
    assert _greenville_unpaid_tax_where(date(2026, 12, 21)) == (
        f"{_BASE} AND ACCTNO NOT LIKE '2026%'"
    )


def test_early_january_still_excludes_the_cycle_that_went_out_last_october():
    assert _greenville_unpaid_tax_where(date(2027, 1, 10)) == (
        f"{_BASE} AND ACCTNO NOT LIKE '2026%'"
    )


def test_january_16_the_window_closes_nothing_left_to_exclude():
    assert _greenville_unpaid_tax_where(date(2027, 1, 16)) == _BASE


def test_mid_year_no_not_yet_due_cycle_exists():
    assert _greenville_unpaid_tax_where(date(2027, 6, 1)) == _BASE


def test_october_1_the_new_cycle_starts_being_excluded():
    assert _greenville_unpaid_tax_where(date(2027, 10, 1)) == (
        f"{_BASE} AND ACCTNO NOT LIKE '2027%'"
    )


def test_defaults_to_the_real_date_when_none_given():
    assert _greenville_unpaid_tax_where().startswith(_BASE)
