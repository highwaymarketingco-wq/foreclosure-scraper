"""SC Public Index — bulk name-indexed court-records source (7 Upstate counties).

The state-wide SC Judicial Public Index lives at
``https://publicindex.sccourts.org/<County>/PublicIndex/`` with one ASP.NET
WebForms instance per county. SC's portal exposes a legitimate front-end
**empty-name search**: when a *Filing Date range* is supplied, the Last Name /
First Name fields may be left blank and the server returns every case filed in
that window for the chosen court + case type. That is a designed feature of the
public-records front end (a date-bounded docket browse), not a bypass.

This scraper sweeps the 7 Upstate SC core counties (Spartanburg, Anderson,
Pickens, Oconee, Cherokee, Union, Laurens) over a recent filing window for the
**civil (Common Pleas)** and **criminal (General Sessions / Criminal-Clerk)**
case types. Both are name-indexed distress signals: the Common Pleas defendant
is the debtor/owner being sued (judgments, debt collection, foreclosure,
partition); the General Sessions defendant is an individual with an active
criminal matter (a known motivated-seller correlate). Rows carry the party name
but no address — the downstream owner->property resolver / GIS backfill attaches
the parcel.

WHY A STEALTH BROWSER (not pure httpx) -- recon finding 2026-06-30
-----------------------------------------------------------------
The disclaimer landing page itself loads fine over curl_cffi (status 200,
``__VIEWSTATE`` + ``ButtonAccept`` present). But accepting the disclaimer
redirects to ``PISearch.aspx``, which every one of the 7 counties serves behind
an **F5 Distributed Cloud / Shape "Client Challenge"** (the ``/_fs-ch-.../``
script bundle, ``<title>Client Challenge</title>``). That challenge requires
executing obfuscated browser-fingerprinting JS to mint a clearance cookie before
the search form renders — curl_cffi presents a perfect TLS fingerprint but cannot
run the JS, so the pure-postback path is NOT viable. We do not defeat the
challenge: Scrapling's ``StealthyFetcher`` is a *real* stealth browser that runs
the page's own JS exactly as a human's Chrome would (no solver, no token forgery,
no login). This is the same proven mechanism the sibling
``sc_public_index_lis_pendens`` scraper uses; this module differs by doing the
broad empty-name civil+criminal sweep rather than the CP-Foreclosure-420 filter.

DISCOVERED FORM (live-verified Spartanburg, 2026-06-30)
-------------------------------------------------------
* Disclaimer accept: ``ctl00$ContentPlaceHolder1$ButtonAccept`` (POST -> redirect
  to PISearch.aspx).
* Court Type:  ``ContentPlaceHolder1_DropDownListCourtType``
    ``G``=Circuit Court, ``M``=Masters-In-Equity, ``L``=Summary Court, ``' '``=All.
* Case Type:   ``ContentPlaceHolder1_DropDownListCaseTypes``  (trailing spaces real)
    ``'CP  '``=Common Pleas (civil), ``'GS  '``=Criminal-Clerk / General Sessions,
    ``'CR  '``=Criminal, ``'CV  '``=Civil, ``'LP  '``=Lis Pendens.
* Last / First name: ``ContentPlaceHolder1_TextBoxlastName`` /
  ``ContentPlaceHolder1_TextBoxFirstname`` (both left blank for the sweep).
* Date filter type:  ``ContentPlaceHolder1_DropDownListDateFilter`` = ``Filed``.
* Date range:        ``ContentPlaceHolder1_TextBoxDateFrom`` / ``...DateTo`` (mm/dd/YYYY).
* Submit:            ``ContentPlaceHolder1_ButtonSearch``.
* Results grid:      ``table#ContentPlaceHolder1_SearchResults`` (caps at 250 rows),
  columns: Name, Party Type, Case Number, Filed Date, Case Status, Disposition
  Date, Type, Subtype, Judgment #, Court Agency. The plaintiff/defendant pair is
  also on each case cell's ``title="<plaintiff> VS <defendant>"`` attribute.

If StealthyFetcher / its stealth-browser backend is unavailable, or the challenge
isn't cleared, the per-county fetch logs and returns ``[]`` (best-effort).
"""
from __future__ import annotations

import asyncio
import os
import random
import re
from datetime import datetime, timedelta
from typing import Iterable

import structlog
from selectolax.parser import HTMLParser
from tenacity import AsyncRetrying, retry_if_exception_type, stop_after_attempt, wait_exponential_jitter

