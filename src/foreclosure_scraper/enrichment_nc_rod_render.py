"""raw['rod'] (lien existence by owner name) for the NC counties whose register is searched in a
headless browser (RENDER_ROD_CONFIG in enrichment_generic_rod: Harris 'ROD Web Access', Logan's
Blazor and Remote Access apps). The Spartanburg precedent (enrichment_spartanburg_rod): a browser
lookup costs tens of seconds, so the pass is

  * capped per run: each platform's own FORECLOSURE_NC_<PLATFORM>_ROD_MAX lookups per county
    (default 30), enforced inside the adapter, so the chain step shares the same budget;
  * idempotent: a lead that already carries raw['rod'] is skipped (a clean no-match is stamped too,
    so it is not searched again every run);
  * auction-soonest first, and bounded by a wall-clock budget FORECLOSURE_NC_ROD_RENDER_BUDGET_S
    (default 3600 s): leads not reached stay unstamped for the next run;
  * OFF unless the platform's flag is 1 (FORECLOSURE_NC_HARRIS_ROD, ...).

A county that answers with a wall, or reaches its cap, is left for the rest of the run.
raw['rod'] has the same shape as every other ROD enricher (rod.classify.classify_rod_docs).
"""
from __future__ import annotations

import asyncio
import importlib
import os
import time
from datetime import datetime, timezone
from typing import Iterable

import structlog

from .enrichment_generic_rod import RENDER_ROD_CONFIG, platform_enabled
from .models import Listing
from .rod.classify import classify_rod_docs, imminent
from .rod_binding import name_search_done, store_name_search
from .rod.nc_chain import names_owner, parse_owner, to_rod_doc

log = structlog.get_logger()


def _empty(source: str) -> dict:
    return {"instrument_count": 0, "kinds": {}, "has_mortgage": False, "has_adverse_lien": False,
            "adverse_types": [], "mortgage_count": 0, "satisfaction_count": 0, "open_mortgages_est": 0,
            "instruments": [], "source": source}


async def enrich_marriage_render(listings: Iterable[Listing], *, t0: float, budget_s: float) -> dict:
    """raw['marriage_license'] for the Harris counties (Mecklenburg, Carteret): the register's own Marriage
    index, same guest browser session as the real-estate search (rod/nc_harris.marriage_search). OFF unless
    FORECLOSURE_NC_HARRIS_MARRIAGE=1 AND the Harris platform flag is on. Persons only; a lead that already
    carries raw['marriage_license'] is skipped; a clean "no licence under this name" is stamped
    {status: no_match, checked_at}; walls, caps, errors and a result page longer than the rows read (the
    owner may be on page 2) stay unstamped."""
    from .rod import nc_harris
    out = {"marriage_targets": 0, "marriage_searched": 0, "marriage_found": 0, "marriage_no_match": 0}
    if os.environ.get(nc_harris.MARRIAGE_FLAG, "0") != "1":
        return out
    now = datetime.now(timezone.utc)
    by_county: dict[str, list[Listing]] = {}
    for li in listings:
        key = ((li.state or "").upper(), (li.county or "").strip())
        entry = RENDER_ROD_CONFIG.get(key)
        if entry is None or entry[0] != "nc_harris" or not platform_enabled(entry):
            continue
        if isinstance(li.raw, dict) and li.raw.get("marriage_license"):
            continue
        who = parse_owner(li.owner_name or "")
        if who is None or who.entity:
            continue
        by_county.setdefault(key[1], []).append(li)
    for county, targets in sorted(by_county.items()):
        targets.sort(key=lambda li: not imminent(li, now))
        for li in targets:
            if time.monotonic() - t0 > budget_s:
                return out
            who = parse_owner(li.owner_name)
            out["marriage_targets"] += 1
            res = await asyncio.to_thread(nc_harris.marriage_search, county, who)
            out["marriage_searched"] += 1
            if res.status in ("walled", "capped"):
                break
            if res.status != "ok":
                continue
            hit = nc_harris.marriage_license_from(res.rows, who, county)
            if not isinstance(li.raw, dict):
                li.raw = {}
            if hit:
                li.raw["marriage_license"] = hit
                out["marriage_found"] += 1
            elif res.found is not None and res.found <= len(res.rows):
                li.raw["marriage_license"] = {"status": "no_match", "checked_at": now.isoformat(),
                                              "source": "harris_marriage_index"}
                out["marriage_no_match"] += 1
    return out


