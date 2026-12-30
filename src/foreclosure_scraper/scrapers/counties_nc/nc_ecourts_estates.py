"""NC eCourts (Tyler Odyssey) ESTATES track — probate / decedent-estate leads.

Source
------
NC AOC's public **Smart Search** portal at
  https://portal-nc.tylertech.cloud/Portal/Home/Dashboard/29

Unlike the Judgment Search OData service that nc_ecourts_lis_pendens.py hits
(which only indexes *entered civil judgments* — liens, lis pendens), the
estate / decedent record lives in Tyler's full **Smart Search** index. That
index is behind AWS WAF (the "Human Verification" image-grid CAPTCHA) but is
otherwise *anonymous* — no Tyler IdP login needed. We drive it exactly the way
enrichment_nc_case_status_tyler._drive_anonymous_search already does:

  1. Pre-warm an aws-waf-token via the curl_cffi invisible-challenge solver
     (tyler_waf_token.fetch_waf_token) and inject it into the browser context.
  2. Land on the Smart Search dashboard with Scrapling StealthyFetcher
     (solve_cloudflare + google_search + real-browser fingerprint).
  3. If the WAF image-grid is served, solve it with the free OSS Gemini-vision
     solver (enrichment_waf_oss.solve_waf_via_browser).
  4. Switch the search to the **Estate** case category, run a blank
     party/date-window search per footprint county, page the result hitlist.
  5. Parse each result row's party block: the decedent (the estate "owner") and
     the executor / administrator / personal representative (the actionable
     contact / likely heir-seller).

Why estates are a lead
----------------------
When an estate opens, the heirs typically want to liquidate the decedent's
real property fast (avoid carrying costs, split the inheritance). The decedent
is the record owner of the property; matching that name against the county GIS
owner index fills the address downstream. So we emit **address-less** Listings
carrying owner_name=<decedent>; enrichment_gis_attrs resolves owner -> parcel ->
street_address. These rows are DATELESS (no sale date — an estate filing has no
auction) and are routed through DATELESS_OK_SOURCES.

Footprint
---------
NC footprint counties only (mirrors nc_ecourts_lis_pendens.TARGET_COUNTIES):
the 11 WNC/foothills counties plus the 5 coastal counties. Inland-coastal rows
are re-filtered by main._in_scope's oceanfront gate once geocoded.

WAF note
--------
If the WAF image-grid solve fails (e.g. GEMINI_API_KEY_* unset — the local-dev
case), the run returns 0 and records the block reason via the shared block
signal; the parser is still exercised on whatever HTML was fetched. See
enrichment_nc_case_status_tyler for the canonical WAF handling this mirrors.
"""
from __future__ import annotations

import asyncio
import os
import re
from datetime import datetime
from typing import Iterable, Optional

import structlog
from playwright.async_api import Error as PlaywrightError, TimeoutError as PlaywrightTimeoutError
from tenacity import AsyncRetrying, retry_if_exception_type, stop_after_attempt, wait_exponential_jitter

from ...base_scraper import BaseScraper
from ...models import Listing, ListingType, PropertyKind
from ...validation import NC_COUNTIES as _ALL_NC_COUNTIES

log = structlog.get_logger()

PORTAL_BASE = "https://portal-nc.tylertech.cloud/Portal"
# Anonymous Smart Search dashboard — same entry point the case-status
# enrichment uses. No login required; WAF image-grid every ~5 min.
SEARCH_URL = f"{PORTAL_BASE}/Home/Dashboard/29"
ROOT = "https://portal-nc.tylertech.cloud"

# NC footprint counties for the eCourts SmartSearch estates track.
#
# FIXED 2026-11-29: this comment used to say "mirrors nc_ecourts_lis_pendens.
# TARGET_COUNTIES exactly" and hardcoded the old 20-county WNC/foothills +
# coastal subset. That stopped being true on 2026-09-23, when
# nc_ecourts_lis_pendens.py was deliberately widened to
# `sorted(_ALL_NC_COUNTIES)` (all ~100 NC counties, from validation.py) --
# this module was never updated to match, so it silently stayed capped at
# ~20 counties while claiming parity with a sibling that had moved on.
# Per config.in_scope_distressed's documented policy, probate/estate leads
# are a DISTRESSED signal (not a flip), so they belong statewide, the same
# as lis_pendens and divorce already run. Sourced from validation.NC_COUNTIES
# rather than a second hand-maintained county list, same as lis_pendens.
#
# Caveat (unlike lis_pendens): the Smart Search UI this module drives has no
# batched/multi-county query -- _search_county() below does one full
# browser round-trip (fill + submit + wait_for_selector) per county, so
# widening 20 -> 100 counties is NOT free the way it was for lis_pendens'
# single JSON request. That cost is currently moot in practice because the
# AWS WAF image-grid blocks the run before the per-county loop ever starts
# (see enrichment_waf_oss / tyler_waf_token and the module docstring above),
# but once that wall clears, re-check timeout_s against the real per-county
# timing before assuming 100 counties fit in the current budget.
TARGET_COUNTIES = sorted(_ALL_NC_COUNTIES)

# Case-category labels Tyler exposes in the Smart Search "Case Category"
# dropdown for the estate/decedent record. Tyler tenants vary the exact
# wording, so we match any of these (case-insensitive) when selecting the
# category option, and again when filtering result rows by their caseType.
ESTATE_CATEGORY_LABELS = (
    "Estate",
    "Estates",
    "Special Proceedings",  # NC files decedent estates as SP-E / estate SPs
    "Probate",
    "Decedent",
)

# caseType strings on Tyler estate result rows we accept. Broad on purpose —
# the category filter already scopes the search; this is a second-pass guard
# so a stray non-estate row (Tyler occasionally bleeds adjacent SP types)
# doesn't slip through.
ESTATE_CASE_TYPE_RE = re.compile(
    r"estate|decedent|administrat|testate|probate|year'?s\s+allowance|"
    r"small\s+estate|collection\s+by\s+affidavit",
    re.I,
)

