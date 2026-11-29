"""Yancey County NC CAMA/assessor database (yancey.ias-clt.com) -- fills bedrooms/
bathrooms/living_sqft/year_built from a DIRECT parcel_id search, no name/address
matching needed.

WHY THIS EXISTS (docs/gap_matrix: sqft/beds_baths for Yancey, 389 applicable rows, source
"tax/property card: yancey.ias-clt.com", sourced-not-built). The gap-list's own source note
also names this host for multi_year_delinquent_tax/two_year_delinquent/tax_aging_surfaced/
atty_tax_verified_confirmed/repeat_tax_loss/lt_tax_sale_overage -- live-checked 2026-11-29 and
confirmed this is a pure CAMA/assessor database (page title: "Assessor Database"), not a tax-
collector's bill-search tool: no delinquent/balance/paid/bill field anywhere on the detail
page. That half of the gap-list attribution is NOT buildable here (same shape as
enrichment_bt_parcel_info.py's own 2026-10-16 correction for a different vendor) -- only the
sqft/beds_baths cells are real.

THE FLOW (live-verified 2026-11-29, real board row, Yancey SHORB parcel 98620452787000):
    GET {BASE}/parcel.list.php?parcel.search[p_parid]=<board's own parcel_id>&
                               parcel.search[search]=Search
    -> the board's parcel_id format ("98620452787000") IS this vendor's own p_parid, no
       transform needed (confirmed: this exact id auto-redirects straight to
       parcel.detail.php?id=98620452787000001, the SAME parcel, "SHORB, GLENDA N"). A
       no-match OR multi-match search instead stays on parcel.list.php with no detail
       redirect -- that is the one signal this module needs to tell a confirmed single
       match from everything else, so there is no name/address confirmation heuristic at
       all (unlike enrichment_alamance_tax_search.py's vendor, which has no parcel_id join).
    -> on a real redirect, parcel.detail.php is a plain HTML table of <nobr>LABEL:&nbsp;
       </nobr> / <nobr>VALUE</nobr> pairs. Parsed fields: Bedrooms, Full Baths, Half Baths
       (bathrooms = full + half*0.5), Living Area (sqft), Year Built. "Appraised Land"/
       "Appraised Bldg" exist too but their HTML pairing was unreliable in testing and
       assessed_value for Yancey is already sourced elsewhere (NC OneMap) per gap_list, so
       they are deliberately NOT parsed here -- keep this module's scope to what it parses
       cleanly.

Free, public, no login, no CAPTCHA, no VIEWSTATE. One request per matched listing. Gate off
with FORECLOSURE_YANCEY_CAMA=0.
"""
from __future__ import annotations

import asyncio
import os
import re
from typing import Any, Iterable, Optional

import httpx
import structlog

from .models import Listing

log = structlog.get_logger()

COUNTY = "Yancey"
BASE = "https://yancey.ias-clt.com"
RAW_KEY = "yancey_cama"
SOURCE_SLUG = "enrichment_yancey_cama"

MAX_LISTINGS = int(os.getenv("YANCEY_CAMA_MAX", "400"))
_CONCURRENCY = int(os.getenv("YANCEY_CAMA_CONCURRENCY", "4"))
_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"

ENABLED = os.environ.get("FORECLOSURE_YANCEY_CAMA") != "0"


def _already_done(raw: Any) -> bool:
    return isinstance(raw, dict) and isinstance(raw.get(RAW_KEY), dict)


def _eligible(li: Listing) -> bool:
    raw = li.raw if isinstance(li.raw, dict) else {}
    pid = (li.parcel_id or "").strip()
    return bool(
        (li.state or "").strip().upper() == "NC"
        and (li.county or "").replace(" County", "").strip().lower() == COUNTY.lower()
        and pid and not _already_done(raw)
        and (not li.bedrooms or not li.living_sqft or not li.year_built)
    )


def _field(html: str, label: str) -> Optional[str]:
    """One <nobr>LABEL:&nbsp;</nobr> ... <nobr>VALUE</nobr> pair -- live-verified this
    exact structure for every field this module reads; see module docstring."""
    m = re.search(rf"<nobr>{re.escape(label)}:&nbsp;</nobr>.*?<nobr>([^<]*)</nobr>",
                  html, re.S)
    if not m:
        return None
    val = m.group(1).strip()
    return val if val and "&nbsp;" not in val else None


