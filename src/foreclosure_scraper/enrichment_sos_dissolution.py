"""NC + SC Secretary of State LLC dissolution cross-reference enrichment.

For listings whose defendant is an LLC/Inc/Corp, check whether the entity
has been administratively dissolved or had its registration revoked. A
dissolved-LLC defendant is a strong distress signal: the property is
orphaned, owner of record can't legally act, foreclosure is more likely
to proceed unopposed.

NC: sosnc.gov blocks direct HTTP. Uses Scrapling stealth.
SC: businessfilings.sc.gov is more accessible.

Concurrency capped low to avoid SOS rate limits. Caches per-name lookups
in-memory across the run.

Free, no auth, Scrapling stealth.
"""
from __future__ import annotations

import asyncio
import os
import re
import time
from datetime import datetime, timezone
from typing import Optional

import structlog

from .models import Listing
from .name_normalize import is_entity

log = structlog.get_logger()

# Reliability guards — sosnc.gov sits behind Cloudflare and will challenge every
# request when it decides to; without these the run hung 4.5h grinding retries.
# Hard per-call timeout (kills a render even if the fetcher's own timeout hangs),
# an overall wall-clock budget, and a consecutive-failure breaker that bails the
# whole step the moment SOS starts blocking. All env-tunable; 0 disables a guard.
_SOS_CALL_TIMEOUT_S = float(os.environ.get("SOS_CALL_TIMEOUT_S", "75"))
_SOS_MAX_SECONDS = float(os.environ.get("SOS_MAX_SECONDS", "900"))
_SOS_BREAKER_FAILS = int(os.environ.get("SOS_BREAKER_FAILS", "5"))


# Bug found live 2026-10-02: this used to be a bare substring scan over
# ("llc", "inc", "corp", "co.", "lp", ...), with no word boundary. "inc" and
# "lp" as raw substrings match plenty of real surnames/given names --
# "Vincent", "Lincoln", "Prince", "Alphonso", "Randolph", "Delphine" all
# contain one -- so real people were flagged as businesses. Live board audit
# (docs/listings.json, 2026-10-03) found 7,552 defendant/owner_name row
# occurrences (2,065 unique names) misclassified this way -- 8.4% of every
# name the old check called a business.
#
# name_normalize.is_entity() is the one correct, word-boundary-safe entity
# detector this codebase already uses for exactly this check (~10 call sites:
# enrichment_sc_phone, enrichment_owner_cluster, enrichment_repeat_tax_loss,
# enrichment_notice_service_defect, enrichment_resolve_name_to_property,
# deed_index, sc_parcel_mailing, enrichment_sc_divorce, ...). It tokenizes the
# name and checks the TOKEN set against a marker set, so "Vincent" (one token,
# not equal to "INC") and "Lincoln" never match. This function now reuses that
# shared logic instead of re-implementing a narrower, buggy version of it.
def _is_business(name: str) -> bool:
    return is_entity(name)


def _strip_business_suffix(name: str) -> str:
    """Get the core entity name without LLC/Inc suffix for cleaner search."""
    s = name.strip()
    s = re.sub(
        r"\s*,?\s*(L\.?L\.?C\.?|Inc\.?|Corp\.?(?:oration)?|Co\.?(?:mpany)?|"
        r"Ltd\.?|L\.?P\.?|L\.?L\.?P\.?)\.?\s*$",
        "", s, flags=re.I,
    )
    return s.strip(" ,.-")


