"""A never-queried row whose owner is due a refresh and that already has a market value must
still be looked up (or stamped), not returned untouched: untouched, the board-wide backfill
loaded it again on every pass (VM3, 2026-12-21)."""
import asyncio
from datetime import datetime

from foreclosure_scraper import enrichment_gis_attrs as g
from foreclosure_scraper import owner_freshness, parcel_cache
from foreclosure_scraper.models import Listing, ListingType, PropertyKind


def _li(queried=False):
    now = datetime.utcnow()
    li = Listing(source="s", source_url="https://x/1", listing_type=ListingType.TAX_SALE,
                 property_kind=PropertyKind.UNKNOWN, state="NC", county="Wake",
                 parcel_id="0123456789", owner_name="DOE JOHN", market_value=150000,
                 first_seen=now, last_seen=now, raw={})
    if queried:
        li.raw["gis"] = {"queried": True}
    return li


def _setup(monkeypatch):
    assert "Wake" not in g.NC_GIS                      # no live layer: no network in this test
    monkeypatch.setattr(owner_freshness, "is_owner_refreshable", lambda _li: True)
    monkeypatch.setattr(parcel_cache, "lookup", lambda *_a, **_k: None)   # a cache miss


def test_never_queried_row_is_not_returned_untouched(monkeypatch):
    _setup(monkeypatch)
    li = _li()
    stats = asyncio.run(g.enrich_gis_attrs([li]))
    assert (li.raw.get("gis") or {}).get("queried") is True
    assert stats.get("no_live_layer") == 1


def test_already_queried_row_still_skips_the_paid_recheck(monkeypatch):
    _setup(monkeypatch)
    li = _li(queried=True)
    stats = asyncio.run(g.enrich_gis_attrs([li]))
    assert stats.get("no_live_layer", 0) == 0 and stats["queried"] == 0
    assert li.raw["gis"] == {"queried": True}
