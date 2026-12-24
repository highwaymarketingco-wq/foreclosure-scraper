"""Owner decision 2026-12-24: 'lien' in a source name does not make it a tax source, and a balance
carried forward with no block is kept on a non-tax source only while the row still states it."""
from __future__ import annotations

from datetime import datetime

import pytest

from foreclosure_scraper import enrichment_tax_owed as E
from foreclosure_scraper.enrichment_tax_owed import enrich_tax_owed
from foreclosure_scraper.models import Listing, ListingType, PropertyKind


@pytest.fixture(autouse=True)
def _no_binding_pass(monkeypatch):
    # pass 0 (tax_binding) judges whose record a block is; these tests are about passes B and C
    monkeypatch.setenv("FORECLOSURE_TAX_BINDING", "0")


def _li(source, raw=None, parcel=None, county="Carteret", state="NC", lt=ListingType.TAX_LIEN, **kw):
    now = datetime.utcnow()
    return Listing(source=source, source_url="https://x/1", listing_type=lt, property_kind=PropertyKind.UNKNOWN,
                   county=county, state=state, parcel_id=parcel, first_seen=now, last_seen=now, raw=raw or {}, **kw)


def _carried(bal=198.73, **extra):
    return {"tax_owed": {"balance": bal, "kind": "delinquent_tax", "year": 2025, "basis": "own_record"}, **extra}


def test_lien_in_a_source_name_is_not_a_tax_source():
    assert not E.is_tax_source("national.liensnc") and not E.is_tax_source("counties_sc.sc_dew_lien_registry")
    assert E.is_tax_source("counties_nc.nc_tax_lien_ads") and E.is_tax_source("counties_sc.oconee_forfeited_land")
    assert E.is_tax_source("counties_sc.spartanburg_flc") and E.is_tax_source("counties_nc.cumberland_delinquent_tax")


def test_registry_row_non_tax_block_is_no_longer_read_as_tax():
    li = _li("national.liensnc", raw={"permit": {"balance": 5000.0}})
    assert enrich_tax_owed([li])["stamped"] == 0 and "tax_owed" not in li.raw


def test_tax_named_block_on_a_registry_row_is_still_read():
    li = _li("national.liensnc", raw={"rutherford_tax": {"amount_owed": 12.19}})
    enrich_tax_owed([li])
    assert li.raw["tax_owed"]["balance"] == 12.19


def test_unbacked_carried_balance_leaves_a_non_tax_source_row():
    li = _li("national.liensnc", raw=_carried(tax_aging_high=True, amount_owed={"value": 198.73, "source": "tax_owed"}))
    stats = enrich_tax_owed([li])
    assert stats["unbacked_carried_dropped"] == 1 and stats["stamped"] == 0
    assert "tax_owed" not in li.raw and "tax_aging_high" not in li.raw and "amount_owed" not in li.raw
    note = li.raw[E.UNBACKED_NOTE]
    assert note["removed_balance"] == 198.73 and note["removed_year"] == 2025
    assert not set(note) & set(E._GENERIC_KEYS)           # nothing pass B would read back as an amount
    assert enrich_tax_owed([li])["stamped"] == 0 and "tax_owed" not in li.raw    # and it stays off


def test_carried_balance_stays_on_a_tax_source_row():
    li = _li("counties_nc.nc_tax_lien_ads", raw=_carried())
    assert enrich_tax_owed([li])["stamped"] == 1 and li.raw["tax_owed"]["balance"] == 198.73


def test_carried_balance_kept_when_a_block_states_it():
    ad = _li("counties_nc.nc_heir_estate_parcels", raw=_carried(310.5, nc_tax_lien_ad={"amount": "310.50"}),
             lt=ListingType.ESTATE_LEAD)
    scr = _li("counties_sc.spartanburg_vacant", raw=_carried(77.0, webtaxpay_screen={"matured_due": 77.0}),
              lt=ListingType.UNKNOWN, county="Spartanburg", state="SC")
    near = _li("national.liensnc", raw=_carried(12.19, some_roll={"total_due": 12.190000001}))
    assert enrich_tax_owed([ad, scr, near])["stamped"] == 3
    assert ad.raw["tax_owed"]["balance"] == 310.5 and scr.raw["tax_owed"]["balance"] == 77.0