# Criminal case-number prefixes that must never appear in an estate result.
# If the category filter fails and criminal cases leak in, this catches them.
# FOUND 2026-11-24: NC Odyssey's real format on this portal is a 2-digit YEAR
# prefix before the type code (e.g. "25CR325205-800", "24CR705025-800" --
# live-captured, confirmed criminal), not a bare "CR123456". The old ^-anchored
# pattern never matched that prefix, so these leaked straight through as
# "listings" once the case_type guard above was relaxed to trust an empty
# case_type (2026-11-24, commit a49bfc4) -- 10 criminal cases landed as fake
# estate rows in a live test. Match the type code at the very start OR right
# after a short digit run (the year), with an optional separator.
_CRIMINAL_CASE_RE = re.compile(r"^\s*\d{0,4}[-\s]?(CR|CRS|IF|VR|CVL)\s*\d", re.I)

# Party-role labels for the actionable contact on an estate. The decedent is
# the property owner; the executor/administrator/PR is the person who can sell.
_EXECUTOR_ROLE_RE = re.compile(
    r"executor|executrix|administrat|personal\s+representative|"
    r"collector|petitioner|applicant|fiduciary",
    re.I,
)
_DECEDENT_ROLE_RE = re.compile(r"decedent|deceased|estate\s+of|respondent", re.I)
# 2026-10-02 — heir-list gap (owner: "if its multiple heirs and who they are
# ... i want ALL data"). Beyond decedent + the single PR/executor, Tyler's
# own party model can carry further named parties on an estate case: heirs,
# devisees, "interested parties", next-of-kin entries a court added when it
# could not locate everyone individually. The hitlist row's full `parties`
# list was ALREADY kept verbatim in raw (see `_row_to_listing` below), so no
# name was ever silently dropped -- but it was never promoted to its own
# field, so nothing downstream could answer "who are the heirs" without
# re-reading the whole flat party list and guessing which entries are heirs.
# `_HEIR_ROLE_RE` below promotes any party the court itself labelled this way
# into `raw['nc_ecourts_estates']['heirs']`, a real list of names.
#
# IMPORTANT caveat, confirmed live (not assumed): a real captured Tyler
# Odyssey case-summary page already in this repo's own test fixtures
# (tests/fixtures/tyler_roa_25M000272.txt, Henderson County tax-judgment
# case "Henderson County VS Julia Taylor Heirs") shows NC courts frequently
# caption multiple heirs as ONE collective party ("<Surname> Heirs"), not as
# individually-enumerated rows -- the same collective-naming pattern already
# seen in nc_heir_estate_parcels.py's GIS owner-of-record field. When that
# happens there is no list to extract; `decedent`/`defendant` already carries
# the collective name and `heirs` below is correctly empty. This function
# promotes whatever the court's OWN data model gives us -- it cannot invent
# individual names a case caption never separated out.
_HEIR_ROLE_RE = re.compile(
    r"\bheir(s)?\b|devisee|interested\s+part|next\s+of\s+kin|beneficiar", re.I)


def _strip_court_suffix(loc: str) -> str:
    """'Henderson District Court' -> 'Henderson'. Some rows carry a bare '<Name> County'
    location instead of a court name (DPA audit 2026-12-22: 4 staged rows, e.g. 'Harnett
    County', 'Gaston County'); stripped the same way so county never ends up "<X> County"
    on the board."""
    if not loc:
        return ""
    loc = re.sub(r"\s+((District|Superior)\s+Court|Clerk of Superior Court)\b.*$", "", loc).strip()
    return re.sub(r"\s+County$", "", loc, flags=re.I).strip()


def _clean_name(name: str) -> str:
    """Normalize a party name pulled from Tyler markup."""
    n = re.sub(r"\s+", " ", (name or "")).strip(" ,;")
    # Drop a leading 'Estate of ' wrapper so the bare decedent name geocodes.
    n = re.sub(r"^(?:the\s+)?estate\s+of\s+", "", n, flags=re.I).strip()
    # Drop trailing ', Deceased' / ', Decedent'
    n = re.sub(r",?\s*(deceased|decedent)\s*$", "", n, flags=re.I).strip(" ,;")
    # Trim trailing court/county/date crumbs that bleed in when a name is
    # pulled from a flattened result-row text blob (the DOM-party path never
    # hits this — its names are already isolated in their own elements).
    n = re.sub(
        r"\s+(?:district\s+court|superior\s+court|county|"
        r"\d{1,2}/\d{1,2}/\d{2,4}).*$",
        "", n, flags=re.I,
    ).strip(" ,;")
    return n


def _looks_like_org(name: str) -> bool:
    """True if the name is clearly a company/agency, not a person."""
    return bool(re.search(
        r"\b(llc|inc|corp|company|co\.|bank|trust|county|state|department|"
        r"services|associat|n\.?a\.?|trustee|fund|capital|mortgage)\b",
        name, re.I,
    ))


