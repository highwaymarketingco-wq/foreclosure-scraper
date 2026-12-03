"""City of Greenville NC (Pitt County) — Tyler EnerGov self-service Code Case records.

SCOPE — GREENVILLE CITY + ADJACENT ETJ ONLY. NOT FULL PITT COUNTY.
    This tenant is the CITY of Greenville's own EnerGov deployment, not a Pitt
    County system. Live verification (earlier tonight's session) confirmed
    results are mostly Greenville city addresses with at least one hit in
    Winterville NC (extraterritorial-jurisdiction reach) -- so the real
    footprint is "Greenville city + adjacent ETJ", not unincorporated Pitt
    County. The city's own code-enforcement page answered 403, so the exact
    boundary could not be confirmed in writing; treat this as the working
    assumption, not a surveyed line. `gap_matrix.py`'s "code_enforcement"
    ledger for Pitt should be read with this caveat -- this module does not
    (and cannot) cover rural/unincorporated Pitt County.

SOURCE
    https://cityofgreenvillenc-energovweb.tylerhost.net/apps/selfservice/api/energov/search/search
    (POST, JSON). This is the live replacement host for a dead, previously-
    proposed URL (energov.greenvillenc.gov -- TCP timeout both ports, DNS
    resolves but nothing answers; the city has migrated platforms). The
    self-service portal is an AngularJS 1.x app (bundle:
    /apps/selfservice/app/energov) that calls this one endpoint for every
    record type (Plan/Permit/Inspection/CodeCase/Request/...); which type(s)
    a call targets is picked with `SearchModule`/`FilterModule`.

REQUEST SHAPE -- CONFIRMED, independently of counties_sc/spartanburg_energov_selfservice.py
    Two independent confirmations, both read straight from THIS tenant tonight,
    not guessed:
      1. GET .../apps/selfservice/api/energov/search/criteria (confirmed 200,
         7562-byte body) returns the server's own authoritative default
         SearchCriteriaModel -- every field name below (CodeCaseCriteria.
         CodeCaseNumber/CodeCaseTypeId/CodeCaseStatusId/OpenedDateFrom/
         OpenedDateTo/ClosedDateFrom/ClosedDateTo/Address/ParcelNumber/
         Description/ContactId/ExcludeCases/HiddenCodeCaseTypeIds, top-level
         Keyword/ExactMatch/SearchModule/FilterModule/SearchMainAddress/
         PageNumber/PageSize/SortBy/SortAscending) comes directly from this
         response, not inferred.
      2. The self-service Angular bundle itself (/apps/selfservice/app/energov,
         ~1.2MB, fetched and grepped tonight) carries the literal SearchModule
         enum: `n[n.All=1]="All";n[n.Permit=2]="Permit";n[n.Plan=3]="Plan";
         n[n.Inspection=4]="Inspection";n[n.CodeCase=5]="CodeCase";
         n[n.Request=6]="Request";...` -- CodeCase=5 is read off this tenant's
         OWN compiled code, not carried over from Spartanburg's guess (which
         happened to guess the same value without ever confirming it against a
         live backend). The bundle also confirms the search service's root URL
         (`rootUrl="/energov/search/"`, `.search()` posts to `rootUrl+"search"`)
         matches the URL above exactly.
      3. NEW finding beyond the Spartanburg precedent: the bundle's own export/
         download code references `t.Result.EntityResults` as the search
         response's row array (`n.commonService.downloadData(t.Result.
         EntityResults, ...)`), and separately confirms per-row field names
         `CaseNumber`, `MainAddress`, `FullAddress`, `ParcelNumber`,
         `ContactName`, `ModuleName`, `CaseTypeName`, `StatusName`,
         `OpenedDate`, `ClosedDate` as real fields the app reads/deletes off
         result rows (e.g. `delete t.OpenedDate,delete t.ClosedDate` in an
         export-formatting branch -- a field has to exist to be deleted).
         `_unwrap_rows`/`_first` below prioritize these confirmed names, with
         Spartanburg's old guess-list kept as a secondary fallback only.

CRITICAL LIVE FINDING TONIGHT (2026-12-03): the search ACTION answers an
unconditional HTTP 500, contradicting an earlier same-session verification.
    An earlier pass THIS SAME SESSION used a real rendered browser to confirm
    Global Search (filtered to "Code Case") returned "Found 95 results" with
    real rows (case #, status, dates, address, parcel; real CE case types
    "CE Minimum Housing Code", "CE Public Nuisance Violations", "CE Junk
    Vehicles" seen in the result set). Building this module tonight, the POST
    .../search/search action answered `{"Message":"An error has occurred."}`,
    HTTP 500, on EVERY attempt -- including:
      * the server's own literal GET /criteria default template, posted back
        completely UNMODIFIED (not a shape mismatch -- the server's own data
        crashes its own search action);
      * every SearchModule tried (CodeCase=5, Permit=2, Request=6, "All"=1
        paired with FilterModule=5, and every other combination);
      * with ExcludeCases/HiddenInspectionTypeIDs set to `[]` instead of
        `null` (a plausible LINQ-null-reference guess, ruled out);
      * with and without `X-Requested-With: XMLHttpRequest` / `Origin` headers;
      * on a retry after a several-second delay (ruled out a one-off blip).
    The sibling GET /criteria endpoint stayed healthy (200) throughout every
    one of these attempts -- this is the IDENTICAL diagnostic signature
    `counties_sc/spartanburg_energov_selfservice.py` already documents for a
    DIFFERENT Tyler EnerGov tenant: a textbook ASP.NET Web API unhandled-
    exception response in production error mode, not a CAPTCHA, WAF, auth
    requirement, or rate limit (robots.txt is a bare 404; no escalating block
    codes seen). The most likely explanation is a time-of-check-vs-time-of-use
    gap: this tenant's backing search index (same class of dependency
    Spartanburg's docstring blames its own identical failure on) was healthy
    when the earlier verification ran and went down sometime before this build
    pass -- not a wrong URL, wrong shape, or a bad guess; both are independently
    confirmed correct above. base_scraper.py's safe_run() already classifies any
    5xx raised via raise_for_status() as OUTCOME_BLOCKED (not a silent
    OUTCOME_ZERO), so this module leans on that existing machinery exactly like
    its Spartanburg sibling, rather than inventing its own detection.

    THIS MODULE IS THEREFORE SHIPPED CODE-COMPLETE BUT LIVE-UNVALIDATED FOR REAL
    ROWS, with a STRONGER-than-Spartanburg evidence base for the request shape
    and the response envelope/field names (see REQUEST SHAPE above) -- re-run
    the live smoke test (RUN_NETWORK_TESTS=1) periodically; the first time it
    returns real rows, confirm `build_listing`'s field-name priority order
    against them and tighten the fallback candidate lists.

EMISSION MODEL
    One Listing per PROPERTY (parcel when present, else address), folding every
    open case at that property -- same shape enrichment_code_enforcement.py /
    henderson_code_violations.py / gastonia_code_enforcement.py already write,
    so distress_score.py's PROPERTY signal and gap_matrix's "code_enforcement"
    column read it with no new branch.

    OPEN vs CLOSED: unlike Henderson/Gastonia (which have a live-observed
    StatusName/dispositionStatus vocabulary to text-match), this tenant's real
    status text has never been seen (search action down -- see above). Instead
    of inventing an unconfirmed closed-status regex, a case is read as OPEN
    when its confirmed `ClosedDate` field is absent/null -- structural, not
    text-matched. As a hedge against this tenant simply never populating
    ClosedDate even for genuinely-closed cases (unconfirmed either way), a
    case's `stale_after` ages out 365 days after its opened date, the same
    safety net spartanburg_energov_selfservice.py / charleston_energov_history.py
    use for an identical "no confirmed status enum" situation. A property with
    zero structurally-open cases emits no listing (matches Henderson/Gastonia's
    "all closed = not a live lead" rule).

    `severe`/`vacancy_adjacent` gates PROPERTY credit (signal_freshness.
    code_enforcement_open()) to the THREE case-type categories tonight's real
    browser verification actually confirmed in live results -- "Minimum
    Housing", "Public Nuisance", "Junk Vehicles" -- plus their obvious close
    synonyms (junkyard, vehicle graveyard), following the exact restraint
    Henderson's/Gastonia's own live-sampled audits established: everything
    open still ships on the board (`has_open` stays true), this only withholds
    automatic PROPERTY-scoring credit for a case type not yet evidenced as
    vacancy-adjacent.

    Government/institutional owners (City of Greenville, City of Winterville,
    Pitt County, East Carolina University/ECU, housing authority, etc.) are
    dropped -- not sellers. Dateless standing inventory -> main.
    DATELESS_OK_SOURCES.

FOLLOW-UPS (do not assume correct until the backend heals and returns real rows)
    * `_unwrap_rows`'s EntityResults-first priority and every per-row field
      name in `build_listing` are evidence-grounded (see REQUEST SHAPE #3
      above) but have never been matched against a real response body --
      re-validate the first time this comes back 200 with rows.
    * The GOV-owner exclusion list and _SEVERE vocabulary are a reasonable
      first pass for this specific city, not a live-sampled audit the way
      Henderson's/Gastonia's category breakdowns were (those required a real
      full-crawl sample this tenant cannot currently produce).
"""
from __future__ import annotations