def test_judgment_amount_backs_it_only_with_a_tax_source_behind_the_row():
    seen = {"also_seen_in": [{"source": "counties_nc.multi_year_delinquent_tax"}]}
    yes = _li("counties_nc.buncombe_elderly", raw=_carried(4462.57, **seen), lt=ListingType.ELDERLY_DISABLED,
              judgment_amount=4462.57)
    no_src = _li("counties_nc.buncombe_elderly", raw=_carried(4462.57, also_seen_in=[{"source": "national.distressed"}]),
                 lt=ListingType.ELDERLY_DISABLED, judgment_amount=4462.57)
    other_amt = _li("counties_nc.buncombe_elderly", raw=_carried(679.65, **seen), lt=ListingType.ELDERLY_DISABLED,
                    judgment_amount=4371.06)
    stats = enrich_tax_owed([yes, no_src, other_amt])
    assert "tax_owed" in yes.raw and "tax_owed" not in no_src.raw and "tax_owed" not in other_amt.raw
    assert stats["unbacked_carried_dropped"] == 2


def test_a_computed_echo_of_the_balance_does_not_back_it():
    li = _li("counties_nc.lincoln_vacant", raw=_carried(522.92, amount_owed={"value": 522.92, "amount_owed": 522.92}),
             lt=ListingType.UNKNOWN, county="Lincoln")
    enrich_tax_owed([li])
    assert "tax_owed" not in li.raw


def test_only_a_tax_block_backs_a_carried_balance():
    roll = _li("counties_sc.sc_dew_lien_registry", raw=_carried(829.75, qpaybill_roll={"balance_owed": 829.75}),
               county="Spartanburg", state="SC")
    court = _li("counties_sc.sc_dew_lien_registry", raw=_carried(640.0, court_judgment={"amount_owed": 640.0}),
                county="Spartanburg", state="SC")
    enrich_tax_owed([roll, court])
    assert roll.raw["tax_owed"]["balance"] == 829.75 and "tax_owed" not in court.raw


def test_a_balance_another_enricher_filled_from_the_county_is_kept():
    q = _li("counties_sc.spartanburg_lis_pendens", county="Spartanburg", state="SC", lt=ListingType.LIS_PENDENS,
            raw={"tax_owed": {"balance": 410.0, "kind": "delinquent_tax", "source": "qpaybill:spartanburgcountytax",
                              "basis": "own_record", "years": [2024, 2025]}})
    g = _li("counties_sc.greenville_mie_adverts", county="Greenville", state="SC", lt=ListingType.FORECLOSURE_SALE,
            raw=_carried(912.4, greenville_tax_history={"bills": [{"year": 2024, "due": 912.4}]}))
    r = _li("counties_sc.spartanburg_vacant", county="Spartanburg", state="SC", lt=ListingType.UNKNOWN,
            raw=_carried(224.25, qpaybill_roll={"balance_owed": 369.44}))
    for _ in range(2):                                    # and it survives a second run
        assert enrich_tax_owed([q, g, r])["unbacked_carried_dropped"] == 0
    assert q.raw["tax_owed"]["balance"] == 410.0 and q.raw["tax_owed"]["source"].startswith("qpaybill:")
    assert g.raw["tax_owed"]["balance"] == 912.4 and r.raw["tax_owed"]["balance"] == 224.25


def test_pass_a_sources_and_unpaid_bill_layers_are_tax_sources():
    for sub in E._SOURCES:
        assert E.is_tax_source("counties_x." + sub)
    assert E.is_tax_source("counties_generic.arcgis_distress.buncombe_unpaid_bills_2024")
    assert not E.is_tax_source("counties_nc.buncombe_elderly") and not E.is_tax_source("counties_nc.lincoln_vacant")


def test_a_tax_source_row_with_a_zero_balance_is_left_as_it_was():
    li = _li("counties_nc.cumberland_delinquent_tax", raw={"tax_owed": {"balance": "0.00", "basis": "own_record"}})
    assert enrich_tax_owed([li])["unbacked_carried_dropped"] == 0 and li.raw["tax_owed"]["balance"] == "0.00"
