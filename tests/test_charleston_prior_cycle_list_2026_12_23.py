"""The Charleston listing PDF stays posted all year: a header sale date long past marks the file
as last cycle's list, so its rows are not read as an upcoming sale (2026-12-23)."""
from datetime import datetime

from foreclosure_scraper.scrapers.counties_sc import charleston_delinquent_tax as ch


def test_a_header_date_months_past_is_last_cycles_list():
    assert ch.is_prior_cycle_list(datetime(2025, 12, 8), now=datetime(2026, 8, 25))


def test_an_upcoming_or_just_held_sale_is_this_cycles_list():
    assert not ch.is_prior_cycle_list(datetime(2026, 11, 9), now=datetime(2026, 10, 6))    # ahead
    assert not ch.is_prior_cycle_list(datetime(2026, 11, 9), now=datetime(2026, 12, 23))   # 44 days ago
    assert ch.is_prior_cycle_list(datetime(2026, 11, 9), now=datetime(2027, 2, 1))         # 84 days ago
    assert not ch.is_prior_cycle_list(None, now=datetime(2026, 12, 23))                    # no date: not judged
