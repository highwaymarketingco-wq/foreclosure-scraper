"""The Anderson ACPASS lookup returns the parcel's last deed sale price. It must never be
stored as the row's opening_bid (2026-12-23)."""
import asyncio

from foreclosure_scraper import enrichment_acpass as ac
from foreclosure_scraper.models import Listing, ListingType


def test_sale_price_stays_in_the_raw_block_only(monkeypatch):
    async def fake_search(name):
        return [{"parcel_id": "123-00-01-001", "street_address": "5 OAK ST", "market_value": 90000,
                 "sale_price": 1, "detail_url": "x"}]
    monkeypatch.setattr(ac, "search_anderson_owner", fake_search)
    monkeypatch.setattr(ac, "_get_credentials", lambda: ("u", "p"))
    li = Listing(source="counties_sc.sc_public_index_lis_pendens", source_url="https://x.example/1",
                 listing_type=ListingType.LIS_PENDENS, state="SC", county="Anderson",
                 defendant="DOE JOHN", raw={})
    stats = asyncio.run(ac.enrich([li]))
    assert stats["resolved"] == 1
    assert li.parcel_id == "123-00-01-001"
    assert li.opening_bid is None
    assert li.raw["acpass_resolved"]["sale_price"] == 1