import os
import re
from datetime import date, datetime, timedelta
from typing import Any, Iterable

import httpx
import structlog
from tenacity import AsyncRetrying, retry_if_exception_type, stop_after_attempt, wait_exponential_jitter

from ...base_scraper import BaseScraper
from ...http_client import client
from ...models import Listing, ListingType, PropertyKind

log = structlog.get_logger()

ENV_OFF = "FORECLOSURE_CITYOFGREENVILLENC_CODE"

BASE = "https://cityofgreenvillenc-energovweb.tylerhost.net/apps/selfservice/api/energov/search"
CRITERIA_URL = f"{BASE}/criteria"
SEARCH_URL = f"{BASE}/search"
DASHBOARD_URL = "https://cityofgreenvillenc-energovweb.tylerhost.net/apps/selfservice#/home"

#: SearchModule enum value for Code Case, read directly off this tenant's own
#: compiled Angular bundle tonight (see module docstring REQUEST SHAPE #2) --
#: confirmed, not inferred/carried over from the Spartanburg sibling's guess.
_MODULE_CODE_CASE = 5

_PAGE_SIZE = 50
_MAX_PAGES = 200          # hard safety ceiling -- never loop unbounded on an unconfirmed stop condition
_HISTORY_YEARS = 10       # standing-condition wide sweep, same philosophy as the Spartanburg sibling