#: Bladen (nc_logan_remote) and Union (nc_logan_blazor): the same adapter search() used for the land
#: lookup above, with index_type="Marriages" -- a single atomic call, not a second browser session
#: reusing an open one the way Harris's marriage index does, so each flag here stands alone and does
#: NOT also require FORECLOSURE_NC_LOGAN_REMOTE_ROD / FORECLOSURE_NC_LOGAN_BLAZOR_ROD (the land-index
#: platform flags) to be on. Those two are explicitly owner-governed (docs/owner_manual_inputs.json)
#: with their own cost/yield math for the whole 18-county Logan cluster; this capability is
#: deliberately independent of that decision. OFF by default; live-verified 2026-12-16 on both
#: counties via rod/nc_render.py's own browser_page(), never yet run against real board owners.
LOGAN_VITAL_CONFIG: dict[tuple[str, str], tuple[str, str, str]] = {
    ("NC", "Bladen"): ("nc_logan_remote", "FORECLOSURE_NC_LOGAN_REMOTE_MARRIAGE", "0"),
    ("NC", "Union"):  ("nc_logan_blazor", "FORECLOSURE_NC_LOGAN_BLAZOR_MARRIAGE", "0"),
}


async def enrich_logan_vital_render(listings: Iterable[Listing], *, t0: float, budget_s: float) -> dict:
    """raw['marriage_license'] for Bladen and Union via each adapter's own index_type="Marriages"
    search (see LOGAN_VITAL_CONFIG for why this doesn't also gate on the land-index platform flag).
    Persons only; a lead that already carries raw['marriage_license'] is skipped; a clean "no licence
    under this name" is stamped {status: no_match, checked_at, source}; walls, caps and errors stay
    unstamped."""
    out = {"logan_vital_targets": 0, "logan_vital_searched": 0, "logan_vital_found": 0,
           "logan_vital_no_match": 0}
    now = datetime.now(timezone.utc)
    by_county: dict[tuple[str, str], list[Listing]] = {}
    for li in listings:
        key = ((li.state or "").upper(), (li.county or "").strip())
        entry = LOGAN_VITAL_CONFIG.get(key)
        if entry is None or os.environ.get(entry[1], entry[2]) != "1":
            continue
        if isinstance(li.raw, dict) and li.raw.get("marriage_license"):
            continue
        who = parse_owner(li.owner_name or "")
        if who is None or who.entity:
            continue
        by_county.setdefault(key, []).append(li)
    for key, targets in sorted(by_county.items()):
        state, county = key
        module_name = LOGAN_VITAL_CONFIG[key][0]
        mod = importlib.import_module(f"foreclosure_scraper.rod.{module_name}")
        adapter = mod.ADAPTER
        source = f"{module_name}_marriage_index"
        targets.sort(key=lambda li: not imminent(li, now))
        for li in targets:
            if time.monotonic() - t0 > budget_s:
                return out
            who = parse_owner(li.owner_name)
            out["logan_vital_targets"] += 1
            res = await asyncio.to_thread(adapter.search, county, who, "both", None, "Marriages")
            out["logan_vital_searched"] += 1
            if res.status in ("walled", "capped"):
                break
            if res.status != "ok":
                continue
            if not isinstance(li.raw, dict):
                li.raw = {}
            mine = [r for r in res.records if names_owner(who, r.grantors) or names_owner(who, r.grantees)]
            if mine:
                rec = max(mine, key=lambda r: r.recorded or "")
                spouses = rec.grantees if names_owner(who, rec.grantors) else rec.grantors
                li.raw["marriage_license"] = {
                    "spouse_name": (spouses[0] if spouses else None), "license_date": rec.recorded,
                    "book": rec.book, "page": rec.page, "doc_type": rec.doc_type, "county_issued": county,
                    "searched_name": who.label, "match_confidence": "high" if who.first else "medium",
                    "source": source,
                }
                out["logan_vital_found"] += 1
            else:
                li.raw["marriage_license"] = {"status": "no_match", "checked_at": now.isoformat(), "source": source}
                out["logan_vital_no_match"] += 1
    return out