from ...base_scraper import BaseScraper
from ...enrichment_lis_pendens_resolver import SC_COUNTY_BY_CODE
from ...models import Listing, ListingType, PropertyKind
from ...sc_case_subtype import JUDGMENT_LIEN_SOURCE, classify_sc_subtype

log = structlog.get_logger()

SLUG = "counties_sc.sc_public_index"

# The 7 Upstate SC core counties (per agency core-county focus).
COUNTIES = (
    "Spartanburg",
    "Anderson",
    "Pickens",
    "Oconee",
    "Cherokee",
    "Union",
    "Laurens",
    # Expanded 2026-11-09: operator authorized full SC sweep for distressed-type leads.
    # All 46 SC counties that publish on the same PublicIndex host.
    "Abbeville",
    "Aiken",
    "Allendale",
    "Bamberg",
    "Barnwell",
    "Beaufort",
    "Berkeley",
    "Calhoun",
    "Charleston",
    "Chester",
    "Chesterfield",
    "Clarendon",
    "Colleton",
    "Darlington",
    "Dillon",
    "Dorchester",
    "Edgefield",
    "Fairfield",
    "Florence",
    "Georgetown",
    "Greenville",
    "Greenwood",
    "Hampton",
    "Horry",
    "Jasper",
    "Kershaw",
    "Lancaster",
    "Lee",
    "Lexington",
    "Marion",
    "Marlboro",
    "McCormick",
    "Newberry",
    "Richland",
    "Saluda",
    "Sumter",
    "Williamsburg",
    "York",
)

# (court_type_value, case_type_value, court_system_label) tuples we sweep.
# Trailing spaces in the case-type values are REAL (the <option value> emits them)
# and must be preserved or the dropdown won't match.
SEARCHES = (
    ("G", "CP  ", "Common Pleas"),       # civil — debtor/owner defendants
    ("G", "GS  ", "General Sessions"),   # criminal — individual defendants
    # MEASURED 2026-12-07 (Cherokee dropdown probe): the Public Index exposes NO Domestic
    # Relations / Family Court case type (SC family court records are not online). Circuit
    # Court (G) options: PT, SS, AP, CP, AR, GS, JD (Judgment), LN (Liens), LP, NI, OE.
    # The former "DR  "/"FC  " entries matched no <option>, so the page fell back to ALL case
    # types and mislabeled every row "Domestic Relations"/"Family Court". Replaced with the
    # real distress-relevant types: Judgments and Liens. (LP is the lis_pendens sibling.)
    ("G", "JD  ", "Judgment"),
    ("G", "LN  ", "Liens"),
)

DATE_FILTER_FILED = "Filed"

# How many days back to sweep. 45 default; env-tunable.
LOOKBACK_DAYS = int(os.environ.get("FORECLOSURE_SC_PI_DAYS", "45"))

# Per-county pause to stay polite to the F5 / Shape edge.
_COUNTY_SLEEP_S = float(os.environ.get("FORECLOSURE_SC_PI_COUNTY_SLEEP_S", "2.5"))

# Case-number shapes:
#   Civil Common Pleas:  2026CP4202870  /  2026-CP-42-02870  (CC = county code)
#   Criminal Gen Sess:   2026A4221200064 / 20262581102689 (formats vary by county)
CASE_RE_CP_CLEAN = re.compile(r"\b(\d{4})CP(\d{2})(\d{4,7})\b")
CASE_RE_CP_DASHED = re.compile(r"\b(\d{4})-CP-(\d{2})-(\d{4,7})\b")

# Plaintiff VS Defendant from the case-cell title attribute.
TITLE_VS_RE = re.compile(r"^\s*(.*?)\s+VS\s+(.*?)\s*$", re.IGNORECASE)

# Generic (non-individual) defendant names we should not treat as an owner lead
# — the State is the nominal plaintiff in criminal matters, never the target.
_NON_OWNER_PARTY = re.compile(
    r"\b(state of south carolina|the state|s\.?c\.?\s+dept|department of|"
    r"county of|city of|town of)\b",
    re.IGNORECASE,
)

# 2026-12-22: per-subtype listing-type mapping now lives in classify_sc_subtype
# (sc_case_subtype.py), shared with scrapers/national/sc_public_index.py so the
# two scrapers can never classify the same Case Sub-Type text differently.
_MINOR_SETTLEMENT_SUBTYPE = "minor settlement"
_COMMON_PLEAS = "common pleas"