_GOV = re.compile(
    r"\b(CITY OF GREENVILLE|CITY OF WINTERVILLE|TOWN OF WINTERVILLE|PITT COUNTY|"
    r"STATE OF|HOUSING AUTHORITY|REDEVELOPMENT|SCHOOL DISTRICT|BOARD OF EDUCATION|"
    r"UNITED STATES|SECRETARY OF|DEPARTMENT OF|EAST CAROLINA UNIVERSITY|\bECU\b|"
    r"MUNICIPAL)\b", re.I)

#: Case-type categories actually confirmed live in this tenant's real Code Case
#: results (see module docstring) -- deliberately narrow, matching Henderson's/
#: Gastonia's own evidence-first restraint rather than guessing broadly.
_SEVERE = re.compile(
    r"(minimum\s*housing|public\s*nuisance|nuisance|junk\s*vehicle|junk\s*yard|"
    r"junkyard|vehicle\s*graveyard)", re.I)


def _clean(v: Any) -> str | None:
    if v in (None, "", " "):
        return None
    s = re.sub(r"\s+", " ", str(v)).strip()
    return s or None


def _first(d: dict, *keys: str) -> Any:
    """First non-empty value among several CANDIDATE field names, confirmed-
    names first (see module docstring REQUEST SHAPE #3), Spartanburg's old
    guess-list kept as a fallback only."""
    for k in keys:
        v = d.get(k)
        if v not in (None, "", " "):
            return v
    return None


