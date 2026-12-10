"""SOS dissolution enrichment — circuit-breaker + status tagging.

The breaker is the reliability fix for the Cloudflare hang that ground a run for
4.5h: once SOS starts failing, the whole step must bail in a few calls.
"""
from __future__ import annotations

import asyncio

from foreclosure_scraper import enrichment_sos_dissolution as sos
from foreclosure_scraper.models import Listing, ListingType


def _biz(i: int) -> Listing:
    return Listing(source="x", source_url="u", listing_type=ListingType.FORECLOSURE_SALE,
                   state="NC", county="Gaston", defendant=f"Acme Holdings {i} LLC")


def test_circuit_breaker_stops_after_consecutive_failures(monkeypatch):
    monkeypatch.setattr(sos, "_SOS_BREAKER_FAILS", 5)
    calls = {"n": 0}

    async def fake_lookup(name, cache):
        calls["n"] += 1
        return None  # simulate SOS blocking every request

    monkeypatch.setattr(sos, "_lookup_nc_sos", fake_lookup)
    listings = [_biz(i) for i in range(50)]
    asyncio.run(sos.enrich_with_sos_dissolution(listings, max_check=50))
    # Breaker trips at 5 consecutive fails; with concurrency 2 a few in-flight
    # calls may land, but it must be far below the 50 targets — never grind all.
    assert calls["n"] <= 10, f"breaker did not trip: {calls['n']} calls"


def test_successful_lookup_tags_dissolved(monkeypatch):
    async def fake_lookup(name, cache):
        return {"checked": True, "status": "admin_dissolved"}

    monkeypatch.setattr(sos, "_lookup_nc_sos", fake_lookup)
    li = _biz(1)
    asyncio.run(sos.enrich_with_sos_dissolution([li], max_check=5))
    assert li.raw.get("sos_status", {}).get("status") == "admin_dissolved"


def test_successful_lookup_also_tags_sos_dissolution(monkeypatch):
    """Regression for the 2026-10-02 key-mismatch found investigating why the
    sos_dissolution board column sat at 0/148 counties: this enrichment only
    ever wrote `sos_status`, while web_artifact.py's RAW_KEEP and every
    downstream coverage counter (comprehensive_audit.py, merge_title_search.py)
    read `sos_dissolution` instead -- so a real hit was invisible to every
    count. Both keys must carry the same info dict now."""
    async def fake_lookup(name, cache):
        return {"checked": True, "status": "dissolved"}

    monkeypatch.setattr(sos, "_lookup_nc_sos", fake_lookup)
    li = _biz(1)
    asyncio.run(sos.enrich_with_sos_dissolution([li], max_check=5))
    assert li.raw.get("sos_dissolution") == li.raw.get("sos_status")
    assert li.raw["sos_dissolution"]["status"] == "dissolved"


def test_active_status_not_tagged_as_a_positive_hit_but_is_screened(monkeypatch):
    """Found 2026-10-16 (gap-sweep wave 3): an "active" result wrote nothing at all,
    so gap_matrix.py's checked_columns() could never see the row was screened --
    the same anti-pattern already fixed for code_enforcement. Unlike that fix, the
    negative result goes to a SEPARATE key (sos_screen), not sos_dissolution itself,
    because sos_dissolution has no SCORER_GATES gate: owner_columns()'s bare presence
    check on that key is what decides the POSITIVE hit too, so reusing it for a
    negative result would wrongly mark a clean (not dissolved) entity as dissolved."""
    async def fake_lookup(name, cache):
        return {"checked": True, "status": "active"}

    monkeypatch.setattr(sos, "_lookup_nc_sos", fake_lookup)
    li = _biz(1)
    asyncio.run(sos.enrich_with_sos_dissolution([li], max_check=5))
    assert "sos_status" not in (li.raw or {})
    assert "sos_dissolution" not in (li.raw or {})
    assert li.raw["sos_screen"]["status"] == "active"
    assert li.raw["sos_screen"]["checked"] is True
    assert li.raw["sos_screen"]["checked_at"]