# The SC courts' own anonymization token for a minor party is a single
# redacted initial followed by the literal word "Minor" (e.g. "A Minor, Tg",
# "H Minor, C") -- never a real surname that happens to contain "Minor" (a
# defendant named "John Lankford Minor Jr" must NOT match; the letter before
# "Minor" there is part of "Lankford", not a lone initial on its own).
_MINOR_TOKEN_RE = re.compile(r"\b[A-Z]\s+Minor\b")
_UNDER_EIGHTEEN_RE = re.compile(r"under eighteen", re.IGNORECASE)


def _names_a_minor(*names: str | None) -> bool:
    for n in names:
        if n and (_MINOR_TOKEN_RE.search(n) or _UNDER_EIGHTEEN_RE.search(n)):
            return True
    return False


def _county_url(county: str) -> str:
    return f"https://publicindex.sccourts.org/{county}/PublicIndex/"


def _format_cp_case(raw: str) -> str:
    """Normalize a Common Pleas case to canonical ``2026-CP-42-02870``;
    leave non-CP (criminal) numbers untouched."""
    raw = (raw or "").strip()
    if CASE_RE_CP_DASHED.search(raw):
        return raw
    m = CASE_RE_CP_CLEAN.search(raw)
    if m:
        yr, cc, idx = m.groups()
        return f"{yr}-CP-{cc}-{idx}"
    return raw


def _county_from_cp_case(case_number: str) -> str | None:
    """Decode venue county from a Common Pleas case-number county code."""
    if not case_number:
        return None
    m = CASE_RE_CP_DASHED.search(case_number) or CASE_RE_CP_CLEAN.search(case_number)
    if not m:
        return None
    return SC_COUNTY_BY_CODE.get(m.group(2))


def _build_page_action(court_type: str, case_type: str,
                       date_from_str: str | None = None,
                       date_to_str: str | None = None):
    """Return an async ``page_action(page)`` that passes the disclaimer and
    drives the empty-name + date-range search for one court/case-type.

    When *date_from_str* / *date_to_str* are supplied (``mm/dd/YYYY``) the
    search is narrowed to that sub-window; otherwise the full LOOKBACK_DAYS
    range is used (backward-compatible).
    """
    today = datetime.utcnow()
    if date_from_str and date_to_str:
        date_from = date_from_str
        date_to = date_to_str
    else:
        date_to = today.strftime("%m/%d/%Y")
        date_from = (today - timedelta(days=LOOKBACK_DAYS)).strftime("%m/%d/%Y")

    async def fill_form(page):  # type: ignore[no-untyped-def]
        # Wait for either the disclaimer Accept button or the search form.
        try:
            await page.wait_for_selector(
                "input#ContentPlaceHolder1_ButtonAccept, "
                "select#ContentPlaceHolder1_DropDownListCourtType",
                timeout=25000,
                state="attached",
            )
        except Exception as exc:  # noqa: BLE001
            log.warning("scpi_bulk.wait_landing_failed", error=str(exc)[:200])
            return page

        # Accept the public-records-use disclaimer if present.
        accept_present = await page.evaluate(
            "() => !!document.getElementById('ContentPlaceHolder1_ButtonAccept')"
        )
        if accept_present:
            try:
                from playwright.async_api import TimeoutError as PWTimeout

                try:
                    async with page.expect_navigation(timeout=30000):
                        await page.add_script_tag(
                            content=(
                                "(function(){var b=document.getElementById("
                                "'ContentPlaceHolder1_ButtonAccept');"
                                "if(b)b.click();})();"
                            )
                        )
                except PWTimeout:
                    pass
            except Exception as exc:  # noqa: BLE001
                log.warning("scpi_bulk.accept_failed", error=str(exc)[:200])

        # The search form (PISearch.aspx) — sits behind the F5/Shape challenge,
        # which the stealth browser clears by running the page JS as a real
        # browser. Wait for the CourtType dropdown to confirm we got through.
        try:
            await page.wait_for_selector(
                "#ContentPlaceHolder1_DropDownListCourtType",
                timeout=25000,
                state="attached",
            )
        except Exception as exc:  # noqa: BLE001
            log.warning("scpi_bulk.no_search_form", error=str(exc)[:200])
            return page
        await page.wait_for_timeout(2500)

        # Step 1: Court Type postback.
        await page.add_script_tag(
            content=(
                "(function(){"
                "var el=document.getElementById("
                "'ContentPlaceHolder1_DropDownListCourtType');"
                f"el.value={court_type!r};"
                "__doPostBack('ctl00$ContentPlaceHolder1$DropDownListCourtType','');"
                "})();"
            )
        )
        try:
            await page.wait_for_load_state("networkidle", timeout=20000)
        except Exception:
            pass
        await page.wait_for_timeout(1800)

        # Step 2: Case Type postback.
        await page.add_script_tag(
            content=(
                "(function(){"
                "var el=document.getElementById("
                "'ContentPlaceHolder1_DropDownListCaseTypes');"
                "if(!el)return;"
                f"el.value={case_type!r};"
                "__doPostBack('ctl00$ContentPlaceHolder1$DropDownListCaseTypes','');"
                "})();"
            )
        )
        try:
            await page.wait_for_load_state("networkidle", timeout=20000)
        except Exception:
            pass
        await page.wait_for_timeout(1800)

        # Step 3: date filter type + range. Names left blank = empty-space search.
        await page.add_script_tag(
            content=(
                "(function(){"
                "var d=document.getElementById('ContentPlaceHolder1_DropDownListDateFilter');"
                f"if(d)d.value={DATE_FILTER_FILED!r};"
                "var f=document.getElementById('ContentPlaceHolder1_TextBoxDateFrom');"
                "var t=document.getElementById('ContentPlaceHolder1_TextBoxDateTo');"
                f"if(f)f.value={date_from!r};"
                f"if(t)t.value={date_to!r};"
                "var ln=document.getElementById('ContentPlaceHolder1_TextBoxlastName');"
                "var fn=document.getElementById('ContentPlaceHolder1_TextBoxFirstname');"
                "if(ln)ln.value='';if(fn)fn.value='';"
                "})();"
            )
        )
        await page.wait_for_timeout(400)

        # Step 4: submit. The button's inline jQuery validators (checkDateType /
        # checkRequiredFields) are satisfied by the Filed date-range we set.
        try:
            from playwright.async_api import TimeoutError as PWTimeout

            try:
                async with page.expect_navigation(timeout=60000):
                    await page.add_script_tag(
                        content=(
                            "(function(){"
                            "var b=document.getElementById('ContentPlaceHolder1_ButtonSearch');"
                            "if(b)b.click();})();"
                        )
                    )
            except PWTimeout:
                log.warning("scpi_bulk.search_nav_timeout")
        except Exception as exc:  # noqa: BLE001
            log.warning("scpi_bulk.search_nav_err", error=str(exc)[:200])

        await page.wait_for_timeout(3500)
        return page

    return fill_form