async def _lookup_nc_sos(name: str, cache: dict) -> Optional[dict]:
    """Look up NC SOS for the given entity name. Returns status dict or None."""
    if name in cache:
        return cache[name]
    try:
        from scrapling.fetchers import StealthyFetcher
    except ImportError:
        return None

    core = _strip_business_suffix(name)
    if not core or len(core) < 3:
        cache[name] = None
        return None

    search_url = (
        f"https://www.sosnc.gov/online_services/search/by_title/_Business_Registration"
    )

    async def page_action(page):
        try:
            await page.wait_for_selector("input[name*='search'], input[id*='search'], input[type='search']",
                                         timeout=15000)
            sel = "input[name*='search'], input[id*='search'], input[type='search']"
            await page.fill(sel, core)
            for btn in ("button[type='submit']", "input[type='submit']"):
                try:
                    await page.click(btn, timeout=3000)
                    break
                except Exception:
                    continue
            await page.wait_for_load_state("networkidle", timeout=20000)
        except Exception:
            pass

    try:
        # Hard outer timeout: Cloudflare interstitials can hang a stealth render
        # past its own `timeout`, so asyncio.wait_for is the real kill-switch.
        coro = StealthyFetcher.async_fetch(
            search_url, headless=True, network_idle=True, timeout=60000,
            page_action=page_action,
        )
        result = (await asyncio.wait_for(coro, timeout=_SOS_CALL_TIMEOUT_S)
                  if _SOS_CALL_TIMEOUT_S > 0 else await coro)
    except (Exception, asyncio.TimeoutError):
        cache[name] = None
        return None

    body = getattr(result, "body", b"")
    html = body.decode("utf-8", errors="replace") if isinstance(body, bytes) else str(body or "")
    if not html:
        cache[name] = None
        return None

    # Look for status keywords. NC SOS surfaces statuses like:
    # "Current-Active", "Admin. Dissolved", "Dissolved", "Suspended"
    blob = html.lower()
    out: dict = {"checked": True}
    if "admin. dissolved" in blob or "admin dissolved" in blob:
        out["status"] = "admin_dissolved"
    elif "dissolved" in blob:
        out["status"] = "dissolved"
    elif "suspended" in blob:
        out["status"] = "suspended"
    elif "current-active" in blob or "current active" in blob:
        out["status"] = "active"
    else:
        out["status"] = "unknown"
    cache[name] = out
    return out


def _status_from_text(status_text: str) -> str:
    """Map a raw NC SOS status string (however it was captured) to this module's own
    standardized vocabulary -- the same keyword logic _lookup_nc_sos() applies to its
    live-fetched HTML blob, so a reused value reads identically to a fresh one."""
    # Deferred import: enrichment_sos_agent.py imports FROM this module
    # (_is_business, _strip_business_suffix) at module load time, so a
    # module-level import here would be a circular import.
    from .enrichment_sos_agent import is_active_status
    blob = str(status_text or "").lower()
    if "admin. dissolved" in blob or "admin dissolved" in blob:
        return "admin_dissolved"
    if "dissolved" in blob:
        return "dissolved"
    if "suspended" in blob:
        return "suspended"
    if is_active_status(status_text):
        return "active"
    return "unknown"


def _status_from_sos_agent(li: Listing) -> Optional[dict]:
    """Reuse enrichment_sos_agent.py's already-fetched status, free, if it was resolved
    for the SAME entity name this row currently needs checked (2026-12-10, found via the
    low-yield-families Workflow: enrich_with_sos_dissolution() always re-fetched live even
    on rows sos_agent already resolved, even though it reads the same sosnc.gov profile
    page and already parses a "status:" field -- see enrichment_sos_agent._parse_profile).

    Freshness guard: enrichment_sos_agent.py's own docstring documents that a stored
    profile is never re-resolved even after the row's owner_name/defendant changes (at
    least 50.6% of a live sample no longer matched); only reuse it when
    resolved_for_entity still matches this row's CURRENT defendant, the same entity_key()
    comparison enrichment_sos_agent.propagate_profiles() uses. A mismatch or a missing
    status falls through to a normal live fetch, unchanged."""
    raw = li.raw if isinstance(li.raw, dict) else {}
    prof = raw.get("sos_agent")
    if not isinstance(prof, dict):
        return None
    status_text = prof.get("status")
    if not status_text:
        return None
    from .enrichment_sos_agent import entity_key
    resolved_for = prof.get("resolved_for_entity")
    if not resolved_for or entity_key(resolved_for) != entity_key(li.defendant or ""):
        return None
    return {"checked": True, "status": _status_from_text(status_text)}