def test_unknown_status_is_also_screened_not_silently_dropped(monkeypatch):
    async def fake_lookup(name, cache):
        return {"checked": True, "status": "unknown"}

    monkeypatch.setattr(sos, "_lookup_nc_sos", fake_lookup)
    li = _biz(1)
    asyncio.run(sos.enrich_with_sos_dissolution([li], max_check=5))
    assert "sos_dissolution" not in (li.raw or {})
    assert li.raw["sos_screen"]["status"] == "unknown"


def test_a_dissolved_hit_does_not_also_write_the_neutral_screen_key(monkeypatch):
    async def fake_lookup(name, cache):
        return {"checked": True, "status": "dissolved"}

    monkeypatch.setattr(sos, "_lookup_nc_sos", fake_lookup)
    li = _biz(1)
    asyncio.run(sos.enrich_with_sos_dissolution([li], max_check=5))
    assert li.raw["sos_dissolution"]["status"] == "dissolved"
    assert "sos_screen" not in li.raw


def test_non_business_defendants_skipped(monkeypatch):
    called = {"n": 0}

    async def fake_lookup(name, cache):
        called["n"] += 1
        return None

    monkeypatch.setattr(sos, "_lookup_nc_sos", fake_lookup)
    li = Listing(source="x", source_url="u", listing_type=ListingType.FORECLOSURE_SALE,
                 state="NC", county="Gaston", defendant="John Q. Smith")
    asyncio.run(sos.enrich_with_sos_dissolution([li], max_check=5))
    assert called["n"] == 0  # individual person, not an entity


def test_is_business_no_substring_false_positives():
    """Regression for the bug found live 2026-10-02: the old _is_business()
    was a bare `any(marker in name.lower() for marker in MARKERS)` substring
    scan, so "inc" and "lp" (unanchored) matched ordinary surnames/given
    names -- "Vincent", "Lincoln", "Prince", "Alphonso", "Randolph",
    "Delphine" all contain one of those substrings. A live board audit
    (docs/listings.json) found 7,552 defendant/owner_name row occurrences
    (2,065 unique names) misclassified this way. _is_business() now defers
    to name_normalize.is_entity(), the word-boundary-safe token check this
    codebase already uses for the same question everywhere else."""
    not_businesses = [
        "Vincent, James", "John Vincent", "Lincoln, Mary", "Mary Lincoln",
        "St Vincent de Paul", "Randolph, Carter", "Alphonso Gaines",
        "Delphine Walton", "Prince, Keisha", "Anderson Myron Vincent",
    ]
    for name in not_businesses:
        assert sos._is_business(name) is False, f"{name!r} is a person, not a business"

    real_businesses = [
        "Smith LLC", "Jones Inc", "Principal Investments LLC", "Marcos Inc",
        "Smith Corp", "ABC Co", "Acme Holdings LLC",
    ]
    for name in real_businesses:
        assert sos._is_business(name) is True, f"{name!r} should still read as a business"


def _biz_with_sos_agent(i: int, status: str, resolved_for: str = None) -> Listing:
    defendant = f"Acme Holdings {i} LLC"
    return Listing(source="x", source_url="u", listing_type=ListingType.FORECLOSURE_SALE,
                   state="NC", county="Gaston", defendant=defendant,
                   raw={"sos_agent": {"status": status,
                                      "resolved_for_entity": resolved_for or defendant}})


def test_sos_agent_dissolved_status_is_reused_with_no_network_call(monkeypatch):
    """2026-12-10, found via the low-yield-families Workflow: enrichment_sos_agent.py
    already parses a 'status:' field off the same sosnc.gov profile page, but
    enrich_with_sos_dissolution() always re-fetched live anyway. A matching,
    freshly-resolved sos_agent profile should resolve the row for free."""
    called = {"n": 0}

    async def fake_lookup(name, cache):
        called["n"] += 1
        return {"checked": True, "status": "active"}  # would be wrong if ever called

    monkeypatch.setattr(sos, "_lookup_nc_sos", fake_lookup)
    li = _biz_with_sos_agent(1, "Dissolved")
    asyncio.run(sos.enrich_with_sos_dissolution([li], max_check=5))
    assert called["n"] == 0, "should resolve from sos_agent, never hit the network"
    assert li.raw["sos_dissolution"]["status"] == "dissolved"
    assert li.raw["sos_status"] == li.raw["sos_dissolution"]