def _parse_results(
    html: str, queried_county: str, court_system: str
) -> list[Listing]:
    """Extract rows from the SearchResults grid into name-indexed Listings."""
    out: list[Listing] = []
    if not html:
        return out

    tree = HTMLParser(html)
    grid = tree.css_first("table#ContentPlaceHolder1_SearchResults")
    if not grid:
        return out

    headers = [h.text(strip=True).lower() for h in grid.css("th")]

    def col_idx(*names: str) -> int | None:
        # Prefer an EXACT header match (so "Type" doesn't grab "Party Type"),
        # then fall back to a substring match.
        for n in names:
            for i, h in enumerate(headers):
                if h == n:
                    return i
        for n in names:
            for i, h in enumerate(headers):
                if n in h:
                    return i
        return None

    name_i = col_idx("name")
    party_type_i = col_idx("party type")
    case_i = col_idx("case number")
    filed_i = col_idx("filed date")
    status_i = col_idx("case status")
    type_i = col_idx("type")          # the court "Type" column (e.g. Common Pleas)
    subtype_i = col_idx("subtype")
    dispo_i = col_idx("disposition date")
    judgment_no_i = col_idx("judgment #", "judgment#", "judgment number", "judgment")
    agency_i = col_idx("court agency", "agency")

    # Pre-pass: collect EVERY defendant-party row per case. The grid emits one
    # row per party and the main loop keeps only the FIRST — which dropped the
    # co-defendants (co-owners / heirs that are themselves resolvable owner
    # leads). Build case_number -> ordered unique list of defendant names here.
    defendants_by_case: dict[str, list[str]] = {}
    for prow in grid.css("tr.standardRow, tr.altRow"):
        pcells = prow.css("td")
        if not pcells or case_i is None or case_i >= len(pcells):
            continue
        p_anchor = pcells[case_i].css_first("a")
        p_craw = (
            p_anchor.text(strip=True) if p_anchor else pcells[case_i].text(strip=True)
        ).strip()
        if not p_craw:
            continue
        p_case = _format_cp_case(p_craw)
        p_party = (
            pcells[party_type_i].text(strip=True).lower()
            if party_type_i is not None and party_type_i < len(pcells) else ""
        )
        p_name = (
            pcells[name_i].text(strip=True)
            if name_i is not None and name_i < len(pcells) else ""
        )
        if "defendant" in p_party and p_name:
            lst = defendants_by_case.setdefault(p_case, [])
            if p_name not in lst:
                lst.append(p_name)

    seen: set[str] = set()

    for row in grid.css("tr.standardRow, tr.altRow"):
        cells = row.css("td")
        if not cells:
            continue

        def cell(i: int | None) -> str:
            return cells[i].text(strip=True) if i is not None and i < len(cells) else ""

        case_raw = ""
        if case_i is not None and case_i < len(cells):
            anchor = cells[case_i].css_first("a")
            case_raw = anchor.text(strip=True) if anchor else cells[case_i].text(strip=True)
        case_raw = case_raw.strip()
        if not case_raw:
            continue
        case_number = _format_cp_case(case_raw)

        # De-dupe within this county/court on the case number (the grid emits
        # one row per party, so the same case repeats — keep the first).
        dk = f"{queried_county}:{case_number}"
        if dk in seen:
            continue
        seen.add(dk)

        # Plaintiff / Defendant from the case-cell title="A VS B".
        plaintiff = None
        defendant = None
        if case_i is not None and case_i < len(cells):
            title_attr = cells[case_i].attributes.get("title") or ""
            tm = TITLE_VS_RE.match(title_attr)
            if tm:
                plaintiff = (tm.group(1).strip() or None)
                defendant_raw = tm.group(2).strip()
                defendant = re.sub(
                    r",\s*(defendant|plaintiff)(\s*,\s*et\s*al\.?)?\s*$",
                    "",
                    defendant_raw,
                    flags=re.IGNORECASE,
                ).strip() or None

        # Fallback to the row's Name + Party Type cell if title was absent.
        row_name = cell(name_i)
        row_party = cell(party_type_i).lower()
        if not plaintiff and not defendant and row_name:
            if "plaintiff" in row_party:
                plaintiff = row_name
            elif "defendant" in row_party:
                defendant = row_name

        # The motivated-seller target is the DEFENDANT (debtor/owner sued in CP;
        # the charged individual in GS). Skip rows whose defendant is a
        # government/non-owner entity (e.g. nominal State plaintiff rows).
        owner_name = defendant
        if owner_name and _NON_OWNER_PARTY.search(owner_name):
            owner_name = None
        if not owner_name:
            # No usable individual defendant — not a name-indexed lead.
            continue

        filed_date = None
        ftxt = cell(filed_i)
        if ftxt:
            try:
                filed_date = datetime.strptime(ftxt, "%m/%d/%Y")
            except ValueError:
                filed_date = None

        status_txt = cell(status_i)
        type_txt = cell(type_i)
        subtype_txt = cell(subtype_i)
        dispo_txt = cell(dispo_i)
        judgment_no_txt = cell(judgment_no_i)
        agency_txt = cell(agency_i)
        co_defendants = defendants_by_case.get(case_number) or []

        # 2026-12-22 case-type mislabel fix: a criminal matter (court_system is
        # anything but Common Pleas, e.g. Criminal-Clerk) has no property-listing
        # semantics at all -- never write it as a board row. Same for a case
        # naming a minor party (subtype or the court's own name-redaction token):
        # not a lead, whatever the case type.
        if court_system.strip().lower() != _COMMON_PLEAS:
            continue
        if (subtype_txt or "").strip().lower().startswith(_MINOR_SETTLEMENT_SUBTYPE) or \
                _names_a_minor(plaintiff, defendant, owner_name):
            continue

        # Authoritative county: for CP the case-number county code wins (SC
        # §15-11-10 ties venue to property situs); criminal stays as queried.
        cp_county = _county_from_cp_case(case_number)
        listing_county = cp_county or queried_county

        # Best-fit listing type, driven by subtype via the SAME shared mapping
        # scrapers/national/sc_public_index.py uses (classify_sc_subtype,
        # 2026-12-22) -- the two scrapers must never classify the same subtype
        # text differently. A generic civil subtype (debt collection, accident,
        # personal injury, breach of contract...) is real court activity, but
        # LIEN_CLAIM is reserved for an actual lien on the property (mechanic's/
        # contractor's/supplier's/HOA); the generic case is unscored UNKNOWN with
        # the real subtype kept as civil_case_subtype, not silently dropped.
        lane_info = classify_sc_subtype(subtype_txt, type_txt or court_system)
        source = JUDGMENT_LIEN_SOURCE if lane_info.source_override else SLUG
        # This scraper's own grid parse always captures subtype_txt, so
        # lane_info.listing_type should never actually be None here; LIS_PENDENS
        # mirrors this scraper's own pre-subtype default, kept only as a guard.
        listing_type = lane_info.listing_type or ListingType.LIS_PENDENS
        foreclosure_stage = lane_info.foreclosure_stage
        extra_court: dict = {}
        if lane_info.not_a_lead_reason:
            extra_court["not_a_lead_reason"] = lane_info.not_a_lead_reason
        if lane_info.caution_flag:
            extra_court["caution_flag"] = True
        if lane_info.civil_case_subtype:
            extra_court["civil_case_subtype"] = lane_info.civil_case_subtype

        now = datetime.utcnow()
        out.append(
            Listing(
                source=source,
                source_url=_county_url(listing_county)
                + f"CaseDetails.aspx?CaseNum={case_number}",
                listing_type=listing_type,
                property_kind=PropertyKind.UNKNOWN,
                state="SC",
                county=listing_county,
                owner_name=owner_name,
                defendant=defendant,
                plaintiff=plaintiff,
                case_number=case_number,
                # Name-indexed: no address yet. The owner->property resolver /
                # GIS backfill attaches the parcel downstream.
                street_address=None,
                description=(
                    f"SC Public Index {court_system} case {case_number} "
                    f"({listing_county} County) filed "
                    f"{filed_date.strftime('%Y-%m-%d') if filed_date else 'unknown'}"
                    + (f" - {plaintiff} VS {defendant}" if plaintiff and defendant else "")
                )[:500],
                auction_status=status_txt.lower() or None,
                first_seen=filed_date or now,
                last_seen=now,
                raw={
                    "court": {
                        "case_no": case_number,
                        "case_raw": case_raw,
                        "case_type": type_txt or court_system,
                        "subtype": subtype_txt,
                        "filed_date": filed_date.isoformat() if filed_date else None,
                        "parties": {
                            "plaintiff": plaintiff,
                            "defendant": defendant,
                        },
                        # Every defendant-party row for this case (co-owners /
                        # heirs) — each is a resolvable owner lead downstream.
                        "co_defendants": co_defendants or None,
                        "disposition_date": dispo_txt or None,
                        "judgment_number": judgment_no_txt or None,
                        "court_agency": agency_txt or None,
                        "role": "defendant",
                        "court_system": court_system,
                        "status": status_txt,
                        "queried_county": queried_county,
                        **({"foreclosure_stage": foreclosure_stage} if foreclosure_stage else {}),
                        **extra_court,
                    }
                },
            )
        )

    return out


