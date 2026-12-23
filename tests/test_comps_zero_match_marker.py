"""A zero-comps-match attempt must leave a real, stable "attempted" marker.

Bug found live 2026-12-18 on the Gaston NC comps sweep: enrich_with_comps() only ever
set li.raw["comps"] when _pick_3_comps() returned a non-empty list (`if comps:
li.raw["comps"] = comps`). A row where every sold-pool candidate is a genuine
non-match (sparse local inventory, not a bug) never got the key written at all.
backfill_comps.py's own candidate gate then checked `raw.get("comps")` -- truthy,
not presence -- so a zero-match row looked identical to a never-attempted row on
every later pass. Its one-time condition_tier write produced a real diff the FIRST
time (so it got patched once), but on every pass after that the diff was empty
(condition_tier unchanged, comps still absent) and the row was silently dropped --
uncounted even as a dedupe_key collision -- while remaining forever in the
"candidates (no raw.comps yet)" pool, permanently occupying --max-rows and blocking
the scan from ever reaching fresh rows further down the board.

Fix: enrich_with_comps() now ALWAYS sets li.raw["comps"] (even to [] on zero
matches), and every reader must check key-PRESENCE ("comps" in raw), not
truthiness. This test proves both halves against the real functions, not a mock
of the fix.
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import backfill_comps as B  # noqa: E402
from foreclosure_scraper import enrichment_comps as ec  # noqa: E402
from foreclosure_scraper.models import Listing, ListingType, PropertyKind  # noqa: E402


def _subject(**kw) -> Listing:
    base = dict(
        source="t", source_url="http://x/subject", listing_type=ListingType.FORECLOSURE_SALE,
        property_kind=PropertyKind.SINGLE_FAMILY, state="NC", county="Gaston",
        living_sqft=1500, bedrooms=3, bathrooms=2,
    )
    base.update(kw)
    return Listing(**base)


def test_enrich_with_comps_marks_a_genuine_zero_match_row(monkeypatch):
    """A sold pool that exists but contains nothing like-for-like (no kind/geo match
    for this subject) must still leave raw["comps"] == [] -- key PRESENT, not absent --
    so the row can be told apart from one that was never processed at all."""
    subj = _subject()

    # Real pool-building replaced with a controlled, non-empty pool that
    # _pick_3_comps() is guaranteed to reject for this subject (wrong kind/zip, no
    # geo match) -- a genuine zero-match outcome, not an empty-pool short-circuit.
    monkeypatch.setattr(ec, "_sold_pool_for_seat", lambda name, state: [
        {"sold_price": 500_000, "sqft": 9000, "kind": "land", "price_per_sqft": 55.5,
         "geo_anchored": False, "city": "Nowhere", "zip_code": "00000",
         "last_sold_date": "2026-01-01"},
    ])
    monkeypatch.setattr(ec, "_rent_pool_for_seat", lambda name, state: [])
    monkeypatch.setattr(ec, "_active_count_for_seat", lambda name, state: 10)

    asyncio.run(ec.enrich_with_comps([subj]))

    assert "comps" in subj.raw, (
        "a zero-match attempt must still write the 'comps' key -- its absence is "
        "exactly the bug that left rows stuck forever in backfill_comps.py's "
        "candidate pool"
    )
    assert subj.raw["comps"] == []


def _row_with_raw(i: int, raw: dict) -> dict:
    return {
        "state": "NC", "county": "Gaston", "parcel_id": f"P{i}", "street_address": f"{i} Main St",
        "zip_code": None, "case_number": None, "source_url": f"http://x/{i}",
        "listing_type": "foreclosure", "city": None, "latitude": None, "longitude": None,
        "property_kind": None, "living_sqft": None, "bedrooms": None, "bathrooms": None,
        "year_built": None, "lot_size_sqft": None, "acreage": None, "market_value": None,
        "tax_value": None, "land_use": None, "description": None,
        "source": "counties_nc.test_gaston", "raw": raw,
    }


def test_candidate_gate_never_reselects_an_attempted_zero_match_row(monkeypatch):
    """The fixed gate checks key-presence: a row already carrying comps=[] (a real,
    completed, zero-match attempt) must be excluded from candidates, same as a row
    with real comps -- only a row that was NEVER processed (no "comps" key at all)
    is a genuine candidate."""
    rows = [
        _row_with_raw(1, {"comps": []}),                       # attempted, no match -> skip
        _row_with_raw(2, {"comps": [{"address": "1 Main St"}]}),  # has real comps -> skip
        _row_with_raw(3, {}),                                   # never attempted -> candidate
    ]
    monkeypatch.setattr(B, "iter_board_rows_with_detail", lambda path, keys: iter(rows))

    captured = {}

    async def fake_enrich(candidates):
        captured["candidates"] = list(candidates)
        return {"backfilled": 0}

    monkeypatch.setattr(B, "enrich_with_comps", fake_enrich)
    monkeypatch.setattr(sys, "argv", ["backfill_comps.py", "--dry-run", "--max-rows", "10"])
    B.main()

    kept_sources = {li.source_url for li in captured["candidates"]}
    assert kept_sources == {"http://x/3"}