async def enrich_nc_rod_render(listings: Iterable[Listing]) -> dict:
    listings = list(listings)
    budget_s = float(os.environ.get("FORECLOSURE_NC_ROD_RENDER_BUDGET_S", "3600"))
    t0 = time.monotonic()
    now = datetime.now(timezone.utc)
    by_county: dict[tuple[str, str], list[Listing]] = {}
    for li in listings:
        key = ((li.state or "").upper(), (li.county or "").strip())
        if key not in RENDER_ROD_CONFIG or not (li.owner_name or "").strip():
            continue
        if name_search_done(li.raw):
            continue                                     # idempotent: already has a lien read
        by_county.setdefault(key, []).append(li)

    stats = {"counties": 0, "targets": 0, "searched": 0, "stamped": 0, "with_instruments": 0,
             "with_mortgage": 0, "with_adverse": 0, "errors": 0, "disabled_counties": 0,
             "walled_counties": [], "capped_counties": [], "budget_exhausted": False}
    for (state, county), targets in sorted(by_county.items()):
        entry = RENDER_ROD_CONFIG[(state, county)]
        if not platform_enabled(entry):
            stats["disabled_counties"] += 1
            continue
        mod = importlib.import_module(f"foreclosure_scraper.rod.{entry[0]}")
        adapter = mod.ADAPTER
        stats["counties"] += 1
        targets.sort(key=lambda li: not imminent(li, now))
        for li in targets:
            if time.monotonic() - t0 > budget_s:
                stats["budget_exhausted"] = True
                break
            who = parse_owner(li.owner_name)
            if who is None:
                continue
            stats["targets"] += 1
            try:
                res = await asyncio.to_thread(adapter.search, county, who, "both", None)
            except Exception as exc:  # noqa: BLE001 - one lead never kills the pass
                log.warning("nc_rod_render.failed", county=county, error=f"{type(exc).__name__}: {str(exc)[:120]}")
                stats["errors"] += 1
                continue
            stats["searched"] += 1
            if res.status in ("walled", "capped"):
                stats[f"{res.status}_counties"].append(county)
                break
            if res.status != "ok":
                stats["errors"] += 1
                continue                                 # unstamped: retried next run
            mine = [r for r in res.records if names_owner(who, r.grantors) or names_owner(who, r.grantees)]
            source = f"nc_render:{adapter.platform}"
            summ = (classify_rod_docs([to_rod_doc(r, state, county, adapter.platform) for r in mine], source)
                    if mine else _empty(source))
            summ["fetched_at"] = now.isoformat()
            if res.truncated:
                summ["truncated"] = True
            store_name_search(li, summ)          # candidates; raw['rod'] only what is bound
            stats["stamped"] += 1
            if mine:
                stats["with_instruments"] += 1
                stats["with_mortgage"] += bool(summ.get("has_mortgage"))
                stats["with_adverse"] += bool(summ.get("has_adverse_lien"))
        if stats["budget_exhausted"]:
            break
    stats.update(await enrich_marriage_render(listings, t0=t0, budget_s=budget_s))
    stats.update(await enrich_logan_vital_render(listings, t0=t0, budget_s=budget_s))
    log.info("nc_rod_render.done", **{k: v for k, v in stats.items() if not isinstance(v, list)},
             walled=stats["walled_counties"], capped=stats["capped_counties"])
    return stats