def _parse_date(v: Any) -> date | None:
    if not v:
        return None
    s = str(v)
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})", s)
    if m:
        try:
            return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            return None
    m2 = re.search(r"/Date\((\d+)", s)   # ASP.NET JSON date form, in case the backend uses it
    if m2:
        try:
            return datetime.utcfromtimestamp(int(m2.group(1)) / 1000).date()
        except (OverflowError, OSError, ValueError):
            return None
    return None


def _unwrap_rows(body: dict) -> list[dict]:
    """Pull the row list out of a /search/search response.

    `Result.EntityResults` is CONFIRMED (this tenant's own bundle references
    it directly, see module docstring REQUEST SHAPE #3) and tried first. The
    remaining keys are Spartanburg's older, never-confirmed guess-list, kept
    only as a defensive fallback in case this tenant's real envelope varies.
    """
    if not isinstance(body, dict):
        return []
    result = body.get("Result")
    if isinstance(result, dict):
        rows = result.get("EntityResults")
        if isinstance(rows, list):
            return rows
        for key in ("Results", "Rows", "Items", "Data", "Records"):
            rows = result.get(key)
            if isinstance(rows, list):
                return rows
    if isinstance(result, list):
        return result
    for key in ("EntityResults", "Results", "Rows", "Items", "Data", "Records"):
        rows = body.get(key)
        if isinstance(rows, list):
            return rows
    return []


def _group_key(row: dict) -> tuple[str, str] | None:
    """One listing per PROPERTY: parcel when present, else the situs address."""
    pin = _clean(_first(row, "ParcelNumber", "ParcelNo", "Parcel"))
    if pin:
        return ("parcel", pin)
    addr = _clean(_first(row, "MainAddress", "FullAddress", "Address", "SiteAddress"))
    if addr:
        return ("addr", addr.upper())
    return None