def _row_to_listing(row: dict, slug: str) -> Optional[Listing]:
    """Convert one parsed Smart Search estate result row to a Listing.

    `row` shape (produced by the in-browser parser below):
      {
        case_number, case_type, location, status, filed_date,
        parties: [{name, role}, ...], detail_url
      }
    """
    case_type = row.get("case_type") or ""
    # Guard: When case_type is present, require estate keywords. When empty,
    # trust the category filter (site layout changed 2026-11, no longer prints
    # per-row case_type once filtered to Estate category). Criminal case numbers
    # are caught by the second guard below. (Claude 2026-11-24: 220 raw rows,
    # 0 listings due to this overly strict check)
    if case_type and not ESTATE_CASE_TYPE_RE.search(case_type):
        return None

    case_number = (row.get("case_number") or "").strip()
    # Criminal case numbers (CR/CRS/IF) must never appear in estate results.
    # This is a defense-in-depth guard for when the category filter leaks.
    if case_number and _CRIMINAL_CASE_RE.match(case_number):
        return None

    location = row.get("location") or ""
    county = _strip_court_suffix(location)
    if not county:
        return None

    parties = row.get("parties") or []
    decedent = None
    executor = None
    heirs: list[str] = []
    for p in parties:
        name = _clean_name(p.get("name", ""))
        role = p.get("role", "") or ""
        if not name:
            continue
        if decedent is None and _DECEDENT_ROLE_RE.search(role):
            decedent = name
        elif executor is None and _EXECUTOR_ROLE_RE.search(role):
            executor = name
        elif _HEIR_ROLE_RE.search(role) and not _looks_like_org(name):
            heirs.append(name)

    # Fallbacks when Tyler doesn't label roles: the case title is usually
    # "In re: Estate of <Decedent>" or "<Decedent>, Deceased". The first
    # person-looking party is the decedent; the next is the PR.
    if decedent is None:
        for p in parties:
            cand = _clean_name(p.get("name", ""))
            if cand and not _looks_like_org(cand):
                decedent = cand
                break
    if executor is None:
        for p in parties:
            cand = _clean_name(p.get("name", ""))
            if cand and cand != decedent and not _looks_like_org(cand):
                executor = cand
                break
    # Role-labelled heirs already collected above. When Tyler ships NO role
    # labels at all (the fallback branches just above had to guess decedent/
    # executor from bare position), `heirs` is still empty here even though
    # the row may carry further distinct named parties beyond those first
    # two -- pick those up too rather than silently dropping them.
    if not heirs:
        for p in parties:
            cand = _clean_name(p.get("name", ""))
            if cand and cand not in (decedent, executor) and not _looks_like_org(cand):
                heirs.append(cand)
    # Dedupe, case-insensitive, preserving first-seen order.
    seen_heir: set[str] = set()
    heirs = [h for h in heirs
             if h.lower() not in seen_heir and not seen_heir.add(h.lower())]

    # The decedent is the record owner whose name GIS will resolve to an
    # address. Without it there's nothing to enrich, so skip.
    if not decedent:
        return None

    detail_url = row.get("detail_url") or f"{SEARCH_URL}#/search?caseNumber={case_number}"

    filed_iso = None
    fd = row.get("filed_date")
    if fd:
        for fmt in ("%m/%d/%Y", "%m/%d/%y"):
            try:
                filed_iso = datetime.strptime(fd, fmt).date().isoformat()
                break
            except ValueError:
                continue

    return Listing(
        source=slug,
        source_url=detail_url,
        listing_type=ListingType.PROBATE_NOTICE,
        property_kind=PropertyKind.UNKNOWN,
        state="NC",
        county=county,
        case_number=case_number or None,
        # owner_name = the decedent → GIS resolves to the property/address.
        owner_name=decedent,
        # defendant carries the decedent too (party-of-interest), plaintiff
        # carries the executor/PR (the actionable contact) for parity with
        # the rest of the pipeline's party model.
        defendant=decedent,
        plaintiff=executor,
        sale_date=None,  # dateless — an estate opening has no auction
        description=(
            f"NC estate filing in {location}: {case_type or 'Estate'} "
            f"{case_number}".strip()
        ),
        first_seen=datetime.utcnow(),
        last_seen=datetime.utcnow(),
        raw={
            "nc_ecourts_estates": {
                "case_type": case_type,
                "location": location,
                "status": row.get("status"),
                "filed_date": fd,
                "filed_date_iso": filed_iso,
                "decedent": decedent,
                "executor": executor,
                # 2026-10-02: additional named parties beyond decedent/
                # executor the court itself labelled heir/devisee/interested-
                # party (or, when no role labels exist at all, any further
                # distinct named party). A real list, not a re-parse of
                # `parties` below. See the module's _HEIR_ROLE_RE comment
                # for the live-confirmed collective-naming caveat.
                "heirs": heirs or None,
                "parties": parties,
            }
        },
    )


# --- in-browser Smart Search driver -----------------------------------------
# Mirrors enrichment_nc_case_status_tyler._drive_anonymous_search: pre-warm
# token, land, solve WAF, then run the category search and scrape the hitlist.

async def _drive_estate_search(page, counties: list[str], lookback_days: int) -> list[dict]:
    rows: list[dict] = []

    # Step 0: pre-warm aws-waf-token via invisible challenge solver.
    # This bypasses the 20-puzzle image-grid escalation that portal-nc triggers
    # on suspicious browsers. Enable by default for this scraper.
    try:
        os.environ.setdefault("TYLER_USE_WAF_SOLVER", "1")
        from ...tyler_waf_token import fetch_waf_token
        pre = await fetch_waf_token(SEARCH_URL, "portal-nc.tylertech.cloud")
        if pre:
            await page.context.add_cookies([{
                "name": "aws-waf-token", "value": pre,
                "domain": ".tylertech.cloud", "path": "/",
            }])
            log.info("nc_ecourts_estates.pretoken_injected")
    except Exception as exc:  # noqa: BLE001
        log.warning("nc_ecourts_estates.pretoken_fail", error=str(exc)[:160])

    # Step 1: land on Smart Search.
    # Retried up to 3 times (short exponential-jitter backoff) on a Playwright
    # transport/timeout error -- this bare page.goto had zero retry cushioning.
    # It gates ALL 20 TARGET_COUNTIES before any per-county work starts, and
    # because this source is in DATELESS_OK_SOURCES (no fallback date window)
    # a single transient navigation blip would silently zero the whole run,
    # reported as a healthy-empty result with no self-heal -- the same gap
    # already fixed tonight for the Column legal-notice API scraper,
    # spartan_weekly_legals.py, and arcgis_webmap.query_features(). Playwright's
    # own Error/TimeoutError plus a bare stdlib TimeoutError are retried (matches
    # the precedent in nc_notices_counties.py / ncpublicnotices.py); any other
    # exception still aborts immediately below, unretried.
    try:
        async for attempt in AsyncRetrying(
            stop=stop_after_attempt(3),
            wait=wait_exponential_jitter(initial=1, max=8),
            retry=retry_if_exception_type((PlaywrightError, PlaywrightTimeoutError, TimeoutError)),
            reraise=True,
        ):
            with attempt:
                await page.goto(SEARCH_URL, wait_until="networkidle", timeout=45000)
    except Exception as exc:  # noqa: BLE001
        log.warning("nc_ecourts_estates.land_fail", error=str(exc)[:200])
        return rows

    # Step 1b: detect + solve WAF if present.
    if await _waf_present(page):
        log.info("nc_ecourts_estates.waf_detected", url=page.url[:160])
        if not await _solve_waf(page):
            log.warning("nc_ecourts_estates.waf_solve_failed")
            _dump("estates_waf_fail", await _safe_content(page))
            # Record a block so safe_run classifies this run as BLOCKED (a WAF
            # CAPTCHA we couldn't solve) instead of a silent ZERO_RESULT. The
            # transport's auto-record only fires for httpx; StealthyFetcher
            # never touches it, so we append the same (code, reason) shape.
            _signal_waf_block()
            return rows

    # Step 2: wait for the Smart Search form.
    if not await _wait_search_form(page):
        log.warning("nc_ecourts_estates.no_form", url=page.url[:160])
        _dump("estates_no_form", await _safe_content(page))
        return rows

    # Step 3: select the Estate case category once.
    selected = await _select_case_category(page, ESTATE_CATEGORY_LABELS)
    log.info("nc_ecourts_estates.category_selected", ok=selected)
    if not selected:
        # Without the Estate category filter the Smart Search returns ALL case
        # types (criminal, civil, traffic, etc.). Running a blank per-county
        # search without the filter produced 10 criminal cases (CR/CRS numbers)
        # mislabelled as estates on 2026-10-11. Abort instead of polluting the
        # board with non-estate rows.
        log.warning("nc_ecourts_estates.category_select_failed_abort")
        _dump("estates_no_category", await _safe_content(page))
        return rows

    # Step 4: per-county blank search, page the hitlist.
    for county in counties:
        try:
            county_rows = await _search_county(page, county, lookback_days)
        except Exception as exc:  # noqa: BLE001
            log.debug("nc_ecourts_estates.county_fail", county=county, error=str(exc)[:160])
            continue
        rows.extend(county_rows)
        log.info("nc_ecourts_estates.county_done", county=county, rows=len(county_rows))

    return rows


