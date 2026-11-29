"""Johnston County NC's raw['johnston_delinquent_tax_crosswalk'] already carries a full per-year
unpaid-amount breakdown (delinquent_by_year) -- this module restates the shared
raw['two_year_delinquent'] AND raw['multi_year_delinquent_tax'] contracts from it, same shape as
enrichment_randolph_multiyear_tax's build_two_year_block/build_multiyear_block and
enrichment_ptscloud_two_year_delinquent's own precedent for these exact keys. PURE, no network
call: the crosswalk's own ingest already did the one real fetch.

WHY THIS EXISTS (docs/gap_matrix/gap_list_2026-10-21.csv: NC Johnston two_year_delinquent, 3,485
est_rows_affected, built=no). The crosswalk (scrapers/counties_nc/johnston_delinquent_tax_
crosswalk.py, landed 2026-10-20 commit 877d7726, 185 real board rows) already has everything
needed for this column; nothing had yet restated it. See also
enrichment_johnston_rollback_exposure.py's module docstring for the full live-investigation
context (same gap-list entry, different root cause and fix shape).

MULTI_YEAR_DELINQUENT_TAX ADDED 2026-11-29. The original build only wrote two_year_delinquent --
confirmed live (board_stream scan, same day): 185/3,572 Johnston NC rows carried two_year_
delinquent but ZERO carried multi_year_delinquent_tax, the identical "wrote the 2-year flag,
never the full multi-year block" gap this session already found and fixed for the qPayBill and
Greenwood corebtpay families. Same MIN_YEARS=2 gate as those siblings; per-year amounts ARE
available here (delinquent_by_year, unlike qPayBill's own aggregate-only source), so this block
carries a real `per_year` split, same shape as enrichment_randolph_multiyear_tax's own.
"""
from __future__ import annotations

from datetime import date
from typing import Any, Iterable, Optional

import structlog

from . import tax_calendar
from .models import Listing

log = structlog.get_logger()

SRC_KEY = "johnston_delinquent_tax_crosswalk"
RAW_KEY = "two_year_delinquent"
MYDT_KEY = "multi_year_delinquent_tax"
SOURCE_SLUG = "enrichment_johnston_two_year_delinquent"
COUNTY = "Johnston"
MIN_YEARS = 2


def _already_done(raw: Any) -> bool:
    return (isinstance(raw, dict) and isinstance(raw.get(RAW_KEY), dict)
            and isinstance(raw.get(MYDT_KEY), dict))


def build_two_year_block(crosswalk: dict, *, today: Optional[date] = None) -> dict:
    """Pure: the shared raw['two_year_delinquent'] contract from one row's already-fetched
    raw['johnston_delinquent_tax_crosswalk']['delinquent_by_year'] -- written unconditionally
    (a real answer either way, not gated on qualifying)."""
    today = today or date.today()
    by_year = crosswalk.get("delinquent_by_year") or {}
    years = sorted(int(y) for y in by_year if str(y).isdigit())
    matured = tax_calendar.completed_delinquent_years(years, "NC", COUNTY, today)
    return {
        "is_two_year_plus": len(matured) >= 2,
        "years": len(matured),
        "oldest_year": years[0] if years else None,
        "source": SOURCE_SLUG,
    }


def build_multiyear_block(crosswalk: dict, parcel_key: Optional[str],
                          *, today: Optional[date] = None) -> Optional[dict]:
    """Pure: the shared raw['multi_year_delinquent_tax'] block, or None when fewer than
    MIN_YEARS matured/late years exist. Unlike the qPayBill family, this source's own
    delinquent_by_year carries a REAL per-year amount, so `per_year` is honestly populated."""
    today = today or date.today()
    by_year = crosswalk.get("delinquent_by_year") or {}
    years = sorted(int(y) for y in by_year if str(y).isdigit())
    matured = tax_calendar.completed_delinquent_years(years, "NC", COUNTY, today)
    if len(matured) < MIN_YEARS:
        return None
    per_year = {str(y): by_year[y] if y in by_year else by_year.get(str(y))
                for y in matured}
    total_due = round(sum(v for v in per_year.values() if isinstance(v, (int, float))), 2) or None
    block: dict[str, Any] = {
        "years": matured,
        "years_delinquent": len(matured),
        "unpaid_bill_years": len(years),
        "per_year": per_year,
        "first_year": matured[0],
        "latest_year": matured[-1],
        "year": matured[-1],
        "total_due": total_due,
        "total_owed": total_due,
        "amount_basis": "per_year",
        "layers": [SOURCE_SLUG],
        "source": SOURCE_SLUG,
    }
    if parcel_key:
        block["parcel_key"] = parcel_key
    return block


def enrich_johnston_two_year_delinquent(listings: Iterable[Listing]) -> dict[str, int]:
    """Walk Johnston NC rows carrying raw['johnston_delinquent_tax_crosswalk'] and stamp
    raw['two_year_delinquent'] / raw['multi_year_delinquent_tax'] from it directly -- no
    network, no cap, every eligible row gets a real answer in one pass."""
    stats = {"eligible": 0, "written": 0, "multiyear_qualified": 0}
    for li in listings:
        raw = li.raw if isinstance(li.raw, dict) else None
        if not isinstance(raw, dict):
            continue
        crosswalk = raw.get(SRC_KEY)
        if not isinstance(crosswalk, dict):
            continue
        stats["eligible"] += 1
        if _already_done(raw):
            continue
        if not isinstance(raw.get(RAW_KEY), dict):
            raw[RAW_KEY] = build_two_year_block(crosswalk)
        if not isinstance(raw.get(MYDT_KEY), dict):
            block = build_multiyear_block(crosswalk, li.parcel_id)
            if block is not None:
                raw[MYDT_KEY] = block
                stats["multiyear_qualified"] += 1
        stats["written"] += 1
    log.info("johnston_two_year_delinquent.done", **stats)
    return stats