# --- Cap-splitting date-window logic (mirrors Charleston's proven approach) --- #

#: The SC Public Index results grid caps at 250 rows per query.
_GRID_CAP_ROWS = 250
_BROWSE_503_RETRIES = int(os.environ.get("FORECLOSURE_SC_PI_503_RETRIES", "3"))

#: Initial sub-window size in days when splitting the lookback range.
_WINDOW_DAYS = int(os.environ.get("FORECLOSURE_SC_PI_WINDOW_DAYS", "15"))

#: Hard floor — never split a window narrower than this (1 day = same-day
#: filings only). If a single day still hits the cap, we accept the loss and
#: log it (a day with 250+ distinct CP or GS filings in one county is rare).
_WINDOW_MIN_DAYS = 1


def _date_windows(start: datetime, end: datetime,
                  days: int) -> list[tuple[datetime, datetime]]:
    """Split [start, end] into consecutive ``days``-wide windows."""
    out: list[tuple[datetime, datetime]] = []
    d = start
    while d <= end:
        e = min(end, d + timedelta(days=days - 1))
        out.append((d, e))
        d = e + timedelta(days=1)
    return out


def _grid_row_count(html: str) -> int:
    """Count data rows (standardRow / altRow) in the SearchResults grid."""
    if not html:
        return -1
    tree = HTMLParser(html)
    grid = tree.css_first("table#ContentPlaceHolder1_SearchResults")
    if not grid:
        return -1
    return sum(1 for _ in grid.css("tr.standardRow, tr.altRow"))