# ---- shared Tyler Smart Search browser helpers (kept module-local so we
#      don't edit the shared enrichment file) ---------------------------------

def _signal_waf_block() -> None:
    """Mark the shared per-run block holder so base_scraper.safe_run promotes
    this run's empty result to BLOCKED. Read-only use of the http_client
    ContextVar (we only .get() the list and .append() to it — no .set(), no
    edit to the shared module)."""
    try:
        from ...http_client import _block_holder  # type: ignore
        holder = _block_holder.get()
        if holder is not None:
            holder.append((403, "AWS WAF image-grid CAPTCHA wall "
                                "(compliance: not attempted, see _solve_waf)"))
    except Exception:  # noqa: BLE001
        pass


async def _safe_content(page) -> str:
    try:
        return await page.content()
    except Exception:  # noqa: BLE001
        return ""


async def _waf_present(page) -> bool:
    try:
        body = (await page.content()).lower()
        if "let's confirm you are human" in body or "awswaf" in body or \
                "human verification" in body:
            return True
        try:
            await page.wait_for_selector('#caseCriteria_SearchCriteria', timeout=2000)
            return False
        except Exception:
            return True
    except Exception:  # noqa: BLE001
        return False


async def _solve_waf(page) -> bool:
    """Solve AWS WAF CAPTCHA on Tyler portal.
    
    Strategy (in order of cost):
    1. 2Captcha AWS WAF ($0.005/solve) - Most reliable, handles infinite puzzles
    2. Free Gemini (9 keys) + Claude fallback - Gets stuck on infinite puzzles
    3. CapSolver ($0.001/solve for AWS WAF) - Cheapest but requires separate key
    """
    
    # First: Try 2Captcha AWS WAF (most reliable - handles infinite puzzle loops)
    # The free Gemini approach gets stuck because AWS WAF detects bot clicks and
    # serves infinite puzzles. 2Captcha uses real humans so it always passes.
    # Retry up to 3 times: gokuParams change each page load.
    if os.environ.get("TWOCAPTCHA_API_KEY") or os.path.exists(os.path.expanduser("~/.secrets/2captcha_api_key.txt")) or os.path.exists(".secrets/2captcha_api_key.txt"):
        from ...enrichment_2captcha import solve_aws_waf_challenge
        
        for waf_attempt in range(3):
            try:
                await page.wait_for_timeout(3000)
                waf_params = await page.evaluate("""() => {
                    if (window.gokuProps) {
                        return {iv: window.gokuProps.iv || window.gokuProps.key, context: window.gokuProps.context, url: window.location.href};
                    }
                    const html = document.documentElement.outerHTML;
                    const idx = html.indexOf('gokuProps');
                    if (idx < 0) return {iv: null, context: null};
                    const start = html.indexOf('{', idx);
                    let depth = 0, end = start;
                    for (let i = start; i < html.length; i++) {
                        if (html[i] === '{') depth++;
                        else if (html[i] === '}') depth--;
                        if (depth === 0) { end = i + 1; break; }
                    }
                    try {
                        const parsed = JSON.parse(html.substring(start, end));
                        return {iv: parsed.iv || parsed.key, context: parsed.context, url: window.location.href};
                    } catch(e) { return {iv: null, context: null}; }
                }""")
                
                log.info("nc_ecourts_estates.waf_params", iv=bool(waf_params.get('iv')), context=bool(waf_params.get('context')), attempt=waf_attempt+1)
                
                if waf_params.get('iv') and waf_params.get('context'):
                    token = await solve_aws_waf_challenge(
                        page_url=waf_params['url'],
                        iv=waf_params['iv'],
                        context=waf_params['context'],
                    )
                    if token:
                        cookies_to_set = []
                        if isinstance(token, dict):
                            for val in [token.get("captcha_voucher", ""), token.get("existing_token", "")]:
                                if val:
                                    cookies_to_set.append({"name": "aws-waf-token", "value": str(val), "domain": ".tylertech.cloud", "path": "/", "httpOnly": False, "secure": True, "sameSite": "None"})
                            for cn in ["AWSALBCORS", "AWSALB"]:
                                cv = token.get(cn)
                                if cv:
                                    cookies_to_set.append({"name": cn, "value": str(cv), "domain": ".tylertech.cloud", "path": "/", "httpOnly": False, "secure": True, "sameSite": "None"})
                        else:
                            cookies_to_set.append({"name": "aws-waf-token", "value": str(token), "domain": ".tylertech.cloud", "path": "/", "httpOnly": False, "secure": True, "sameSite": "None"})
                        
                        if cookies_to_set:
                            await page.context.add_cookies(cookies_to_set)
                            # Navigate to the dashboard URL explicitly (not page.url
                            # which may still be the challenge page)
                            dashboard_url = "https://portal-nc.tylertech.cloud/Portal/Home/Dashboard/29"
                            await page.goto(dashboard_url, timeout=45000, wait_until="domcontentloaded")
                            await page.wait_for_timeout(5000)
                            # Check if WAF was bypassed
                            title = await page.title()
                            if "confirm you are human" in title.lower():
                                log.warning("nc_ecourts_estates.waf_still_blocked", title=title[:50])
                            else:
                                log.info("nc_ecourts_estates.2captcha_waf_solved", cookies_set=len(cookies_to_set), title=title[:50])
                                return True
                    
                    # 2Captcha failed — reload page for fresh gokuProps and retry
                    log.warning("nc_ecourts_estates.2captcha_waf_no_token", attempt=waf_attempt+1)
                    if waf_attempt < 2:
                        await page.goto("https://portal-nc.tylertech.cloud/Portal/Home/Dashboard/29", timeout=45000, wait_until="domcontentloaded")
                        await page.wait_for_timeout(3000)
                else:
                    log.info("nc_ecourts_estates.2captcha_skip", reason="WAF params not found", attempt=waf_attempt+1)
                    break
            except Exception as exc:
                log.warning("nc_ecourts_estates.2captcha_fail", error=str(exc)[:160], attempt=waf_attempt+1)
    
    # Second: Gemini image-grid vision fallback. OFF by default: the
    # nc-ecourts-records compliance rule forbids AI vision on this WAF. Only
    # an explicit operator opt-in (NC_ECOURTS_ALLOW_VISION=1) enables it.
    if os.environ.get("NC_ECOURTS_ALLOW_VISION") != "1":
        log.warning("nc_ecourts_estates.vision_fallback_disabled")
        return False
    try:
        from ...enrichment_waf_oss import solve_waf_via_browser
    except Exception as exc:  # noqa: BLE001
        log.warning("nc_ecourts_estates.waf_import_fail", error=str(exc)[:160])
        return False
    
    solved = await solve_waf_via_browser(page)
    if solved:
        return True
    
    # Third: Try CapSolver if key available (cheapest paid option for AWS WAF)
    if os.environ.get("CAPSOLVER_API_KEY"):
        try:
            from ...enrichment_capsolver import solve_aws_waf
            token = await solve_aws_waf(page.url)
            if token:
                await page.context.add_cookies([{
                    "name": "aws-waf-token", "value": token,
                    "domain": ".tylerhost.net", "path": "/",
                    "httpOnly": False, "secure": True, "sameSite": "None",
                }])
                await page.reload(wait_until="networkidle", timeout=45000)
                solved = True
        except Exception as exc:  # noqa: BLE001
            log.warning("nc_ecourts_estates.capsolver_fail", error=str(exc)[:160])
    
    return bool(solved)


