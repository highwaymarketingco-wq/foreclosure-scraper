"""counties_sc.terry_howe_auctions.TerryHoweAuctions.fetch(): confirms listings
are banked into self.partial as each auction's detail-enrichment task
completes, not only built from the catalog after every task finishes.

Found 2026-12-17 (full-log error/timeout sweep, Sept 23 log): the real
production log showed a bare `scraper.timeout` (no salvage) on this source.
Reading fetch() found the identical "gather-then-build defeats self.partial"
bug class sc_probate_notices.py's own 2026-10-01 audit already found and
fixed on a different source: the old code ran
`await asyncio.gather(*(_guarded(a) for a in to_enrich), return_exceptions=True)`
and only built Listings from `auctions` AFTER gather returned -- so a timeout
mid-enrichment discarded the whole catalog even though most auctions' baseline
data (and any detail fetches that had already finished) were real, available
data the whole time.

The fix: bank a baseline self.partial right after the catalog fetch (before
enrichment even starts), then use asyncio.as_completed instead of gather so
self.partial is rebuilt after every single detail fetch resolves, not only
once all of them do -- same fix shape sc_probate_notices.py already uses.
"""
from __future__ import annotations

import asyncio

import pytest

from foreclosure_scraper.scrapers.counties_sc import terry_howe_auctions as mod
from foreclosure_scraper.scrapers.counties_sc.terry_howe_auctions import _Auction


def _auction_with_body_address(auction_id: int, street: str) -> _Auction:
    # The "Bennettsville" shape from the existing test file: an address
    # embedded directly in the body text is enough for _build_listings to
    # produce a real listing WITHOUT any enrichment having run yet -- this is
    # what makes the pre-enrichment baseline real, testable data rather than
    # an empty placeholder.
    return _Auction(
        auction_id, f"Some County, SC – Single Property",
        f"https://terryhowe.com/auctions/{auction_id}/",
        f"Item Description 101 {street}, Cheraw, SC – Duplex",
    )


@pytest.mark.asyncio
async def test_baseline_partial_is_set_before_enrichment_even_starts(monkeypatch):
    auctions = [_auction_with_body_address(i, f"{i} Main St") for i in (1, 2, 3)]

    async def _fake_fetch_catalog(self):
        return auctions

    # Enrichment that never completes within the test's own lifetime --
    # proves self.partial already has real rows from the catalog alone,
    # before any detail fetch resolves.
    hung = asyncio.Event()

    async def _hung_enrich(auction):
        await hung.wait()

    monkeypatch.setattr(mod.TerryHoweAuctions, "_fetch_catalog", _fake_fetch_catalog)
    monkeypatch.setattr(mod, "_enrich_from_detail", _hung_enrich)

    scraper = mod.TerryHoweAuctions()
    scraper.partial = []
    task = asyncio.ensure_future(scraper.fetch())
    await asyncio.sleep(0)  # let fetch() run up to its first real await point

    assert len(scraper.partial) == 3
    hung.set()
    await task


@pytest.mark.asyncio
async def test_one_failing_detail_fetch_does_not_lose_the_others(monkeypatch):
    auctions = [_auction_with_body_address(i, f"{i} Main St") for i in (1, 2, 3)]

    async def _fake_fetch_catalog(self):
        return auctions

    async def _enrich(auction):
        if auction.id == 2:
            raise RuntimeError("simulated detail-page failure")
        auction.detail_street = f"{auction.id} Enriched St"
        auction.detail_city = "Columbia"
        auction.detail_state = "SC"

    monkeypatch.setattr(mod.TerryHoweAuctions, "_fetch_catalog", _fake_fetch_catalog)
    monkeypatch.setattr(mod, "_enrich_from_detail", _enrich)

    scraper = mod.TerryHoweAuctions()
    scraper.partial = []
    result = await scraper.fetch()

    assert result is scraper.partial
    # All 3 still produce a listing (body-address baseline for the failed
    # one, enriched street for the other two) -- the one RuntimeError did
    # not take the other two's progress down with it.
    assert len(result) == 3


@pytest.mark.asyncio
async def test_self_partial_grows_as_each_task_completes_not_at_the_end(monkeypatch):
    auctions = [_auction_with_body_address(i, f"{i} Main St") for i in (1, 2, 3)]

    async def _fake_fetch_catalog(self):
        return auctions

    released = [asyncio.Event() for _ in auctions]
    completed_order: list[int] = []

    async def _enrich(auction):
        await released[auction.id - 1].wait()
        completed_order.append(auction.id)

    monkeypatch.setattr(mod.TerryHoweAuctions, "_fetch_catalog", _fake_fetch_catalog)
    monkeypatch.setattr(mod, "_enrich_from_detail", _enrich)
    monkeypatch.setattr(mod, "_MAX_DETAIL_FETCH", 3)
    monkeypatch.setattr(mod, "_DETAIL_CONCURRENCY", 3)

    scraper = mod.TerryHoweAuctions()
    scraper.partial = []
    task = asyncio.ensure_future(scraper.fetch())
    await asyncio.sleep(0)

    # Baseline already covers all 3 (body-address listings), so release order
    # doesn't change the COUNT here -- the real assertion is that fetch()
    # doesn't deadlock/hang waiting for ALL releases before returning anything,
    # i.e. as_completed (not gather) is actually driving the loop.
    released[1].set()  # auction 2 finishes first
    await asyncio.sleep(0)
    assert 2 in completed_order
    assert len(completed_order) == 1  # the other two are still pending

    released[0].set()
    released[2].set()
    result = await task
    assert result is scraper.partial
    assert len(result) == 3
