"""Richland County SC parcel_cache market_value vs tax_value gap -> raw['rollback_exposure'].

WHY THIS EXISTS (foreclosure-scraper /loop, 2026-12-09). Richland SC was "sourced-not-built"
for rollback_exposure. parcel_cache.py's PARCEL_LAYERS["Richland"] already bulk-caches this
county's Fairfield/Kershaw/Richland AGOL parcel layer (184,916 rows, weekly-refreshed SQLite
cache, live-confirmed 2026-12-09 at 3.4 days old / not stale) for owner/address/value --
including market_value (Total_Mkt_Val) and tax_value (Taxable_Value). The layer carries no
field literally named "deferred"/"rollback" (unlike Greenville's ROLLBK field, see
enrichment_greenville_rollback_exposure.py), so this module follows Watauga's inference shape
instead (see enrichment_watauga_rollback_exposure.py): under SC Code 12-43-220(d)(4) the
routine reason taxable < market on a SC parcel is a present-use (agricultural/forestry)
deferral. Deferred value = market_value - tax_value. Rows where the gap is <= MIN_GAP are
ignored as rounding/noise.

ESTIMATE IS A FLOOR: only the deferral (value gap) is known; rollback tax (the 3 prior years
plus current, SC Code 12-43-220(d)(4)) is not computed here, since this module has no
per-parcel tax-rate figure, only the cached market/tax values.

PURE, NO NETWORK: parcel_cache.lookup() is a local SQLite read against the already
weekly-refreshed cache (parcel_cache.py's own refresh job populates it) -- never a new live
fetch owned by this module, unlike Watauga's direct ArcGIS query. A cache miss is NOT marked
done, so a row stays eligible for a later backfill run once that parcel is actually cached.

IDEMPOTENT MARKER (Watauga's SRC_KEY pattern, NOT Greenville's positive-only): every row with
a RESOLVED cache lookup (hit, whether gap-positive or gap-negative) gets
raw[SRC_KEY] = {checked_at, matched}, so negatives are not re-processed.

Gate off with FORECLOSURE_RICHLAND_ROLLBACK=0.
"""
from __future__ import annotations

import os
from datetime import datetime, timezone
from typing import Any, Iterable, Optional

import structlog

from . import parcel_cache
from .models import Listing

log = structlog.get_logger()

SLUG = "enrichment_richland_rollback_exposure"
SRC_KEY = "richland_rollback_checked"
STATE, COUNTY = "SC", "Richland"
#: SC Code 12-43-220(d)(4) -- see enrichment_rollback_deferral.py's module docstring.
ROLLBACK_YEARS_SC = 3
MIN_GAP = 1000

ENABLED = os.environ.get("FORECLOSURE_RICHLAND_ROLLBACK") != "0"


def _positive(v: Any) -> Optional[float]:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f > 0 else None


def build_rollback_block(cached: dict) -> Optional[dict]:
    """Pure: the raw['rollback_exposure'] record from one parcel_cache row's market/tax gap,
    or None when there's no positive gap -- never invented."""
    market = _positive(cached.get("market_value"))
    taxed = _positive(cached.get("tax_value"))
    if market is None or taxed is None:
        return None
    gap = market - taxed
    if gap <= MIN_GAP:
        return None
    return {
        "deferred_value": round(gap, 2),
        "basis": "appraised_minus_taxable_gap", "county": COUNTY, "state": STATE,
        "source": "Fairfield/Kershaw/Richland AGOL parcel layer via parcel_cache "
                   "(Total_Mkt_Val - Taxable_Value)",
        "source_key": SLUG, "rollback_years": ROLLBACK_YEARS_SC,
        "estimate_is_floor": True, "match_method": "parcel_id",
        "market_value": market, "taxable_value": taxed,
    }


def _is_richland_sc(li: Listing) -> bool:
    return (li.state or "").strip().upper() == STATE and \
        (li.county or "").replace(" County", "").strip().lower() == COUNTY.lower()


def _already_done(raw: Any) -> bool:
    """Marks every row with a RESOLVED cache lookup (positive or negative), like
    enrichment_watauga_rollback_exposure -- but never a cache miss (see module docstring)."""
    return isinstance(raw, dict) and isinstance(raw.get(SRC_KEY), dict)


def enrich_richland_rollback_exposure(listings: Iterable[Listing]) -> dict[str, Any]:
    """Pure, no network: parcel_cache.lookup() is a local SQLite read against the already
    weekly-refreshed cache. rollback_exposure is written only on a positive gap; SRC_KEY is
    written only on a resolved cache lookup (hit), never on a cache miss."""
    stats = {"eligible": 0, "matched": 0, "cache_miss": 0, "errors": 0}
    if not ENABLED:
        return {"skipped": "disabled (FORECLOSURE_RICHLAND_ROLLBACK=0)"}
    now = datetime.now(timezone.utc).isoformat()
    for li in listings:
        if not _is_richland_sc(li):
            continue
        pid = (li.parcel_id or "").strip()
        if not pid:
            continue
        if not isinstance(li.raw, dict):
            li.raw = {}
        if _already_done(li.raw):
            continue
        stats["eligible"] += 1
        try:
            cached = parcel_cache.lookup(COUNTY, pid, STATE)
        except Exception:  # noqa: BLE001 - a failed lookup must not crash the run or mark the row
            stats["errors"] += 1
            continue
        if not cached:
            stats["cache_miss"] += 1
            continue
        block = build_rollback_block(cached)
        li.raw[SRC_KEY] = {"checked_at": now, "matched": bool(block)}
        if block:
            li.raw["rollback_exposure"] = block
            stats["matched"] += 1
    log.info("richland_rollback.done", **stats)
    return stats