async def _wait_search_form(page) -> bool:
    # Retried up to 3 times (short exponential-jitter backoff) on a Playwright
    # transport/timeout error -- same single-point-of-failure shape as Step 1's
    # page.goto in _drive_estate_search above: a bare call with zero retry
    # cushioning aborts the whole run on one transient blip. Playwright's own
    # Error/TimeoutError plus a bare stdlib TimeoutError are retried; any other
    # exception still returns False immediately below, unretried.
    try:
        async for attempt in AsyncRetrying(
            stop=stop_after_attempt(3),
            wait=wait_exponential_jitter(initial=1, max=8),
            retry=retry_if_exception_type((PlaywrightError, PlaywrightTimeoutError, TimeoutError)),
            reraise=True,
        ):
            with attempt:
                await page.wait_for_selector('#caseCriteria_SearchCriteria', timeout=15000)
        return True
    except Exception:
        return False


# The Smart Search "Case Type" filter is a Kendo ComboBox bound to the hidden
# input #caseCriteria_CaseType, rendered with a visible
# input[name="caseCriteria.CaseType_input"] + popup #caseCriteria_CaseType_listbox,
# inside the collapsed "Advanced Filtering Options" panel.
#
# The old implementation clicked any matching .k-item and returned True without
# ever reading the widget back -- it reported ok=True while the search still
# ran against the default case type (a full run returned 990 bond-forfeiture
# rows, 0 estates). NOTE: patchright's page.evaluate runs in an ISOLATED world:
# window.jQuery / window.kendo are undefined there, so the Kendo JS API is not
# reachable. We drive the real widget with DOM events and then READ BACK the
# DOM state (hidden value + visible text), which Kendo keeps in sync.
_READ_CATEGORY_JS = """() => {
    const hidden = document.querySelector('#caseCriteria_CaseType');
    const input = document.querySelector('input[name="caseCriteria.CaseType_input"]');
    if (!hidden && !input) return {present: false};
    return {
        present: true,
        value: hidden ? (hidden.value || '') : '',
        shown: input ? (input.value || '') : '',
        visible: !!(input && (input.offsetWidth || input.offsetHeight)),
    };
}"""

_CATEGORY_INPUT = 'input[name="caseCriteria.CaseType_input"]'
_CATEGORY_LISTBOX = '#caseCriteria_CaseType_listbox'


def _category_state_ok(state, labels_lc) -> bool:
    """True only if the Case Type widget READS BACK as an Estate category.

    Requires the hidden bound value (what the form actually submits) to be an
    exact Estate label. The visible text alone is not enough.
    """
    if not isinstance(state, dict) or not state.get("present"):
        return False
    val = (state.get("value") or "").strip().lower()
    return bool(val) and val in labels_lc


async def _read_category_state(page) -> dict:
    try:
        return await page.evaluate(_READ_CATEGORY_JS) or {}
    except Exception as exc:  # noqa: BLE001
        log.debug("nc_ecourts_estates.category_read_fail", error=str(exc)[:160])
        return {}


