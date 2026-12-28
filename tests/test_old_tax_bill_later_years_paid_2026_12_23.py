"""Owner decision 2026-12-23: one old unpaid tax bill is not a tax lead where the county's own
record shows every later year paid. The proof is the raw["tax_old_bill"] stamp a county re-read
writes; the scorer honours it only while it still describes the row."""
from __future__ import annotations

from datetime import date

from foreclosure_scraper import distress_score as ds
from foreclosure_scraper.enrichment_tax_owed import enrich_tax_owed
from foreclosure_scraper.models import Listing, ListingType
import pytest

@pytest.fixture(autouse=True)
def _before_unknown_years_hold(monkeypatch):
    """These rows carry a bare tax balance to stand for "a tax signal"; the 2026-12-27 hold on
    unestablished years is tested in test_owner_rules_2026_12_27.py."""
    monkeypatch.setenv("TAX_UNKNOWN_YEARS_HOLD", "0")


TODAY = date(2026, 12, 23)
SOURCE = "counties_nc.nc_columbus_tax"      # lists every unpaid year


def _row(years, stamp_years=None, listing_type=ListingType.TAX_LIEN):
    raw = {"nc_columbus_tax": {"years_unpaid": years, "total_due": 900.0}}
    if stamp_years is not None:
        raw["tax_old_bill"] = {"later_years_paid": True, "old_years": stamp_years,
                               "later_years": {"2020": "PAID", "2021": "PAID"}, "read_on": "2026-12-23"}
    li = Listing(source=SOURCE, source_url="https://example.test/p", listing_type=listing_type,
                 state="NC", county="Columbus", parcel_id="83730", street_address="1 Main St",
                 owner_name="DOE JOHN Q", judgment_amount=900.0, raw=raw)
    enrich_tax_owed([li], today=TODAY)
    return li


def _signals(li):
    c = ds._collect(li, None, TODAY)
    return {s[0] for s in c.signals}, c.held


def test_a_stamped_old_bill_gives_no_tax_signal_and_says_why():
    sig, held = _signals(_row([2019], stamp_years=[2019]))
    assert "tax_lien" not in sig and ds.TAX_HELD_OLD_BILL in held


def test_without_the_stamp_the_same_row_keeps_its_tax_signal():
    sig, held = _signals(_row([2019]))
    assert "tax_lien" in sig and ds.TAX_HELD_OLD_BILL not in held


def test_a_stamp_that_no_longer_describes_the_row_is_ignored():
    # a newer year went unpaid after the county re-read: the stamp spoke for 2019 only
    assert not ds.tax_old_bill_later_paid(_row([2019, 2024], stamp_years=[2019]), TODAY)
    sig, _ = _signals(_row([2019, 2024], stamp_years=[2019]))
    assert "tax_lien" in sig


def test_the_switch_and_an_inferred_stamp_do_nothing(monkeypatch):
    li = _row([2019], stamp_years=[2019])
    li.raw["tax_old_bill"]["later_years_paid"] = "inferred"       # only a literal True is proof
    assert not ds.tax_old_bill_later_paid(li, TODAY)
    li.raw["tax_old_bill"]["later_years_paid"] = True
    monkeypatch.setattr(ds, "RULE_OLD_BILL_LATER_YEARS_PAID", False)
    assert not ds.tax_old_bill_later_paid(li, TODAY)