def _apply_status(li: Listing, info: dict) -> str:
    """Write info's status to the row, same shape whether info came from a live SOS
    fetch or a free sos_agent reuse. Returns the standardized status for counting."""
    status = info.get("status")
    if not isinstance(li.raw, dict):
        li.raw = {}
    if status in ("dissolved", "admin_dissolved", "suspended"):
        li.raw["sos_status"] = info
        # Found 2026-10-02 investigating why the sos_dissolution board
        # column sits at 0/148 counties despite this check running (and
        # being re-enabled per owner direction the same day): this
        # function has only ever written `sos_status`. web_artifact.py's
        # RAW_KEEP allowlists BOTH "sos_status" AND "sos_dissolution"
        # (same comment, "NC SOS LLC dissolution status" -- a leftover
        # duplicate key from whenever this field was renamed), and every
        # downstream coverage/audit check (scripts/comprehensive_audit.py,
        # scripts/merge_title_search.py's title-search field list) reads
        # "sos_dissolution", never "sos_status" -- so a real, successful
        # dissolution hit was silently invisible to every counter. Also
        # writing "sos_dissolution" (same shape) alongside the original
        # key rather than renaming it, so nothing that already reads
        # "sos_status" (its own test included) breaks.
        li.raw["sos_dissolution"] = info
    else:
        # Found 2026-10-16 (gap-sweep wave 3): a completed lookup that comes
        # back "active" or "unknown" wrote nothing at all -- the ONLY write
        # path was the positive-hit block above. gap_matrix.py's
        # checked_columns() needs a negative-result wrapper to count a row
        # as screened (the same anti-pattern already fixed for
        # code_enforcement, commit 4603d801) -- but unlike code_enforcement,
        # "sos_dissolution" has no SCORER_GATES gate: owner_columns()'s bare
        # presence check on raw["sos_dissolution"] is what decides the
        # POSITIVE hit too, so writing this wrapper to that same key would
        # wrongly mark an active (not dissolved) entity as a dissolution
        # hit. Written to a separate key, "sos_screen", instead -- checked
        # for the gap matrix, never read as a positive signal anywhere.
        li.raw["sos_screen"] = {"checked": True, "status": status,
                                "checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    return status if status in ("dissolved", "admin_dissolved", "suspended", "active") else "unknown"


async def enrich_with_sos_dissolution(listings: list[Listing], max_check: int = 50) -> None:
    """For listings with LLC/Inc defendants, check NC SOS for dissolution status.

    Capped to top max_check unique names per run to bound runtime — each
    Scrapling render takes ~10-30s. Cached in-memory.

    Before spending any of that budget on a live fetch, reuse enrichment_sos_agent.py's
    already-fetched status for free wherever it was resolved for this row's CURRENT
    entity name (see _status_from_sos_agent) -- added 2026-12-10. These free resolutions
    do not count against max_check at all.
    """
    reused = 0
    targets = []
    seen_names: set[str] = set()
    for li in listings:
        if not li.defendant or not _is_business(li.defendant):
            continue
        if li.state != "NC":  # NC SOS only for now
            continue
        nm = li.defendant.strip().lower()
        if nm in seen_names:
            continue
        free = _status_from_sos_agent(li)
        if free is not None:
            seen_names.add(nm)
            _apply_status(li, free)
            reused += 1
            continue
        seen_names.add(nm)
        targets.append(li)
        if len(targets) >= max_check:
            break

    if reused:
        log.info("sos_dissolution.reused_sos_agent", count=reused)

    if not targets:
        log.info("sos_dissolution.no_targets", reused=reused)
        return

    log.info("sos_dissolution.start", target_count=len(targets), reused=reused)

    sem = asyncio.Semaphore(2)
    cache: dict = {}
    counts = {"checked": 0, "dissolved": 0, "active": 0, "unknown": 0}
    # Circuit-breaker state: bail the whole step once SOS starts blocking, so a
    # Cloudflare wall can't turn a 50-name check into a multi-hour hang.
    state = {"consec_fail": 0, "tripped": False, "deadline": time.monotonic() + _SOS_MAX_SECONDS}

    async def one(li: Listing) -> None:
        if state["tripped"] or time.monotonic() > state["deadline"]:
            return
        async with sem:
            if state["tripped"] or time.monotonic() > state["deadline"]:
                return
            info = await _lookup_nc_sos(li.defendant, cache)
            counts["checked"] += 1
            if not info:
                state["consec_fail"] += 1
                if _SOS_BREAKER_FAILS and state["consec_fail"] >= _SOS_BREAKER_FAILS:
                    state["tripped"] = True
                    log.warning("sos_dissolution.circuit_open",
                                consec_fail=state["consec_fail"], checked=counts["checked"])
                return
            state["consec_fail"] = 0
            counted = _apply_status(li, info)
            counts[counted] = counts.get(counted, 0) + 1

    try:
        # Hard overall backstop in case the per-call timeout + breaker still leave
        # work outstanding (e.g. many slow-but-not-failing renders).
        await asyncio.wait_for(asyncio.gather(*(one(li) for li in targets)),
                               timeout=_SOS_MAX_SECONDS + _SOS_CALL_TIMEOUT_S)
    except asyncio.TimeoutError:
        log.warning("sos_dissolution.overall_timeout", **counts)
    log.info("sos_dissolution.done", tripped=state["tripped"], **counts)