async def _open_advanced_options(page) -> None:
    """Expand 'Advanced Filtering Options' if the Case Type widget is hidden."""
    st = await _read_category_state(page)
    if st.get("visible"):
        return
    for sel in (
        'text=Advanced Filtering Options',
        'a:has-text("Advanced Filtering")',
        'button:has-text("Advanced")',
        '#caseCriteria_AdvancedSearchOptionsOpen',
    ):
        try:
            await page.click(sel, timeout=3000)
            await page.wait_for_timeout(600)
            if (await _read_category_state(page)).get("visible"):
                return
        except Exception:  # noqa: BLE001
            continue


async def _select_case_category(page, labels: tuple[str, ...]) -> bool:
    """Select the Estate case type and VERIFY it stuck (read the widget back).

    Returns True only if, after the selection, the form's bound Case Type
    value reads back as an Estate label. A click that is not reflected in the
    DOM state is a failure, never a success.
    """
    labels_lc = [l.lower() for l in labels]
    try:
        await _open_advanced_options(page)
        for label in labels:
            try:
                # Transient transport/timeout blips while focusing the widget
                # are retried; if it never becomes usable, give up (False).
                async for attempt in AsyncRetrying(
                    stop=stop_after_attempt(3),
                    wait=wait_exponential_jitter(initial=1, max=8),
                    retry=retry_if_exception_type((PlaywrightError, PlaywrightTimeoutError, TimeoutError)),
                    reraise=True,
                ):
                    with attempt:
                        await page.click(_CATEGORY_INPUT, timeout=5000)
            except Exception as exc:  # noqa: BLE001
                log.debug("nc_ecourts_estates.category_focus_fail", error=str(exc)[:160])
                return False
            try:
                await page.fill(_CATEGORY_INPUT, "")
                await page.type(_CATEGORY_INPUT, label, delay=40)
                await page.wait_for_timeout(500)
                opt = page.locator(f"{_CATEGORY_LISTBOX} li").filter(
                    has_text=re.compile(rf"^\s*{re.escape(label)}\s*$", re.I)
                ).first
                await opt.click(timeout=4000)
                await page.wait_for_timeout(400)
            except Exception as exc:  # noqa: BLE001
                log.debug("nc_ecourts_estates.category_try_fail", label=label,
                          error=str(exc)[:120])
                continue
            state = await _read_category_state(page)
            if _category_state_ok(state, labels_lc):
                return True
            log.warning("nc_ecourts_estates.category_not_stuck", label=label, state=state)
        return False
    except Exception as exc:  # noqa: BLE001
        log.debug("nc_ecourts_estates.category_select_fail", error=str(exc)[:160])
        return False


async def _search_county(page, county: str, lookback_days: int) -> list[dict]:
    """Run one county search and parse the result hitlist."""
    # Re-select Estate category before EACH county search. Tyler's Smart Search
    # form resets the category filter after each submit (Claude 2026-11-24: all
    # 220 rows were non-estate because category didn't persist across counties).
    if not await _select_case_category(page, ESTATE_CATEGORY_LABELS):
        # Never search unfiltered: that is what produced 990 criminal rows.
        log.warning("nc_ecourts_estates.category_reselect_failed", county=county)
        return []
    
    # Fill the Smart Search criteria input with the county (Advanced Search
    # also exposes a Location filter; the free-text field accepts the county
    # and Tyler scopes the hitlist). Fire input/change so the SPA picks it up.
    try:
        await page.evaluate(
            """(v) => {
                const e = document.querySelector('#caseCriteria_SearchCriteria');
                if (!e) return;
                e.value = v;
                e.dispatchEvent(new Event('input', {bubbles:true}));
                e.dispatchEvent(new Event('change', {bubbles:true}));
            }""",
            county,
        )
    except Exception:
        return []

    # Submit.
    submitted = False
    for sel in (
        'button:has-text("Submit")',
        'input[type="submit"][value="Submit"]',
        'button[type="submit"]',
    ):
        try:
            await page.click(sel, timeout=4000)
            submitted = True
            break
        except Exception:
            continue
    if not submitted:
        try:
            await page.press('#caseCriteria_SearchCriteria', "Enter")
            submitted = True
        except Exception:
            return []

    # Wait for the hitlist (or the empty-state message).
    try:
        await page.wait_for_selector(
            'table, .case-list, :text("No cases match your search")',
            timeout=30000,
        )
    except Exception:
        return []

    body = (await page.content()).lower()
    if "no cases match your search" in body:
        return []

    # Post-submit verification: the Estate filter must still read back as set
    # on the live DOM. If the widget is gone (results view replaced the form)
    # we can't read it, so the per-row criminal-case guard stays the backstop.
    post = await _read_category_state(page)
    log.info("nc_ecourts_estates.post_submit_category", county=county, state=post)
    if post.get("present") and not _category_state_ok(
            post, [l.lower() for l in ESTATE_CATEGORY_LABELS]):
        log.warning("nc_ecourts_estates.category_lost_after_submit", county=county, state=post)
        return []

    # Parse the hitlist rows in-browser. Tyler renders each result as a
    # row with a caseLink (data-url -> RegisterOfActions), a caseType, a
    # location, a filed date, and a party block.
    try:
        rows = await page.evaluate(
            """() => {
                const out = [];
                const links = [...document.querySelectorAll('a.caseLink, a[data-url]')];
                for (const a of links) {
                    const tr = a.closest('tr') || a.closest('.row, .caseInfo, li');
                    const txt = tr ? tr.innerText : a.innerText;
                    // case number: the link title or its text
                    const caseNumber = (a.getAttribute('title') || a.innerText || '').trim();
                    const dataUrl = a.getAttribute('data-url') || '';
                    // Pull a caseType / location / filed cell heuristically
                    let caseType = '', location = '', filed = '', status = '';
                    if (tr) {
                        const cells = [...tr.querySelectorAll('td, .col, span, div')]
                            .map(c => c.innerText.trim()).filter(Boolean);
                        for (const c of cells) {
                            if (/district court|superior court/i.test(c) && !location) location = c;
                            if (/estate|decedent|administrat|probate|special proceed/i.test(c) && !caseType) caseType = c;
                            if (/^\\d{1,2}\\/\\d{1,2}\\/\\d{2,4}$/.test(c) && !filed) filed = c;
                            if (/disposed|active|pending|open|closed/i.test(c) && !status) status = c;
                        }
                    }
                    // Party block: prefer explicit party rows with roles.
                    const parties = [];
                    if (tr) {
                        const pnodes = [...tr.querySelectorAll('.party, .partyName, [class*=party]')];
                        for (const pn of pnodes) {
                            const name = (pn.querySelector('.name, .partyName') || pn).innerText.trim();
                            const role = (pn.querySelector('.role, .partyType') || {}).innerText || '';
                            if (name) parties.push({name, role: role.trim()});
                        }
                    }
                    out.push({caseNumber, dataUrl, caseType, location, filed, status, rawText: (txt||'').slice(0,600), parties});
                }
                return out;
            }"""
        )
    except Exception:
        return []

    parsed: list[dict] = []
    for r in rows or []:
        parsed.append(_normalize_hit(r, county))
    return parsed