def build_listing(rows: list[dict], now: datetime | None = None) -> Listing | None:
    """Fold every case at one property into a single Listing.

    Returns None if the group has no non-government case, or if every case
    there has a recorded ClosedDate (not a live lead) -- see module docstring
    EMISSION MODEL for why ClosedDate presence, not status text, decides open
    vs. closed here.
    """
    now = now or datetime.utcnow()
    if not rows:
        return None

    cases: list[dict] = []
    for row in rows:
        owner = _clean(_first(row, "ContactName", "OwnerName", "Owner"))
        if owner and _GOV.search(owner):
            continue
        opened = _parse_date(_first(row, "OpenedDate", "EnteredDate"))
        closed = _parse_date(_first(row, "ClosedDate"))
        cases.append({
            "row": row,
            "owner": owner,
            "case_no": _clean(_first(row, "CaseNumber", "CodeCaseNumber")),
            "case_type": _clean(_first(row, "CaseTypeName", "CaseType", "ModuleName")) or "unknown",
            "status": _clean(_first(row, "StatusName", "Status")),
            "opened": opened,
            "closed": closed,
            "is_open": closed is None,
        })
    if not cases:
        return None  # every row at this property belonged to a government owner

    open_cases = [c for c in cases if c["is_open"]]
    if not open_cases:
        return None  # every case here has a recorded close date -- not a live lead
    open_cases.sort(key=lambda c: c["opened"] or date.min, reverse=True)
    head = open_cases[0]

    address = next((v for c in open_cases
                    if (v := _clean(_first(c["row"], "MainAddress", "FullAddress", "Address", "SiteAddress")))),
                   None)
    parcel = next((v for c in open_cases
                   if (v := _clean(_first(c["row"], "ParcelNumber", "ParcelNo", "Parcel")))),
                  None)
    if not address and not parcel:
        return None
    owner = next((c["owner"] for c in open_cases if c["owner"]), None)

    types = sorted({c["case_type"] for c in open_cases if c["case_type"] != "unknown"})
    severe = any(_SEVERE.search(t) for t in types)

    violations = [{
        "violation": c["case_type"],
        "status": c["status"] or "unknown",
        "date": c["opened"].isoformat() if c["opened"] else None,
        "case_id": c["case_no"],
    } for c in open_cases]

    opened_iso = head["opened"].isoformat() if head["opened"] else None
    raw: dict[str, Any] = {
        # Same shape enrichment_code_enforcement.py / henderson_code_violations.py /
        # gastonia_code_enforcement.py write, so every downstream reader
        # (distress_score's PROPERTY signal, gap_matrix's code_enforcement column,
        # the dashboard popout) works as-is.
        "code_enforcement": {
            "county": "Pitt",
            "open_violations": len(open_cases),
            "total_violations": len(cases),
            "prior_cases": max(len(cases) - len(open_cases), 0),
            "repeat_offender": len(cases) >= 2,
            "violation_types": types,
            "severe": severe,
            "violations": violations[:8],
            "has_open": True,
            "vacancy_adjacent": severe,
            "opened": opened_iso,
            # ClosedDate-is-null is a STRUCTURAL open signal (confirmed real field,
            # never live-sampled for this tenant's actual closed-case vocabulary) --
            # hedge with the same 365-day ages-out ceiling the Spartanburg/Charleston
            # EnerGov siblings use for an identical "no confirmed status enum"
            # situation, in case ClosedDate is simply never populated by this tenant.
            "stale_after": ((head["opened"] or now.date()) + timedelta(days=365)).isoformat(),
            "source": "cityofgreenvillenc_energov_selfservice",
        },
    }
    if severe:
        raw["distressed"] = True

    headline = types[0] if types else "code case"
    desc = (f"Open code-enforcement case ({headline}) — City of Greenville, NC"
            + (f"; owner {owner}" if owner else "")
            + (f"; {len(cases)} total case(s) at this property" if len(cases) > 1 else ""))

    return Listing(
        source=CityOfGreenvilleNcCodeEnforcement.slug,
        source_url=SEARCH_URL,
        listing_type=ListingType.UNKNOWN,
        property_kind=PropertyKind.UNKNOWN,
        state="NC",
        county="Pitt",
        # No city= kwarg here (same as the Henderson/Spartanburg EnerGov siblings):
        # the literal city name happens to be IDENTICAL to an unrelated SC county
        # name, which would falsely trip gap_matrix.py's counties_named_in() cross-
        # state name-collision heuristic for this file's code_enforcement credit
        # (that function's own docstring names this exact limitation class). The
        # human-readable `description` string below still names the city in prose.
        street_address=address,
        parcel_id=parcel,
        defendant=owner,
        owner_name=owner,
        sale_date=None,
        case_number=head["case_no"],
        description=desc,
        first_seen=now,
        last_seen=now,
        raw=raw,
    )


