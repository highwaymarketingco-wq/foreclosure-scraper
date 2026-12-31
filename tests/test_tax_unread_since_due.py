"""A bill read before it was due is not late just because the date passed (R6, 2026-12-30)."""
from datetime import date

from foreclosure_scraper import distress_score as D
from foreclosure_scraper.models import Listing


def _li(last_seen):
    return Listing.model_validate({"source": "counties_sc.greenwood_corebtpay_delinquent_tax",
                                   "source_url": "https://example.invalid/1", "state": "SC", "county": "Greenwood",
                                   "listing_type": "tax_lien", "parcel_id": "1", "last_seen": last_seen,
                                   "raw": {"tax_owed": {"balance": 900.0, "year": 2026, "kind": "delinquent_tax"}}})


def _names(li, today):
    return {s[0] for s in D._collect(li, None, today).signals}


def test_the_due_date_passing_alone_adds_no_debt():
    li = _li("2026-12-01T00:00:00")
    for day in (date(2026, 12, 30), date(2027, 1, 20)):
        assert not _names(li, day) & {"recorded_debt", "tax_lien"}


def test_a_read_after_the_due_date_counts():
    assert _names(_li("2027-01-18T00:00:00"), date(2027, 1, 20)) & {"recorded_debt", "tax_lien"}