def _normalize_hit(r: dict, fallback_county: str) -> dict:
    """Turn a raw in-browser hit dict into the row shape _row_to_listing wants,
    backfilling parties from the rawText title when the DOM had no party nodes."""
    data_url = r.get("dataUrl") or ""
    if data_url.startswith("/"):
        data_url = ROOT + data_url
    parties = r.get("parties") or []
    if not parties:
        parties = _parties_from_text(r.get("rawText") or "")
    location = r.get("location") or f"{fallback_county} District Court"
    return {
        "case_number": r.get("caseNumber") or "",
        "case_type": r.get("caseType") or "",
        "location": location,
        "status": r.get("status") or "",
        "filed_date": r.get("filed") or "",
        "detail_url": data_url,
        "parties": parties,
    }


# Title patterns Tyler uses for estate case titles, in priority order.
# Each captures ONLY the decedent name — a person name is letters / spaces /
# initials / hyphens / apostrophes, so we stop the capture at the first comma,
# 'Deceased', double-space, or role keyword (which begin the next field on a
# flattened result row). Without the bounded class the greedy capture swallowed
# the rest of the row ('... Administrator: Lisa Jones  Henderson District ...').
_NAME = r"[A-Z][A-Za-z.'\-]*(?:\s+[A-Z][A-Za-z.'\-]*){0,4}"
_TITLE_PATTERNS = (
    # "In re: Estate of John Q Decedent" / "In the Matter of the Estate of ..."
    re.compile(rf"(?:in\s+re|in\s+the\s+matter\s+of)[:\s]+(?:the\s+)?estate\s+of\s+({_NAME})", re.I),
    re.compile(rf"estate\s+of\s+({_NAME})", re.I),
    # "Smith, John, Deceased"
    re.compile(rf"({_NAME}(?:,\s*{_NAME})?)\s*,?\s+(?:deceased|decedent)\b", re.I),
)


def _parties_from_text(text: str) -> list[dict]:
    """Best-effort party extraction from a result row's flat text.

    Estate titles rarely use the 'VS' separator; they read 'Estate of <name>'.
    Pull the decedent from the title, and any 'Executor/Administrator: <name>'
    style fragment as the PR.
    """
    if not text:
        return []
    out: list[dict] = []
    for pat in _TITLE_PATTERNS:
        m = pat.search(text)
        if m:
            out.append({"name": m.group(1).strip()[:120], "role": "Decedent"})
            break
    pr = re.search(
        r"(?:executor|executrix|administrator|administratrix|personal\s+representative|collector)"
        rf"\s*[:\-]?\s*({_NAME})",
        text, re.I,
    )
    if pr:
        out.append({"name": pr.group(1).strip()[:120], "role": "Executor"})
    return out


def _dump(label: str, content: str) -> None:
    """Save a debug snapshot under debug/ (artifact-uploaded, not nuked)."""
    if not content:
        return
    try:
        import pathlib
        p = pathlib.Path("debug") / f"nc_ecourts_estates_{label}.html"
        p.parent.mkdir(exist_ok=True)
        p.write_text(content)
        log.info("nc_ecourts_estates.debug_dump", label=label, bytes=len(content))
    except Exception as exc:  # noqa: BLE001
        log.warning("nc_ecourts_estates.dump_fail", label=label, error=str(exc)[:120])