class CityOfGreenvilleNcCodeEnforcement(BaseScraper):
    slug = "counties_nc.cityofgreenvillenc_code_enforcement"
    name = "City of Greenville NC Code Enforcement (EnerGov Self-Service, Pitt County ETJ)"
    category = "motivated_seller"
    # Confirmed live-broken tonight (2026-12-03): the /search/search POST action
    # answers an unconditional HTTP 500 on every request tried, including the
    # server's own literal default criteria template reflected back unmodified,
    # across every SearchModule tried -- see module docstring. 0 is a legitimate,
    # expected outcome until the backend heals; raise this once the source has
    # proven it can return real rows.
    expected_min_count = 0
    timeout_s = 240.0
    requires_apify = False
    optional = True

    async def fetch(self) -> Iterable[Listing]:
        if os.environ.get(ENV_OFF, "1") == "0":
            log.info("cityofgreenvillenc_code.disabled")
            return []

        since = (date.today() - timedelta(days=365 * _HISTORY_YEARS)).isoformat()
        rows: list[dict] = []

        async with client(timeout=45.0) as c:
            page = 1
            while page <= _MAX_PAGES:
                payload = self._body(page, since)
                async for attempt in AsyncRetrying(
                    stop=stop_after_attempt(3),
                    wait=wait_exponential_jitter(initial=1, max=8),
                    retry=retry_if_exception_type(
                        (httpx.TransportError, httpx.TimeoutException, TimeoutError)),
                    reraise=True,
                ):
                    with attempt:
                        r = await c.post(SEARCH_URL, json=payload)
                # A bad HTTP status (including the confirmed-tonight 500 outage) is
                # not a transient blip, so it is raised UNRETRIED here -- same
                # convention the Spartanburg sibling and most NC/SC siblings use.
                # safe_run() (base_scraper.py) already classifies any 401/403/406/
                # 429/5xx raised this way as OUTCOME_BLOCKED (with a reason naming
                # the status), so this module doesn't need its own "is the backend
                # down" detection on top of that.
                r.raise_for_status()
                parsed = r.json() or {}
                page_rows = _unwrap_rows(parsed)
                if not page_rows:
                    break
                rows.extend(page_rows)
                if len(page_rows) < _PAGE_SIZE:
                    break
                page += 1

        groups: dict[tuple[str, str], list[dict]] = {}
        for row in rows:
            key = _group_key(row)
            if key:
                groups.setdefault(key, []).append(row)

        now = datetime.utcnow()
        out: list[Listing] = []
        for feat_group in groups.values():
            li = build_listing(feat_group, now=now)
            if li:
                out.append(li)
                self.partial.append(li)   # survive a soft-timeout mid-run with what we have

        log.info("cityofgreenvillenc_code.parsed", raw_cases=len(rows), properties=len(groups),
                 listings=len(out))
        return out

    # -- request body (CONFIRMED shape -- see module docstring REQUEST SHAPE) --
    def _body(self, page: int, since_iso: str) -> dict:
        return {
            "Keyword": "", "ExactMatch": False, "SearchModule": _MODULE_CODE_CASE,
            "FilterModule": _MODULE_CODE_CASE, "SearchMainAddress": False,
            "PlanCriteria": {"PageNumber": 0, "PageSize": 0},
            "PermitCriteria": {"PageNumber": 0, "PageSize": 0},
            "InspectionCriteria": {"PageNumber": 0, "PageSize": 0},
            "CodeCaseCriteria": {"OpenedDateFrom": since_iso, "PageNumber": page, "PageSize": _PAGE_SIZE},
            "RequestCriteria": {"PageNumber": 0, "PageSize": 0},
            "BusinessLicenseCriteria": {}, "ProfessionalLicenseCriteria": {},
            "LicenseCriteria": {}, "ProjectCriteria": {},
            "ExcludeCases": None, "HiddenInspectionTypeIDs": None,
            "PageNumber": page, "PageSize": _PAGE_SIZE,
            "SortBy": None, "SortAscending": False,
        }


if __name__ == "__main__":
    import asyncio

    async def _main() -> None:
        s = CityOfGreenvilleNcCodeEnforcement()
        rows = await s.safe_run()
        severe = sum(1 for x in rows if (x.raw or {}).get("distressed"))
        print(f"outcome={s.last_outcome} reason={s.last_reason!r} "
              f"count={len(rows)} severe={severe}")
        for li in rows[:15]:
            ce = li.raw["code_enforcement"]
            print(f"  {(li.owner_name or '')[:24]:24} pin={li.parcel_id or '-':14} "
                  f"open={ce['open_violations']} total={ce['total_violations']} "
                  f"{','.join(ce['violation_types'])[:30]:30} "
                  f"{(li.street_address or '')[:32]}")

    asyncio.run(_main())