async def _fetch_window(
    fetcher, url: str, court_type: str, case_type: str,
    date_from: str, date_to: str,
) -> str:
    """One StealthyFetcher fetch for a single date window. Returns HTML or ''."""
    # Local import (mirrors fill_form's own local playwright import above): by the time
    # this runs, _scrape_county's guarded `from scrapling.fetchers import StealthyFetcher`
    # has already succeeded, so playwright (a scrapling dependency) is available -- but we
    # keep it out of the module-level imports so this module stays importable (e.g. for the
    # pure-function tests in this module's test files) without playwright installed.
    from playwright.async_api import Error as PlaywrightError, TimeoutError as PlaywrightTimeoutError

    # Retried up to 3 times (short exponential-jitter backoff) on a Playwright/Scrapling
    # transport-level or timeout failure. This call drives the ENTIRE multi-step ASP.NET
    # postback flow (disclaimer accept, 3 dropdown postbacks, date range, search submit) as
    # ONE browser-automation operation via Scrapling's StealthyFetcher, and had zero retry
    # cushioning of its own -- a bare try/except that logged and returned "" on any failure,
    # transient or not. A single connection reset / navigation timeout / page crash used to
    # silently drop that one date sub-window's listings with no re-attempt. A real
    # non-transient failure still raises unretried below (reraise=True surfaces the original
    # exception to the existing handler instead of tenacity's own RetryError wrapper).
    action = _build_page_action(court_type, case_type, date_from, date_to)
    result = None
    try:
        # Outer loop: transient F5 503 / unrendered search form (the response is HTTP 503 or
        # still the challenge page, and the page_action then logs no_search_form and returns).
        for blk in range(_BROWSE_503_RETRIES):
            async for attempt in AsyncRetrying(
                stop=stop_after_attempt(3),
                wait=wait_exponential_jitter(initial=1, max=8),
                retry=retry_if_exception_type((PlaywrightError, PlaywrightTimeoutError, TimeoutError)),
                reraise=True,
            ):
                with attempt:
                    if hasattr(fetcher, "async_fetch"):  # one-shot StealthyFetcher class
                        result = await fetcher.async_fetch(
                            url, headless=True, network_idle=True, timeout=180000,
                            page_action=action,
                        )
                    else:  # reusable AsyncStealthySession (one browser per county)
                        result = await fetcher.fetch(url, page_action=action)
            status = getattr(result, "status", 200)
            body_probe = getattr(result, "body", b"")
            body_probe = body_probe.decode("utf-8", "replace") if isinstance(body_probe, bytes) else str(body_probe or "")
            # Success = results page (grid or explicit no-records text). Search form still
            # showing (ButtonSearch) or 503/challenge = navigation never happened -> retry.
            ok = status != 503 and "Client Challenge" not in body_probe[:2000] and (
                "ContentPlaceHolder1_SearchResults" in body_probe
                or "did not return any results" in body_probe  # legit empty (page stays on form)
                or "ButtonSearch" not in body_probe
            )
            if ok:
                break
            log.warning("scpi_bulk.transient_retry", attempt=blk + 1, status=status, county=url.split("/")[3])
            await asyncio.sleep(random.uniform(4, 10) * (blk + 1))
    except Exception as exc:  # noqa: BLE001
        log.warning("scpi_bulk.window_fetch_failed", error=str(exc)[:300])
        return ""
    body = getattr(result, "body", b"")
    return body.decode("utf-8", errors="replace") if isinstance(body, bytes) else str(body or "")


