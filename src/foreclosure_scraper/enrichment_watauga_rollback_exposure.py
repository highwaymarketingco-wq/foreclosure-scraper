"""Watauga County NC gissvr.watgov.org ArcGIS REST TaxParcels/parcelsdbf MapServer layer 0 --
raw['rollback_exposure'] from the gap between APTOTALVAL (appraised/market value) and TAXTOTAL
(taxable value) on present-use-value parcels.

WHY THIS EXISTS (task t_5006709f, 2026-12-09). Watauga was "sourced-not-built" for
rollback_exposure. The county's own GIS host is a live, open, unauthenticated ArcGIS REST server
(no login, no CAPTCHA, no WAF, read-only GET). Layer 0 has no field literally named "deferred",
but carries both APTOTALVAL (market) and TAXTOTAL (taxable); under NC G.S. 105-277.2 ff. the only
routine reason taxable < appraised is present-use-value (PUV) deferral. Live-checked 2026-12-09:
1,579 of 47,362 parcels have TAXTOTAL < APTOTALVAL, 1,574 of them with TAXBLDG == APBLDGVAL (the
gap is land only, exactly the PUV shape), 1,534 are class R1 (e.g. PIN 1869-37-2760-000: market
land $320,700 vs taxable land $12,900). Deferred value = APTOTALVAL - TAXTOTAL. Rows where the
gap is <= $1,000 are ignored as rounding/noise.

ESTIMATE IS A FLOOR: only the deferral (value gap) is known; rollback tax (up to 3 prior years
plus current, G.S. 105-277.4(c)) is not computed here. Not every gap is guaranteed to be PUV
(e.g. exclusions/exemptions can also lower taxable value), so the block says basis
"appraised_minus_taxable_gap".

BULK, not per-row: queried ONCE per run (paginated, honouring exceededTransferLimit; layer
maxRecordCount is 1,000) and joined locally by PIN (dashed format matches the board's Watauga
parcel_ids). Duplicate PIN polygons keep the largest gap.

IDEMPOTENT MARKER (Dare's _already_done()/SRC_KEY pattern, NOT Brunswick's positive-only): every
attempted row gets raw[SRC_KEY] = {checked_at, matched}, so negatives are not re-processed.

Gate off with FORECLOSURE_WATAUGA_ROLLBACK=0.
"""
from __future__ import annotations

import os
import re
from datetime import datetime, timezone
from typing import Any, Iterable, Optional

import httpx
import structlog

from .models import Listing

log = structlog.get_logger()

SLUG = "enrichment_watauga_rollback_exposure"
SRC_KEY = "watauga_rollback_checked"
STATE, COUNTY = "NC", "Watauga"
SERVICE = "https://gissvr.watgov.org/arcgis/rest/services/TaxParcels/parcelsdbf/MapServer"
LAYER = 0
ROLLBACK_YEARS_NC = 4
MIN_GAP = 1000

MAX_PAGES = int(os.getenv("WATAUGA_ROLLBACK_MAX_PAGES", "10"))
PAGE_SIZE = 1000
ENABLED = os.environ.get("FORECLOSURE_WATAUGA_ROLLBACK") != "0"

_UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
       "(KHTML, like Gecko) Chrome/129.0.0.0 Safari/537.36")
_NON_ALNUM = re.compile(r"[^0-9A-Za-z]")


def _compact_pid(pid: Any) -> str:
    return _NON_ALNUM.sub("", str(pid or "")).upper()


