"""A county balance on a merged state lien row is property tax (2026-12-30). Invented data."""
from datetime import date

from foreclosure_scraper.enrichment_tax_owed import enrich_tax_owed, property_tax_balance
from foreclosure_scraper.models import Listing, ListingType
from foreclosure_scraper.verification.verifiers._tax_common import other_lien_listing

DEW = "counties_sc.sc_dew_lien_registry"
T = date(2026, 12, 30)


def _li(**blocks):
    return Listing(source=DEW, source_url="https://x/y", state="SC", county="Colleton",
                   listing_type=ListingType.TAX_LIEN, parcel_id="111-00-00-001.000", judgment_amount=178.0,
                   raw={"tax_owed": {"balance": 178.0, "kind": "delinquent_tax", "source": DEW,
                                     "basis": "own_record"}, **blocks})


def test_the_county_block_balance_is_stamped_under_the_county_s_name():
    li = _li(qpaybill_roll={"balance_owed": 900.0, "identification_no": "111-00-00-001.000", "county": "Colleton", "years_unpaid": ["2024", "2025"]})
    assert other_lien_listing(li) and property_tax_balance(li.raw, li.source) is None
    enrich_tax_owed([li], T)
    to = li.raw["tax_owed"]
    assert to["balance"] == 900.0 and to["source"] == "counties_sc.qpaybill_delinquent_roll"
    assert property_tax_balance(li.raw, li.source) == 900.0
    assert other_lien_listing(li)      # the row is still a lien listing: its lien amount stays debt


def test_no_county_amount_leaves_the_lien_s_balance_out_of_property_tax():
    li = _li(also_seen_in=[{"source": "counties_sc.qpaybill_delinquent_roll", "url": "u"}])
    enrich_tax_owed([li], T)
    assert property_tax_balance(li.raw, li.source) is None and other_lien_listing(li)