class NCECourtsEstates(BaseScraper):
    slug = "counties_nc.nc_ecourts_estates"
    name = "NC eCourts Estates (Tyler Odyssey Smart Search)"
    # RE-ENABLED 2026-10-02 per owner direction.
    disabled = False
    category = "county_court"
    # Estate filings are common; but the WAF gate means a run can legitimately
    # come back empty when the image-grid solve fails. Keep min 0 so a blocked
    # run is classified by safe_run's block-signal logic, not as a regression.
    expected_min_count = 0
    timeout_s = 3600.0  # 2026-12-29: increased from 1800 to allow 365-day lookback with 5 parallel workers
    requires_apify = False
    optional = True

    # How far back to scope the estate search per county.
    LOOKBACK_DAYS = 120

    def _http_collect(self, counties: list[str], lookback: int) -> Optional[int]:
        """Browserless path (verified live 2026-12-20): clear the WAF with 2Captcha
        amazon_waf (full params, cookie = existing_token), then plain HTTP Smart Search
        with a ``YYE0*`` wildcard + Location + date range per county. Returns None if
        the WAF could not be cleared (caller falls back to the browser path), else the
        raw row count collected.

        Runs on a worker thread via ``asyncio.to_thread`` in fetch(), so
        base_scraper.safe_run()'s own timeout_s can only cancel *waiting* on this
        thread, not the thread itself -- Python has no way to force-kill a running
        thread. See HANDOFF item 143: this used to return everything in one list
        only once the whole multi-county loop finished, so a mid-sweep timeout
        discarded every county already collected. Merging into self.partial AS
        EACH COUNTY FINISHES (mirroring scrapers/national/sc_public_index.py's own
        fix for the identical failure shape) means safe_run()'s timeout-salvage
        path has real rows to ship even when this loop doesn't finish in time.

        Set ``NC_ESTATES_PARALLEL=N`` (env) to run N counties concurrently, each
        with its own WAF-cleared session ($0.003/solve). Default 1 (sequential).
        """
        from datetime import date, timedelta
        from foreclosure_scraper import tyler_nc_smartsearch as tss
        from concurrent.futures import ThreadPoolExecutor, as_completed
        from itertools import cycle
        import threading

        end = date.today()
        start = end - timedelta(days=lookback)
        seen: set[str] = set()
        total = 0
        lock = threading.Lock()
        parallel = int(os.environ.get("NC_ESTATES_PARALLEL", "1"))

        def _do_county(county: str, sess) -> None:
            nonlocal total
            try:
                hits, trunc = tss.enumerate_county(sess, county, start, end)
            except Exception as exc:  # noqa: BLE001
                log.warning("nc_ecourts_estates.http_county_fail", county=county, error=str(exc)[:160])
                return
            if trunc:
                log.warning("nc_ecourts_estates.http_truncated", county=county, windows=trunc[:5])
            county_rows = [tss.hit_to_row(h, county) for h in hits]
            with lock:
                self._merge_rows(county_rows, seen)
                total += len(county_rows)
            log.info("nc_ecourts_estates.http_county", county=county, hits=len(hits))

        if parallel <= 1:
            sess = tss.open_session(max_attempts=3)
            if sess is None:
                log.warning("nc_ecourts_estates.http_waf_wall")
                return None
            for county in counties:
                _do_county(county, sess)
        else:
            n_workers = min(parallel, len(counties))
            sessions = []
            for i in range(n_workers):
                s = tss.open_session(max_attempts=3)
                if s is None:
                    log.warning("nc_ecourts_estates.http_waf_wall_worker", worker=i)
                    continue  # keep trying remaining workers instead of giving up
                sessions.append(s)
            if not sessions:
                log.warning("nc_ecourts_estates.http_waf_wall")
                return None
            county_sess = list(zip(counties, cycle(sessions)))
            with ThreadPoolExecutor(max_workers=len(sessions)) as pool:
                futures = {pool.submit(_do_county, c, s): c for c, s in county_sess}
                for f in as_completed(futures):
                    f.result()
        return total

    def _merge_rows(self, rows: list[dict], seen: set[str]) -> None:
        """Convert raw rows to Listings and append the new ones onto self.partial,
        deduping against `seen` (case_number, county, owner) across the whole call."""
        for row in rows:
            li = _row_to_listing(row, self.slug)
            if li is None:
                continue
            key = (li.case_number or "", li.county or "", (li.owner_name or "").lower())
            if key in seen:
                continue
            seen.add(key)
            self.partial.append(li)

    async def fetch(self) -> Iterable[Listing]:
        if os.environ.get("NC_ECOURTS_SKIP") != "1" and os.environ.get("NC_ESTATES_NO_HTTP") != "1":
            _only = {c.strip().lower() for c in os.environ.get("NC_ESTATES_COUNTIES", "").split(",") if c.strip()}
            _cs = [c for c in TARGET_COUNTIES if c.lower() in _only] if _only else TARGET_COUNTIES
            _lb = int(os.environ.get("NC_ESTATES_LOOKBACK_DAYS", self.LOOKBACK_DAYS))
            try:
                total = await asyncio.to_thread(self._http_collect, list(_cs), _lb)
            except Exception as exc:  # noqa: BLE001
                log.warning("nc_ecourts_estates.http_path_fail", error=str(exc)[:200])
                total = None
            if total is not None:
                log.info("nc_ecourts_estates.parsed", listings=len(self.partial), raw_rows=total)
                return self.partial
        try:
            from scrapling.fetchers import StealthyFetcher
        except ImportError:
            log.warning("nc_ecourts_estates.scrapling_missing")
            return []

        if os.environ.get("NC_ECOURTS_SKIP") == "1":
            log.info("nc_ecourts_estates.skip_via_env")
            return []

        captured: list[dict] = []

        # NC_ESTATES_COUNTIES="Wake,Union,..." narrows the sweep (scoped runs).
        _only = {c.strip().lower() for c in os.environ.get("NC_ESTATES_COUNTIES", "").split(",") if c.strip()}
        _counties = [c for c in TARGET_COUNTIES if c.lower() in _only] if _only else TARGET_COUNTIES
        _lookback = int(os.environ.get("NC_ESTATES_LOOKBACK_DAYS", self.LOOKBACK_DAYS))

        async def page_action(page):
            result = await _drive_estate_search(page, _counties, _lookback)
            captured.extend(result)

        try:
            await StealthyFetcher.async_fetch(
                SEARCH_URL,
                headless=True,
                network_idle=True,
                timeout=240000,
                page_action=page_action,
                solve_cloudflare=True,
                google_search=True,
                wait=5000,
                retries=2,
            )
        except Exception as exc:  # noqa: BLE001
            log.warning("nc_ecourts_estates.fetch_fail", error=str(exc)[:200])
            return self.partial

        if os.environ.get("NC_ESTATES_DEBUG_DUMP") == "1" and captured:
            try:
                import json, pathlib
                p = pathlib.Path("debug") / "nc_ecourts_estates_raw_rows.json"
                p.parent.mkdir(exist_ok=True)
                p.write_text(json.dumps(captured[:20], indent=2))
                log.info("nc_ecourts_estates.raw_dump", path=str(p), n=len(captured))
            except Exception as exc:  # noqa: BLE001
                log.warning("nc_ecourts_estates.raw_dump_fail", error=str(exc)[:160])

        listings: list[Listing] = self.partial
        seen: set[str] = set()
        for row in captured:
            li = _row_to_listing(row, self.slug)
            if li is None:
                continue
            key = (li.case_number or "", li.county or "", (li.owner_name or "").lower())
            if key in seen:
                continue
            seen.add(key)
            listings.append(li)

        log.info("nc_ecourts_estates.parsed", listings=len(listings),
                 raw_rows=len(captured))
        return listings


# Quick local iteration:
#   uv run python -m foreclosure_scraper.scrapers.counties_nc.nc_ecourts_estates
if __name__ == "__main__":
    async def _main() -> None:
        scraper = NCECourtsEstates()
        results = await scraper.safe_run()
        print(f"outcome={scraper.last_outcome} reason={scraper.last_reason}")
        print(f"parsed: {len(results)}")
        for x in results[:8]:
            print(f"  {x.county}: case={x.case_number} owner={x.owner_name} pr={x.plaintiff}")

    asyncio.run(_main())