def test_sos_agent_admin_dissolved_text_variant_maps_correctly(monkeypatch):
    async def fake_lookup(name, cache):
        raise AssertionError("must not call the network")

    monkeypatch.setattr(sos, "_lookup_nc_sos", fake_lookup)
    li = _biz_with_sos_agent(1, "Admin. Dissolved")
    asyncio.run(sos.enrich_with_sos_dissolution([li], max_check=5))
    assert li.raw["sos_dissolution"]["status"] == "admin_dissolved"


def test_sos_agent_active_status_is_reused_as_a_screen_not_a_hit(monkeypatch):
    async def fake_lookup(name, cache):
        raise AssertionError("must not call the network")

    monkeypatch.setattr(sos, "_lookup_nc_sos", fake_lookup)
    li = _biz_with_sos_agent(1, "Current - Active")
    asyncio.run(sos.enrich_with_sos_dissolution([li], max_check=5))
    assert "sos_dissolution" not in li.raw
    assert li.raw["sos_screen"]["status"] == "active"


def test_sos_agent_resolved_for_a_different_entity_is_not_reused(monkeypatch):
    """Freshness guard: enrichment_sos_agent.py never re-resolves a stored profile even
    after owner_name/defendant changes (its own docstring: >=50.6% of a live sample no
    longer matched). A mismatched resolved_for_entity must fall through to a live fetch,
    exactly like a row with no sos_agent at all."""
    called = {"n": 0}

    async def fake_lookup(name, cache):
        called["n"] += 1
        return {"checked": True, "status": "dissolved"}

    monkeypatch.setattr(sos, "_lookup_nc_sos", fake_lookup)
    li = _biz_with_sos_agent(1, "Dissolved", resolved_for="Some Other Entity LLC")
    asyncio.run(sos.enrich_with_sos_dissolution([li], max_check=5))
    assert called["n"] == 1, "a stale/mismatched sos_agent profile must not be reused"
    assert li.raw["sos_dissolution"]["status"] == "dissolved"


def test_sos_agent_reuse_does_not_count_against_max_check(monkeypatch):
    """Free resolutions must not consume the live-fetch budget -- a row needing a real
    fetch should still get one even when max_check is smaller than the total batch."""
    called = {"names": []}

    async def fake_lookup(name, cache):
        called["names"].append(name)
        return {"checked": True, "status": "active"}

    monkeypatch.setattr(sos, "_lookup_nc_sos", fake_lookup)
    free_li = _biz_with_sos_agent(1, "Dissolved")
    live_li = _biz(2)
    asyncio.run(sos.enrich_with_sos_dissolution([free_li, live_li], max_check=1))
    assert called["names"] == [live_li.defendant]
    assert free_li.raw["sos_dissolution"]["status"] == "dissolved"


def test_sos_agent_with_no_status_field_falls_through_to_live_fetch(monkeypatch):
    called = {"n": 0}

    async def fake_lookup(name, cache):
        called["n"] += 1
        return {"checked": True, "status": "active"}

    monkeypatch.setattr(sos, "_lookup_nc_sos", fake_lookup)
    li = Listing(source="x", source_url="u", listing_type=ListingType.FORECLOSURE_SALE,
                 state="NC", county="Gaston", defendant="Acme Holdings 1 LLC",
                 raw={"sos_agent": {"resolved_for_entity": "Acme Holdings 1 LLC"}})
    asyncio.run(sos.enrich_with_sos_dissolution([li], max_check=5))
    assert called["n"] == 1