async def fetch_deferred_by_pid(c: httpx.AsyncClient) -> dict[str, dict]:
    """{compact_pid: {deferred_value, market_value, taxable_value}} for gap > MIN_GAP."""
    by_pid: dict[str, dict] = {}
    offset = 0
    for _ in range(MAX_PAGES):
        params = {"where": "TAXTOTAL < APTOTALVAL AND APTOTALVAL > 0",
                  "outFields": "PIN,APTOTALVAL,TAXTOTAL", "returnGeometry": "false", "f": "json",
                  "orderByFields": "OBJECTID",
                  "resultRecordCount": str(PAGE_SIZE), "resultOffset": str(offset)}
        r = await c.get(f"{SERVICE}/{LAYER}/query", params=params)
        r.raise_for_status()
        data = r.json()
        if "error" in data:
            raise RuntimeError(f"Watauga parcelsdbf query error: {data['error']}")
        feats = data.get("features") or []
        for feat in feats:
            attrs = feat.get("attributes", {}) if isinstance(feat, dict) else {}
            pid = _compact_pid(attrs.get("PIN"))
            mkt, tax = attrs.get("APTOTALVAL"), attrs.get("TAXTOTAL")
            if not pid or not isinstance(mkt, (int, float)) or not isinstance(tax, (int, float)):
                continue
            gap = float(mkt) - float(tax)
            if gap <= MIN_GAP:
                continue
            if pid in by_pid and by_pid[pid]["deferred_value"] >= gap:
                continue
            by_pid[pid] = {"deferred_value": gap, "market_value": mkt, "taxable_value": tax}
        # exceededTransferLimit, not a row-count compare, is the reliable more-pages signal.
        if not feats or not data.get("exceededTransferLimit"):
            break
        offset += len(feats)
    else:
        raise RuntimeError("Watauga parcelsdbf: MAX_PAGES exhausted, result would be truncated")
    return by_pid


def build_rollback_block(rec: dict) -> Optional[dict]:
    deferred = rec.get("deferred_value")
    if not deferred or deferred <= 0:
        return None
    out: dict[str, Any] = {
        "deferred_value": round(float(deferred), 2),
        "basis": "appraised_minus_taxable_gap", "county": COUNTY, "state": STATE,
        "source": "gissvr.watgov.org TaxParcels/parcelsdbf MapServer (APTOTALVAL - TAXTOTAL)",
        "source_key": SLUG, "rollback_years": ROLLBACK_YEARS_NC,
        "estimate_is_floor": True, "match_method": "parcel_id"}
    if rec.get("market_value"):
        out["market_value"] = rec["market_value"]
    if rec.get("taxable_value") is not None:
        out["taxable_value"] = rec["taxable_value"]
    return out


def _is_watauga_nc(li: Listing) -> bool:
    return (li.state or "").strip().upper() == STATE and \
        (li.county or "").replace(" County", "").strip().lower() == COUNTY.lower()


def _already_done(raw: Any) -> bool:
    """Marks EVERY attempted row (positive or negative), like enrichment_dare_tax_search."""
    return isinstance(raw, dict) and isinstance(raw.get(SRC_KEY), dict)


async def enrich_watauga_rollback_exposure(listings: Iterable[Listing]) -> dict[str, Any]:
    """Fetch the parcel layer ONCE, join locally by parcel_id. rollback_exposure is written only
    on a positive gap; SRC_KEY is written on every attempted row once the fetch succeeded."""
    if not ENABLED:
        return {"skipped": "disabled (FORECLOSURE_WATAUGA_ROLLBACK=0)"}
    targets = [li for li in listings
               if _is_watauga_nc(li) and (li.parcel_id or "").strip()
               and not _already_done(li.raw if isinstance(li.raw, dict) else {})]
    stats = {"eligible": len(targets), "deferred_pids": 0, "matched": 0, "errors": 0}
    if not targets:
        return stats
    async with httpx.AsyncClient(timeout=60.0, headers={"User-Agent": _UA}) as c:
        try:
            by_pid = await fetch_deferred_by_pid(c)
        except Exception:  # noqa: BLE001 - a failed fetch must not crash the run or mark rows
            stats["errors"] += 1
            log.warning("watauga_rollback.fetch_failed")
            return stats
    stats["deferred_pids"] = len(by_pid)
    now = datetime.now(timezone.utc).isoformat()
    for li in targets:
        if not isinstance(li.raw, dict):
            li.raw = {}
        block = build_rollback_block(by_pid.get(_compact_pid(li.parcel_id)) or {})
        li.raw[SRC_KEY] = {"checked_at": now, "matched": bool(block)}
        if block:
            li.raw["rollback_exposure"] = block
            stats["matched"] += 1
    log.info("watauga_rollback.done", **stats)
    return stats
