"""BT TaxPayer Portal sibling counties' ViewParcel "Deferred" field -> raw['rollback_exposure'].

Extends the exact Duplin/Anson pattern (enrichment_duplin_rollback_exposure.py,
enrichment_anson_rollback_exposure.py) to Alleghany, Caswell, Person and Scotland: owner-name
BasicSearch on /ITSPublic<CODE>, confirm with street address (_best_match), ViewParcel, restate a
positive 'Deferred' value. Reuses the Anson module's block builder and eligibility helpers.

LIVE-VERIFIED 2026-12-08 (county name read off each landing page, ViewParcel exposes
deferred_value): AL, CS, PR, SC. The tenant's owner-name query format differs per county (the
Duplin trap): Alleghany/Person/Scotland take 'LAST FIRST', Caswell takes 'LAST,FIRST' (no space;
'LAST FIRST' and 'LAST, FIRST' both return 0 for it).

NOT COVERED, on purpose:
    Yadkin (YK)  -- search works but BasicSearch/ViewParcel answers HTTP 500 for ordinary parcels
                    (only a suffixed parcel like 146702T answered 200).
    McDowell (MD)-- tenant is the old 1.0.1.0 build: BasicSearch/GetSearchTableData 404s.
    Graham, Jones, Surry -- BasicSearch tenants are 143-1,245 byte stubs / 302. (Surry's real
                    tenant ITSPublicSU only serves TaxBillSearch, which has no deferral field.)
    Anson        -- has its own enrichment_anson_rollback_exposure.py.
Gate off with FORECLOSURE_BT_SIBLING_ROLLBACK=0.
"""
from __future__ import annotations

import asyncio
import os
from typing import Any, Iterable, Optional

import httpx
import structlog

from .enrichment_anson_rollback_exposure import (
    CHECKED_KEY, MAX_CANDIDATES, RAW_KEY, ROLLBACK_YEARS_NC, _already_done, _stamp_checked,
    build_block as _anson_build_block,
)
from .enrichment_bt_parcel_info import _UA, _best_match, _search_owner, _view_parcel
from .models import Listing
from .name_normalize import is_entity, owner_last_first_middle

log = structlog.get_logger()

BASE = "https://www.bttaxpayerportal.com"
#: county -> (tenant code, query style)
COUNTIES: dict[str, tuple[str, str]] = {
    "Alleghany": ("AL", "space"),
    "Caswell": ("CS", "comma_nospace"),
    "Person": ("PR", "space"),
    "Scotland": ("SC", "space"),
}
MAX_LISTINGS = int(os.getenv("BT_SIBLING_ROLLBACK_MAX", "300"))
_CONCURRENCY = int(os.getenv("BT_SIBLING_ROLLBACK_CONCURRENCY", "3"))
ENABLED = os.environ.get("FORECLOSURE_BT_SIBLING_ROLLBACK") != "0"


def _county_key(li: Listing) -> Optional[str]:
    c = (li.county or "").replace(" County", "").strip().title()
    return c if c in COUNTIES else None


def _eligible(li: Listing) -> bool:
    raw = li.raw if isinstance(li.raw, dict) else {}
    return bool(
        li.state == "NC" and _county_key(li) and li.owner_name and not is_entity(li.owner_name)
        and (li.street_address or "").strip() and not _already_done(raw)
    )


def _search_query(li: Listing, county: str) -> Optional[str]:
    parts = owner_last_first_middle(li.owner_name)
    if not parts:
        return None
    last, first, _mi = parts
    style = COUNTIES[county][1]
    if style == "comma_nospace":
        return f"{last},{first}".strip()
    if style == "comma_space":
        return f"{last}, {first}".strip()
    return f"{last} {first}".strip()


def build_block(detail: dict, raw: dict, county: str) -> Optional[dict]:
    rec = _anson_build_block(detail, raw)
    if not rec:
        return None
    code = COUNTIES[county][0]
    rec["county"] = county
    rec["source"] = (f'www.bttaxpayerportal.com/ITSPublic{code} BasicSearch, ViewParcel '
                     '"Property Values" ("Deferred :")')
    rec["source_key"] = f"{county.lower()}_bt_tenant"
    return rec


async def enrich_bt_sibling_rollback_exposure(listings: Iterable[Listing]) -> dict[str, Any]:
    if not ENABLED:
        return {"skipped": "disabled (FORECLOSURE_BT_SIBLING_ROLLBACK=0)"}
    targets = [li for li in listings if _eligible(li)][:MAX_LISTINGS]
    stats: dict[str, Any] = {"eligible": len(targets), "searched": 0, "no_candidates": 0,
                             "too_many_candidates": 0, "no_confident_match": 0, "matched": 0,
                             "errors": 0, "deferred_found": 0, "by_county": {}}
    if not targets:
        return stats
    sem = asyncio.Semaphore(_CONCURRENCY)

    async with httpx.AsyncClient(timeout=30.0, headers={"User-Agent": _UA},
                                 follow_redirects=True) as c:
        async def one(li: Listing) -> None:
            county = _county_key(li)
            base = f"{BASE}/ITSPublic{COUNTIES[county][0]}"
            bc = stats["by_county"].setdefault(county, {"eligible": 0, "matched": 0, "deferred_found": 0})
            bc["eligible"] += 1
            query = _search_query(li, county)
            if not query:
                return
            async with sem:
                try:
                    candidates = await _search_owner(c, base, query)
                except Exception:  # noqa: BLE001
                    stats["errors"] += 1
                    return
                await asyncio.sleep(0.4)
            stats["searched"] += 1
            if not candidates:
                stats["no_candidates"] += 1
                _stamp_checked(li, "no_candidates")
                return
            if len(candidates) >= MAX_CANDIDATES:
                stats["too_many_candidates"] += 1
                _stamp_checked(li, "too_many_candidates")
                return
            match = _best_match(li, candidates)
            if not match or not match.get("tax_year"):
                stats["no_confident_match"] += 1
                _stamp_checked(li, "no_confident_match")
                return
            async with sem:
                try:
                    detail = await _view_parcel(c, base, match["parcel_number"], match["tax_year"])
                except Exception:  # noqa: BLE001
                    stats["errors"] += 1
                    return
                await asyncio.sleep(0.4)
            if not detail:
                return
            stats["matched"] += 1
            bc["matched"] += 1
            raw = li.raw if isinstance(li.raw, dict) else {}
            block = build_block(detail, raw, county)
            if not block:
                _stamp_checked(li, "no_deferral")
                return
            stats["deferred_found"] += 1
            bc["deferred_found"] += 1
            if not isinstance(li.raw, dict):
                li.raw = {}
            li.raw[RAW_KEY] = block

        await asyncio.gather(*(one(li) for li in targets))
    log.info("bt_sibling_rollback.done", **{k: v for k, v in stats.items() if k != "by_county"})
    return stats
