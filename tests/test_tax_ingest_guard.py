"""The ingest guard: a current-cycle bill before its due date is not a delinquency."""
from __future__ import annotations

from datetime import date

import pytest

from foreclosure_scraper import tax_calendar as cal
from foreclosure_scraper import tax_ingest_guard as g

DEC = date(2026, 12, 22)


def row(**kw):
    base = {"source": "counties_sc.greenwood_corebtpay_delinquent_tax", "listing_type": "tax_lien",
            "state": "SC", "county": "Greenwood", "parcel_id": "6867519299000",
            "raw": {"greenwood_corebtpay_delinquent_tax": {"years": [2026]},
                    "tax_owed": {"year": 2026, "balance": 100.0}}}
    base.update(kw)
    return base


def test_the_due_dates_come_from_the_one_calendar_table():
    assert cal.delinquent_after(2026, "SC") == date(2027, 1, 16)     # due January 15
    assert cal.delinquent_after(2026, "NC") == date(2027, 1, 6)      # payable at par through January 5
    assert set(cal.STATE_RULES) >= {"NC", "SC"}


def test_a_current_cycle_only_bill_is_withheld_until_the_day_after_it_is_due():
    assert g.verdict(row(), DEC) == "not_yet_due"
    assert g.verdict(row(), date(2027, 1, 15)) == "not_yet_due"      # the due date itself is on time
    assert g.verdict(row(), date(2027, 1, 16)) == "late"             # comes back by itself
    assert g.first_late_day(row()) == date(2027, 1, 16)
    nc = row(state="NC", county="Wake", source="counties_nc.x_delinquent_tax",
             raw={"tax_owed": {"year": 2026}})
    assert g.verdict(nc, date(2027, 1, 5)) == "not_yet_due" and g.verdict(nc, date(2027, 1, 6)) == "late"


@pytest.mark.parametrize("r, want", [
    (row(raw={"greenwood_corebtpay_delinquent_tax": {"years": [2025, 2026]}}), "late"),   # a prior year owes
    (row(raw={"tax_owed": {"year": 2025}}), "late"),
    (row(raw={}), "no_year"),                                        # unknown is never withheld
    (row(listing_type="foreclosure_sale"), "not_tax"),
    (row(source="counties_sc.sc_dew_lien_registry", raw={"tax_owed": {"year": 2026}}), "other_lien"),
])
def test_rows_that_are_kept(r, want):
    assert g.verdict(r, DEC) == want


def test_greenville_layer_rows_are_judged_by_the_account_numbers_year():
    gv = {"source": "counties_generic.arcgis_distress.greenville_unpaid_tax_parcels", "listing_type": "tax_lien",
          "state": "SC", "county": "Greenville",
          "raw": {"arcgis_distress": {"layer": "greenville_unpaid_tax_parcels", "ACCTNO": "202600028178377001"}}}
    assert g.unpaid_years(gv) == [2026] and g.verdict(gv, DEC) == "not_yet_due"
    old = {**gv, "raw": {"arcgis_distress": {"ACCTNO": "202500028178377001"}}}
    assert g.verdict(old, DEC) == "late"


def test_withhold_keeps_everything_else_counts_by_source_and_can_be_switched_off(monkeypatch):
    rows = [row(), row(), row(raw={}), row(raw={"tax_owed": {"year": 2024}}), {"listing_type": "probate_notice"}]
    kept, info = g.withhold(rows, DEC)
    assert len(kept) == 3
    assert info["withheld"] == {"counties_sc.greenwood_corebtpay_delinquent_tax": 2}
    assert info["no_year"] == {"counties_sc.greenwood_corebtpay_delinquent_tax": 1}
    monkeypatch.setenv("TAX_INGEST_GUARD", "0")
    assert len(g.withhold(rows, DEC)[0]) == 5


def test_a_row_the_guard_cannot_read_is_kept(monkeypatch):
    monkeypatch.setattr(g, "verdict", lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("boom")))
    assert len(g.withhold([row()], DEC)[0]) == 1


def test_it_takes_listing_objects_too():
    from foreclosure_scraper.models import Listing
    li = Listing.model_validate({**row(), "source_url": "https://x/1"})
    assert g.verdict(li, DEC) == "not_yet_due"