def _num(s: Optional[str]) -> Optional[float]:
    if not s:
        return None
    try:
        return float(re.sub(r"[^0-9.]", "", s))
    except ValueError:
        return None


def parse_detail(html: str) -> dict:
    """Pure: the handful of CAMA fields this module trusts, or {} if none parsed."""
    out: dict[str, Any] = {}
    beds = _num(_field(html, "Bedrooms"))
    full_baths = _num(_field(html, "Full Baths"))
    half_baths = _num(_field(html, "Half Baths"))
    living_area = _num(_field(html, "Living Area"))
    year_built = _num(_field(html, "Year Built"))
    if beds is not None:
        out["bedrooms"] = beds
    if full_baths is not None or half_baths is not None:
        out["bathrooms"] = (full_baths or 0.0) + (half_baths or 0.0) * 0.5
    if living_area:
        out["living_sqft"] = living_area
    if year_built and year_built >= 1700:
        out["year_built"] = int(year_built)
    return out


async def enrich_yancey_cama(listings: Iterable[Listing]) -> dict:
    """Fill bedrooms/bathrooms/living_sqft/year_built on Yancey NC rows via a direct
    parcel_id search against yancey.ias-clt.com."""
    targets = [li for li in listings if _eligible(li)][:MAX_LISTINGS]
    stats = {"eligible": len(targets), "searched": 0, "matched": 0, "no_match": 0,
              "errors": 0, "filled_beds": 0, "filled_baths": 0, "filled_sqft": 0,
              "filled_year_built": 0}
    if not targets:
        return stats
    sem = asyncio.Semaphore(_CONCURRENCY)

    # yancey.ias-clt.com serves an incomplete TLS chain -- live-confirmed via openssl
    # s_client -showcerts: only the leaf cert (*.ias-clt.com, Sectigo-issued) comes back,
    # no intermediate, so httpx/certifi's strict verification fails with
    # CERTIFICATE_VERIFY_FAILED (curl succeeds because macOS's system trust store already
    # has the missing Sectigo intermediate cached). A genuine server misconfiguration, not
    # a local trust-store gap -- verify=False scoped to this one client only, same
    # established pattern as enrichment_tax_relief.py's Lincoln-host exception.
    async with httpx.AsyncClient(timeout=30.0, headers={"User-Agent": _UA},
                                 follow_redirects=True, verify=False) as c:
        async def one(li: Listing) -> None:
            pid = (li.parcel_id or "").strip()
            async with sem:
                try:
                    r = await c.get(f"{BASE}/parcel.list.php", params={
                        "parcel.search[p_parid]": pid,
                        "parcel.search[search]": "Search",
                    })
                    r.raise_for_status()
                except Exception:  # noqa: BLE001
                    stats["errors"] += 1
                    return
                await asyncio.sleep(0.3)
            stats["searched"] += 1
            if "parcel.detail.php" not in str(r.url):
                stats["no_match"] += 1
                if not isinstance(li.raw, dict):
                    li.raw = {}
                li.raw[RAW_KEY] = {"status": "no_match", "source": SOURCE_SLUG}
                return
            got = parse_detail(r.text)
            if not isinstance(li.raw, dict):
                li.raw = {}
            li.raw[RAW_KEY] = {**got, "detail_url": str(r.url), "source": SOURCE_SLUG}
            if not got:
                return
            stats["matched"] += 1
            if got.get("bedrooms") and not li.bedrooms:
                li.bedrooms = got["bedrooms"]
                stats["filled_beds"] += 1
            if got.get("bathrooms") and not li.bathrooms:
                li.bathrooms = got["bathrooms"]
                stats["filled_baths"] += 1
            if got.get("living_sqft") and not li.living_sqft:
                li.living_sqft = got["living_sqft"]
                stats["filled_sqft"] += 1
            if got.get("year_built") and not li.year_built:
                li.year_built = got["year_built"]
                stats["filled_year_built"] += 1

        await asyncio.gather(*(one(li) for li in targets))
    log.info("yancey_cama.done", **stats)
    return stats