async def _scrape_county(county: str, sink: list | None = None) -> list[Listing]:
    """Fetch + parse one county across all configured court/case-type searches.

    Uses cap-splitting: the lookback range is divided into sub-windows. When a
    window returns >= _GRID_CAP_ROWS (250), it is split in half and re-queried
    until each window is under the cap or reaches the 1-day floor.
    """
    try:
        from scrapling.fetchers import StealthyFetcher
    except ImportError:
        log.warning("scpi_bulk.scrapling_missing", county=county)
        return []

    # One stealth browser per county, reused across every window + case type (F5 clearance
    # cookie + disclaimer cookie persist), instead of a fresh browser per window.
    # FORECLOSURE_SC_PI_REUSE_SESSION=0 reverts to one-shot StealthyFetcher.async_fetch.
    if os.environ.get("FORECLOSURE_SC_PI_REUSE_SESSION", "1") != "0":
        try:
            from scrapling.fetchers import AsyncStealthySession
            async with AsyncStealthySession(headless=True, network_idle=True, timeout=180000) as sess:
                return await _scrape_county_with(sess, county, sink)
        except ImportError:
            pass
    return await _scrape_county_with(StealthyFetcher, county, sink)


async def _scrape_county_with(fetcher, county: str, sink: list | None = None) -> list[Listing]:
    url = _county_url(county)
    out: list[Listing] = []
    seen_cases: set[str] = set()

    today = datetime.utcnow()
    lookback_start = today - timedelta(days=LOOKBACK_DAYS)

    _only = {x.strip() for x in os.environ.get("FORECLOSURE_SC_PI_CASETYPES", "").split(",") if x.strip()}
    for court_type, case_type, court_system in SEARCHES:
        if _only and case_type.strip() not in _only:
            continue
        # Build the initial set of date windows for this search.
        queue = _date_windows(lookback_start, today, _WINDOW_DAYS)
        total_rows = 0

        while queue:
            win_start, win_end = queue.pop(0)
            df = win_start.strftime("%m/%d/%Y")
            dt = win_end.strftime("%m/%d/%Y")

            html = await _fetch_window(fetcher, url, court_type, case_type, df, dt)
            if not html:
                log.warning(
                    "scpi_bulk.empty_window",
                    county=county, court_system=court_system,
                    date_from=df, date_to=dt,
                )
                continue

            n_rows = _grid_row_count(html)
            if n_rows >= _GRID_CAP_ROWS and win_end > win_start:
                # Cap hit — split this window in half and re-query both halves.
                mid = win_start + timedelta(days=(win_end - win_start).days // 2)
                queue[:0] = [
                    (win_start, mid),
                    (mid + timedelta(days=1), win_end),
                ]
                log.info(
                    "scpi_bulk.cap_split",
                    county=county, court_system=court_system,
                    date_from=df, date_to=dt, rows=n_rows,
                    split_into=f"{df}..{mid.strftime('%m/%d/%Y')} + "
                    f"{(mid + timedelta(days=1)).strftime('%m/%d/%Y')}..{dt}",
                )
                continue

            if n_rows >= _GRID_CAP_ROWS and win_end == win_start:
                # Single-day window still at cap — can't split further.
                log.warning(
                    "scpi_bulk.cap_floor",
                    county=county, court_system=court_system,
                    date=df, rows=n_rows,
                    msg="Single-day window still at 250-row cap; excess lost",
                )

            rows = _parse_results(html, county, court_system)
            total_rows += len(rows)
            for lst in rows:
                key = (lst.county or county, lst.case_number or lst.source_url)
                ck = f"{key[0]}:{key[1]}"
                if ck in seen_cases:
                    continue
                seen_cases.add(ck)
                out.append(lst)
                if sink is not None:
                    sink.append(lst)  # salvage on soft-timeout

            # Polite pause between windows.
            await asyncio.sleep(0.5)

        log.info(
            "scpi_bulk.search_done",
            county=county, court_system=court_system, rows=total_rows,
        )
        # Small pause between the two searches on the same host.
        await asyncio.sleep(1.0)

    log.info("scpi_bulk.county_done", county=county, count=len(out))
    return out


class SCPublicIndexBulk(BaseScraper):
    """SC Public Index bulk court-records sweep (civil + criminal) for the
    7 Upstate SC core counties. Name-indexed motivated-seller leads."""

    slug = SLUG
    name = "SC Public Index — Bulk Court Records (civil + criminal)"
    category = "motivated_seller"
    timeout_s = 1800.0  # was 900 — cap-splitting multiplies fetches per county
    expected_min_count = 10
    requires_apify = False

    async def fetch(self) -> Iterable[Listing]:
        # Env gate (default ON). Set FORECLOSURE_SC_PUBLIC_INDEX=0 to disable.
        if os.environ.get("FORECLOSURE_SC_PUBLIC_INDEX", "1") == "0":
            log.info("scpi_bulk.disabled_via_env")
            return []

        # Optional single-county slice for fast verification:
        #   FORECLOSURE_SC_PI_ONLY_COUNTY=Spartanburg
        only = os.environ.get("FORECLOSURE_SC_PI_ONLY_COUNTY")
        counties = (
            tuple(c.strip() for c in only.split(",") if c.strip())
            if only
            else COUNTIES
        )

        out = self.partial
        for county in counties:
            try:
                await _scrape_county(county, out)
            except Exception as exc:  # noqa: BLE001
                log.warning("scpi_bulk.county_error", county=county, error=str(exc)[:300])
                continue
            # Polite pause between counties (per-host F5/Shape edge).
            await asyncio.sleep(_COUNTY_SLEEP_S)
        return out
