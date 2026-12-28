"""Identify cash buyers from NC Register of Deeds recordings.

A "cash purchase" is a warranty deed recorded with NO simultaneous deed of
trust (mortgage). When someone buys a property with cash, there's no lender
requiring a deed of trust to be recorded alongside the warranty deed. So:
if a warranty deed appears in the index with the same grantee + date but no
matching deed of trust, that grantee is a cash buyer.

We query free NC ROD search portals via the existing rod/ vendor adapters
(Aumentum, CCHS, Cott, Logan), which handle the complex session/POST flows
each vendor requires. The adapters return RodDoc objects with grantor,
grantee, book/page, recorded_date, and doc_type — everything we need.

Counties in footprint and their ROD vendor:
  - Buncombe      — Aumentum  (registerofdeeds.buncombenc.gov)
  - Henderson     — CCHS      (us4.courthousecomputersystems.com/HendersonNCNW)
  - Cleveland     — CCHS      (us5.courthousecomputersystems.com/ClevelandNCNW)
  - Burke         — CCHS      (us5.courthousecomputersystems.com/BurkeNCNW)
  - Lincoln       — CCHS      (us4.courthousecomputersystems.com/LincolnNCNW)
  - McDowell      — Logan     (search.mcdowelldeeds.com)
  - Polk          — Cott      (cotthosting.com/ncpolkexternal)
  - Rutherford    — Cott      (cotthosting.com/NCRUTHERFORDEXTERNAL)
  - Transylvania  — Logan     (search.transylvaniadeeds.com)
  - Mitchell      — Logan     (search.mitchelldeeds.com)

Gaston removed 2026-10-03: it was listed here as Aumentum (deeds.gastongov.com),
but that host is confirmed dead (live-tested 2026-10-03 — TCP connects, TLS
handshake never completes, across 5+ attempts/timeout values and multiple
tools, with control hosts on the same network all answering normally).
Gaston moved its ROD to Courthouse Computer Systems on 2026-05-28; see
rod/aumentum.py's module docstring ("GASTON REMOVED 2026-10-03") and
rod/doc_images.py's `("NC","Gaston"): ("unreachable", ...)` entry, both
independently confirming the same dead host. No date-range sweep exists yet
against the real host (gastonnc.courthousecomputersystems.com, a DevExpress
"LRSearch" MVC app — `enrichment_gaston_rod.py` only has a per-owner-name
search built against it), so Gaston is dropped from this scraper's footprint
rather than silently wasting a timeout every run.

All 10 remaining counties have FREE, no-login online ROD search (index only;
document images may be pay-per-view but we only need index metadata).

Extract: grantee (buyer) name, property address (from legal description),
deed date, book/page, sale price if available. We flag cash buyers by
checking for the absence of a simultaneous deed of trust.

Listing type: UNKNOWN (cash buyer identification is a lead signal, not a
property listing per se — the enrichment pipeline later determines if
these buyers are investors worth tracking).
source: "national.cash_buyer_deeds"
"""
from __future__ import annotations

import base64
import re
from datetime import datetime, timedelta
from typing import Iterable

import httpx
import structlog
from tenacity import AsyncRetrying, retry_if_exception_type, stop_after_attempt, wait_exponential_jitter

from ...base_scraper import BaseScraper, OUTCOME_BLOCKED, OUTCOME_PARTIAL
from ...models import Listing, ListingType, PropertyKind
from ...rod import aumentum, cchs, cott, logan
from ...rod.cchs import CchsWall
from ...rod.models import RodDoc, normalize_doc_type, DOC_BUCKETS

log = structlog.get_logger()

# Look back this many days for recent recordings
LOOKBACK_DAYS = 30


# --------------------------------------------------------------------------- #
# Vendor dispatch                                                              #
# --------------------------------------------------------------------------- #
# Each entry: (county, vendor_module, discover_callable).
# The discover callables sweep recent recordings (all doc types) and return
# RodDoc lists. We then post-filter for warranty deeds + deeds of trust.

async def _aumentum_recent(state: str, county: str, days: int) -> list[RodDoc]:
    """Aumentum date-range sweep returns all doc types; we filter downstream."""
    return await aumentum._date_swept_docs(state, county, days, max_docs=500)


async def _cchs_recent(state: str, county: str, days: int) -> list[RodDoc]:
    """CCHS date-range sweep for ALL instrument types (empty instrumenttypes
    param returns everything in the date window)."""
    today = datetime.now()
    from_date = today - timedelta(days=max(1, days))
    # Use empty instrument types to get ALL recordings, not just NOD/sold.
    return await cchs._cchs_fetch(state, county, "", from_date, today,
                                  max_docs=500, sold=True)


async def _cott_recent(state: str, county: str, days: int) -> list[RodDoc]:
    """Cott/Manatron: use the NOD sweep which returns all docs in the date
    window (the grid shows everything; doc-type filtering is post-parse).
    We call discover_recent_nods which internally filters, but also
    discover_recent_sold_recordings for deeds. To get ALL recent docs we
    need to hit the date-range form directly.

    2026-10-04 (national.* extraction-completeness audit, batch 15):
    LIVE-VERIFIED this has NEVER actually returned data for either of its
    two counties (Polk, Rutherford) -- the posted field names
    ("ctl00$cphMain$txtFromDate" etc.) don't exist anywhere on either
    county's real SrchName.aspx page, so the POST silently lands back on
    the same page with no search ever run and `_parse_grid` correctly
    finds no grid -- a silent, indistinguishable-from-a-quiet-month zero.
    Root cause differs by county, confirmed live:

      * Rutherford -- SrchName.aspx is a login/guest-registration gate
        (`ctl00$cphMain$blkLogin$...`), and clicking "Sign in as a Guest"
        does NOT grant anonymous access here (unlike the newer Cott
        RecordRoom product rod/cott_recordroom.py already uses for SC
        Union) -- it returns "Application Received and Pending Review...
        FURTHER ACTION REQUIRED... We require a form to be completed,
        signed and submitted..." A genuine registration-approval wall:
        no credentials to defeat, but real identity/paperwork is required
        before any search exists, which this engine cannot complete on
        its own (HERMES rule 3: no logins the robot holds).

      * Polk -- NO login gate at all (served as "Guest User" immediately).
        The real date-range search lives behind a separate "Date" nav
        button (`ctl00$NavMenuIdxRec$btnNav_IdxRec_Date_NEW`) that swaps
        in a DIFFERENT form
        (`ctl00$cphMain$tcMain$tpNewSearch$ucSrchDates$txtFiledFrom` /
        `txtFiledThru` / `btnSearch`) inside an ASP.NET AJAX UpdatePanel.
        This is a genuine CODE BUG, not a wall -- confirmed reachable
        (clicking the Date nav correctly returns "eSearch | Date Range
        Search" with those real field names) -- but the final async
        postback to btnSearch did not complete end-to-end in this
        session's investigation (the TabContainer's ActiveTab client
        state needs more work; see scratchpad probes from this session).
        NOT fixed this batch rather than ship an unverified guess; left
        as a confirmed, scoped gap for a follow-up session instead of a
        mysterious silent zero.

    The behavior below is UNCHANGED (still a safe no-op), with logging
    added so this reports as a diagnosed, explained zero instead of an
    indistinguishable "ran clean, found nothing this month."
    """
    if (state, county) not in cott.COTT_COUNTIES:
        return []
    base = cott.COTT_COUNTIES[(state, county)]
    today = datetime.utcnow()
    from_date = today - timedelta(days=max(1, days))
    from ...http_client import client as _client
    from ...rod.aumentum import _extract_hidden, _parse_grid
    try:
        async with _client(timeout=30.0) as c:
            # Retried up to 3 times (short exponential-jitter backoff) on a transport
            # error or timeout -- http_client.client()'s own docstring says callers
            # must wrap their own retries, and this bare call had none: a single
            # connection reset/timeout here used to be silently swallowed by the
            # bare except below and converted to a plain [] -- indistinguishable
            # from this county genuinely having nothing new. Same shape already
            # fixed elsewhere in this repo (arcgis_webmap.query_features(),
            # spartan_weekly_legals.py, sc_probate_net.py's own multi-step
            # postback). A real non-200 status is still checked below, unretried.
            async for attempt in AsyncRetrying(
                stop=stop_after_attempt(3),
                wait=wait_exponential_jitter(initial=1, max=8),
                retry=retry_if_exception_type((httpx.TransportError, httpx.TimeoutException, TimeoutError)),
                reraise=True,
            ):
                with attempt:
                    r = await c.get(f"{base}/SrchName.aspx")
            if r.status_code != 200:
                return []
            html = r.text
            if "blkLogin$btnGuestLogin" in html or "blkLogin$txtUsername" in html:
                # See docstring: this county's Cott deployment is a real
                # registration/login gate (NOT the anonymous-guest Cott
                # RecordRoom product). Confirmed for Rutherford; checked
                # live here in case a future county onboarded via the same
                # pattern, rather than hardcoding the county name.
                log.warning("cash_buyer_deeds.cott_registration_wall",
                            county=county, state=state,
                            reason="login/guest-registration gate, no anonymous access")
                return []
            viewstate = _extract_hidden(html, "__VIEWSTATE")
            generator = _extract_hidden(html, "__VIEWSTATEGENERATOR")
            event_val = _extract_hidden(html, "__EVENTVALIDATION")
            # `_extract_hidden` returns "" both when the field is genuinely
            # absent (real fetch failure) AND when it's present with a
            # legitimately empty value -- live-verified 2026-10-04: Polk's
            # real page ships `name="__VIEWSTATE" ... value=""` (empty by
            # design, not missing). The old `if not viewstate: return []`
            # treated Polk's normal page shape as a fetch failure and bailed
            # out BEFORE ever attempting the search POST, which is why the
            # field-mismatch diagnostic below could never fire for it.
            # Distinguish "field missing" from "field empty" by checking the
            # raw HTML for the field name itself.
            if not viewstate and "__VIEWSTATE" not in html:
                return []
            # Post a date-range search with no name and no type filter
            data = {
                "__VIEWSTATE": viewstate,
                "__VIEWSTATEGENERATOR": generator,
                "__EVENTVALIDATION": event_val,
                "ctl00$cphMain$txtFromDate": from_date.strftime("%m/%d/%Y"),
                "ctl00$cphMain$txtThroughDate": today.strftime("%m/%d/%Y"),
                "ctl00$cphMain$txtFromRecordDate": from_date.strftime("%m/%d/%Y"),
                "ctl00$cphMain$txtThroughRecordDate": today.strftime("%m/%d/%Y"),
                "ctl00$cphMain$btnSearch": "Search",
            }
            # Same retry cushioning as the GET above -- the real search POST is
            # just as exposed to a transient transport/timeout blip, and losing
            # it zeroes the sweep the exact same silent way.
            async for attempt in AsyncRetrying(
                stop=stop_after_attempt(3),
                wait=wait_exponential_jitter(initial=1, max=8),
                retry=retry_if_exception_type((httpx.TransportError, httpx.TimeoutException, TimeoutError)),
                reraise=True,
            ):
                with attempt:
                    r2 = await c.post(f"{base}/SrchName.aspx", data=data,
                                      headers={"Referer": f"{base}/SrchName.aspx"})
            if r2.status_code != 200:
                return []
            docs = _parse_grid(r2.text, county, state)
            if not docs:
                # Known-confirmed for Polk (see docstring): this form shape
                # needs the "Date" nav + ucSrchDates fields instead of the
                # ones posted above, which don't exist on the real page.
                log.warning("cash_buyer_deeds.cott_field_mismatch",
                            county=county, state=state,
                            reason="posted search fields not found on live form; "
                                   "see module docstring, needs Date-nav flow")
            return docs
    except Exception:
        return []


async def _logan_recent(state: str, county: str, days: int) -> list[RodDoc]:
    """Logan 'The Lookup' — sweep recent recordings for ALL distress codes
    plus deed codes. Logan's date-range search requires specific instrument
    codes; we include deed-type codes to capture warranty deeds + DOTs.

    2026-10-13 (source-completeness audit, Pattern C re-check): this
    scraper's whole purpose is to identify cash buyers from INDEX metadata
    (grantor/grantee/consideration/excise stamp) -- the three Logan
    counties here (McDowell, Transylvania, Mitchell) are all registered
    "free" in rod/doc_images.py's COUNTY_IMAGE_STATUS, and
    rod.logan._parse_records already captures each row's free
    `view_image.php?key=...` image key into `raw['logan']['image_key']`
    (added 2026-10-13, same session as rod.logan's own
    `discover_recent_nods(fetch_images=True)`). That key is scoped to the
    PHPSESSID that rendered it (rod.logan's own module docstring) -- dead
    to any later, separate request -- so it must be resolved to real bytes
    HERE, inside this same still-open session, exactly like
    `discover_recent_nods(fetch_images=True)` already does for its
    narrower distress-only sweep. Previously this function returned the
    parsed docs as-is and the session closed before anything downstream
    could use image_key, silently discarding a free, already-identified
    document image every run. Budget-capped to the CASH-BUYER subset of
    this sweep's own docs (not every row) so a high-volume county/window
    can't multiply this scraper's request count unboundedly."""
    host = logan.LOGAN_COUNTIES.get((state, county))
    if not host:
        return []
    # Include deed-related codes alongside distress codes
    all_codes = logan.DISTRESS_CODES + (
        "DEED", "WD", "D/T", "MORT", "MORTGAGE", "SAT", "REL",
        "ASSIGN", "QC", "QCD",
    )
    today = datetime.utcnow()
    frm = today - timedelta(days=max(1, days))
    fmt = lambda d: f"{d.month:02d}/{d.day:02d}/{d.year}"  # noqa: E731
    codes = "&".join(f"instType[InstCodes][{c}]={c}" for c in all_codes)
    body = f"searchType=it&start_date={fmt(frm)}&end_date={fmt(today)}&{codes}"
    try:
        from ...http_client import client as _client
        async with _client(timeout=60.0) as c:
            # Retried up to 3 times (short exponential-jitter backoff) on a transport
            # error or timeout, one retry budget per call -- http_client.client()'s
            # own docstring says callers must wrap their own retries, and this
            # three-call session (GET the form, POST to mint a search token, POST
            # the real search submission) carried none. A single transient blip on
            # any one of the three used to be swallowed whole by the bare except
            # below and converted to a plain [] -- silently zeroing this county's
            # entire cash-buyer sweep for the run, indistinguishable from a
            # genuinely quiet month, and because this scraper is registered in
            # main.DATELESS_OK_SOURCES (no fallback date window) that zero could
            # not even self-heal on a later run. Same shape already fixed
            # elsewhere in this repo (arcgis_webmap.query_features(),
            # spartan_weekly_legals.py, sc_probate_net.py's own multi-step
            # postback). A real bad HTTP status or a missing token is still
            # checked below, unretried.
            async for attempt in AsyncRetrying(
                stop=stop_after_attempt(3),
                wait=wait_exponential_jitter(initial=1, max=8),
                retry=retry_if_exception_type((httpx.TransportError, httpx.TimeoutException, TimeoutError)),
                reraise=True,
            ):
                with attempt:
                    await c.get(f"{host}/index.php")
            async for attempt in AsyncRetrying(
                stop=stop_after_attempt(3),
                wait=wait_exponential_jitter(initial=1, max=8),
                retry=retry_if_exception_type((httpx.TransportError, httpx.TimeoutException, TimeoutError)),
                reraise=True,
            ):
                with attempt:
                    acc = await c.post(f"{host}/index.php", data={"Accept": "Accept"})
            m = logan._TOKEN_RE.search(acc.text)
            if not m:
                return []
            token = m.group(1)
            async for attempt in AsyncRetrying(
                stop=stop_after_attempt(3),
                wait=wait_exponential_jitter(initial=1, max=8),
                retry=retry_if_exception_type((httpx.TransportError, httpx.TimeoutException, TimeoutError)),
                reraise=True,
            ):
                with attempt:
                    r = await c.post(f"{host}/content.php?{token}", content=body,
                                     headers={"Content-Type": "application/x-www-form-urlencoded"})
            if r.status_code != 200:
                return []
            docs = logan._parse_records(r.text, state, county)
            candidates = _identify_cash_buyers(docs)
            fetched = 0
            for d in candidates:
                if fetched >= logan._MAX_IMAGES_PER_SWEEP:
                    break
                logan_raw = d.raw.get("logan") or {}
                key = logan_raw.get("image_key")
                if not key:
                    continue
                fetched += 1
                got = await logan._fetch_doc_image(c, host, key)
                if got:
                    data, ct = got
                    logan_raw["image"] = {
                        "mime": ct, "bytes": len(data),
                        "data_uri": f"data:{ct};base64,{base64.b64encode(data).decode('ascii')}",
                    }
            return docs
    except Exception:
        return []


VENDOR_DISPATCH: tuple[tuple[str, str, callable], ...] = (
    ("Buncombe", "NC", _aumentum_recent),
    # Gaston removed 2026-10-03 — dead Aumentum host, see module docstring.
    ("Henderson", "NC", _cchs_recent),
    # Burke and Cleveland (us5) removed 2026-12-28: refused (403), rest on every machine.
    ("Lincoln", "NC", _cchs_recent),
    ("McDowell", "NC", _logan_recent),
    ("Polk", "NC", _cott_recent),
    ("Rutherford", "NC", _cott_recent),
    ("Transylvania", "NC", _logan_recent),
    ("Mitchell", "NC", _logan_recent),
)


# --------------------------------------------------------------------------- #
# Doc-type classification for cash-buyer detection                             #
# --------------------------------------------------------------------------- #
# Warranty deed = property conveyance (buyer takes title).
# Deed of trust = mortgage equivalent in NC (lender holds title as security).
# A warranty deed with NO simultaneous deed of trust = cash purchase.

_WARRANTY_DEED_KEYWORDS = (
    "WARRANTY DEED", "WD", "GENERAL WARRANTY", "SPECIAL WARRANTY",
    "DEED",  # bare "DEED" is often a warranty deed in NC CCHS systems
)
_DEED_OF_TRUST_KEYWORDS = (
    "DEED OF TRUST", "D/T", "DT", "DOT", "TRUST DEED", "MORTGAGE",
    "MORT", "DEED OF TR",
)
# Exclude these from "DEED" generic match — they're NOT warranty deeds
_NON_WARRANTY_DEED_TYPES = (
    "TRUSTEE", "TRUSTEES", "COMMISSIONER", "EXECUTOR", "ADMINISTRATOR",
    "QUITCLAIM", "QUIT CLAIM", "QC", "TAX DEED", "SHERIFF", "FORECLOSURE",
    "DISTRIBUTION", "DEVISE", "PERSONAL REPRESENTATIVE", "GIFT",
)


def _is_warranty_deed(doc_type: str | None) -> bool:
    """True if the doc type looks like a warranty deed (property conveyance)."""
    if not doc_type:
        return False
    s = doc_type.upper().strip()
    # Check non-warranty exclusions first
    if any(kw in s for kw in _NON_WARRANTY_DEED_TYPES):
        return False
    # Explicit warranty deed keywords
    if any(kw in s for kw in ("WARRANTY", "WD", "GENERAL WARRANTY", "SPECIAL WARRANTY")):
        return True
    # CCHS uses bare "DEED" for warranty deeds
    if s == "DEED":
        return True
    return False


def _is_deed_of_trust(doc_type: str | None) -> bool:
    """True if the doc type is a deed of trust (NC mortgage equivalent)."""
    if not doc_type:
        return False
    s = doc_type.upper().strip()
    return any(kw in s for kw in _DEED_OF_TRUST_KEYWORDS)


# --------------------------------------------------------------------------- #
# Address extraction                                                           #
# --------------------------------------------------------------------------- #
_ADDR_RE = re.compile(
    r"\d+\s+[A-Z][\w .'#-]+"
    r"(?:\s+(?:St|Street|Rd|Road|Dr|Drive|Ave|Avenue|Ln|Lane|Ct|Court|"
    r"Blvd|Boulevard|Hwy|Highway|Pl|Place|Way|Cir|Circle|Trl|Trail|"
    r"Pkwy|Parkway|Ter|Terrace))\b\.?",
    re.I,
)


def _extract_address(text: str | None) -> str | None:
    if not text:
        return None
    m = _ADDR_RE.search(text)
    return m.group().strip().rstrip(".") if m else None


def _addr_match(a: str, b: str) -> bool:
    """Fuzzy address match — normalize and compare."""
    def norm(s: str) -> str:
        return re.sub(r"[^a-z0-9]", "", s.lower())
    return norm(a) == norm(b)


# --------------------------------------------------------------------------- #
# Cash-buyer identification                                                    #
# --------------------------------------------------------------------------- #
def _identify_cash_buyers(deeds: list[RodDoc]) -> list[RodDoc]:
    """Given a list of RodDoc records, identify warranty deeds that have no
    matching deed of trust (cash purchases).

    A warranty deed is a "cash purchase" if:
    1. It's classified as a warranty deed
    2. No deed of trust exists with the same grantee + similar date
       (within 3 days) for the same property
    """
    # Index deeds of trust by grantee for quick lookup
    dots_by_grantee: dict[str, list[RodDoc]] = {}
    for d in deeds:
        if _is_deed_of_trust(d.doc_type) and d.grantee:
            key = d.grantee.lower().strip()
            dots_by_grantee.setdefault(key, []).append(d)

    cash_deeds: list[RodDoc] = []
    for d in deeds:
        if not _is_warranty_deed(d.doc_type):
            continue
        grantee = (d.grantee or "").lower().strip()
        if not grantee:
            continue

        # Check if there's a matching deed of trust
        matching_dots = dots_by_grantee.get(grantee, [])
        has_dot = False
        for dot in matching_dots:
            # Same grantee, within 3 days
            if d.recorded_date and dot.recorded_date:
                date_diff = abs(
                    (d.recorded_date - dot.recorded_date).total_seconds()
                )
                if date_diff <= 3 * 86400:  # 3 days
                    has_dot = True
                    break
            elif not d.recorded_date or not dot.recorded_date:
                # No date to compare — can't confirm DOT match, be conservative
                # and skip (don't flag as cash buyer)
                has_dot = True
                break

        if not has_dot:
            cash_deeds.append(d)

    return cash_deeds


# --------------------------------------------------------------------------- #
# RodDoc -> Listing conversion                                                 #
# --------------------------------------------------------------------------- #
def _deed_to_listing(deed: RodDoc, source_url: str) -> Listing | None:
    """Convert a cash-buyer deed record to a Listing."""
    grantee = deed.grantee
    if not grantee:
        return None

    recorded = deed.recorded_date
    book = deed.book
    page = deed.page
    county = deed.county
    price = deed.consideration_amount

    # NC excise tax stamp = $1 per $500 of consideration. When the index
    # omits the sale price (consideration None) but carries the stamp, the
    # sale price back-computes as stamp x 500.
    stamp = deed.excise_tax_stamp
    price_from_stamp = False
    if price is None and stamp is not None:
        try:
            price = float(stamp) * 500.0
            price_from_stamp = True
        except (TypeError, ValueError):
            price = None

    address = _extract_address(deed.notes)

    # Logan counties only (McDowell/Transylvania/Mitchell): the free recorded
    # deed image _logan_recent already resolved inline (see its own
    # docstring), embedded as a data: URI since the fetch key dies outside
    # the session that rendered it. Nests inside the already-"*"-registered
    # "cash_buyer_deeds" raw block, so no new RAW_KEEP entry is needed.
    document_image = ((deed.raw or {}).get("logan") or {}).get("image")

    description_parts = []
    if grantee:
        description_parts.append(f"Grantee: {grantee}")
    if deed.grantor:
        description_parts.append(f"Grantor: {deed.grantor}")
    if book and page:
        description_parts.append(f"Book {book} Page {page}")
    if price:
        description_parts.append(f"Sale price: ${price:,.0f}")
    description_parts.append("Cash purchase (no deed of trust)")

    return Listing(
        source="national.cash_buyer_deeds",
        source_url=source_url,
        listing_type=ListingType.UNKNOWN,
        property_kind=PropertyKind.UNKNOWN,
        street_address=address,
        county=county,
        state=deed.state,
        parcel_id=deed.parcel_id,  # strengthens dedupe (parcel-match tax/foreclosure twin)
        legal_description=deed.notes,
        case_number=f"{county}:{book or '???'}/{page or '???'}" if book or page else None,
        owner_name=grantee,
        plaintiff=None,
        defendant=None,
        trustee=None,
        sale_date=recorded,
        judgment_amount=price,
        description=" | ".join(description_parts),
        first_seen=datetime.utcnow(),
        last_seen=datetime.utcnow(),
        raw={
            "cash_buyer_deeds": {
                "county": county,
                "doc_type": deed.doc_type,
                "book": book,
                "page": page,
                "grantor": deed.grantor,
                "grantee": grantee,
                "price": price,
                "excise_tax_stamp": stamp,
                "price_from_stamp": price_from_stamp,
                "recorded_date": recorded.isoformat() if recorded else None,
                "is_cash_buyer": True,
                "instrument_no": deed.instrument_no,
                "parcel_id": deed.parcel_id,
                "document_image": document_image,
            },
        },
    )


# --------------------------------------------------------------------------- #
# Source URL lookup per county                                                 #
# --------------------------------------------------------------------------- #
def _source_url(state: str, county: str) -> str:
    """Return the public ROD search page URL for logging/transparency."""
    if (state, county) in aumentum.AUMENTUM_COUNTIES:
        return f"{aumentum.AUMENTUM_COUNTIES[(state, county)]}/SrchName.aspx"
    if (state, county) in cchs.CCHS_COUNTIES:
        host, app, _ = cchs.CCHS_COUNTIES[(state, county)]
        return f"https://{host}.courthousecomputersystems.com/{app}/realestatesearch.asp"
    if (state, county) in cott.COTT_COUNTIES:
        return f"{cott.COTT_COUNTIES[(state, county)]}/SrchName.aspx"
    if (state, county) in logan.LOGAN_COUNTIES:
        return f"{logan.LOGAN_COUNTIES[(state, county)]}/index.php"
    return ""


# --------------------------------------------------------------------------- #
# Scraper class                                                                #
# --------------------------------------------------------------------------- #
class CashBuyerDeeds(BaseScraper):
    slug = "national.cash_buyer_deeds"
    name = "Cash Buyer Deeds (NC ROD: 8 counties)"
    category = "cash_buyer"
    expected_min_count = 0
    # 2026-12-17: raised 300 -> 900 (3x), same proven-shape justification as
    # greenwood_corebtpay_delinquent_tax.py's measured 3x bump: self.partial
    # already banks each county as it finishes (see the comment above), so
    # more time is strictly additive -- never a downside -- for a scraper
    # whose timeouts were shipping salvaged=245 instead of a full 10-county
    # sweep.
    timeout_s = 900.0

    async def fetch(self) -> Iterable[Listing]:
        # self.partial, not a local list (2026-10-08): ten county ROD sweeps run one after another
        # inside a 300 s soft timeout, and every timeout since 2026-09 shipped 0 rows although the
        # counties finished before the cut-off had produced theirs.
        out = self.partial
        # 2026-10-14 (silent-failure sweep follow-up item 1): CCHS (Burke/Cleveland/
        # Lincoln/Henderson) is a Cloudflare-fronted vendor shared by 2 of this
        # scraper's 8 counties (Burke and Cleveland rest). Before this fix, a vendor-wide CCHS wall (the whole
        # host answering 403/challenge, not merely "no new recordings") landed in the
        # same `except Exception: continue` as a genuine zero-result county, so a
        # fully-blocked CCHS leg silently shrank the total instead of being visible.
        # _cchs_recent -> cchs._cchs_fetch now raises CchsWall specifically for that
        # case (see rod/cchs.py), so it's counted here separately from any other
        # failure/empty reason.
        cchs_attempted = 0
        cchs_walled = 0
        for county, state, vendor_fn in VENDOR_DISPATCH:
            src_url = _source_url(state, county)
            is_cchs_county = (state, county) in cchs.CCHS_COUNTIES
            if is_cchs_county:
                cchs_attempted += 1
            try:
                docs = await vendor_fn(state, county, LOOKBACK_DAYS)
            except CchsWall as exc:
                cchs_walled += 1
                log.warning("cash_buyer_deeds.cchs_wall", county=county,
                            error=str(exc)[:200])
                continue
            except Exception as exc:
                log.warning("cash_buyer_deeds.fetch_fail", county=county,
                            error=str(exc)[:200])
                continue

            if not docs:
                log.info("cash_buyer_deeds.no_docs", county=county)
                continue

            log.info("cash_buyer_deeds.fetched", county=county,
                     total_docs=len(docs))

            # Identify cash buyers (warranty deeds without matching DOTs)
            cash_deeds = _identify_cash_buyers(docs)
            log.info("cash_buyer_deeds.identified", county=county,
                     total_deeds=len(docs), cash_buyers=len(cash_deeds))

            for deed in cash_deeds:
                li = _deed_to_listing(deed, src_url)
                if li:
                    out.append(li)

        if cchs_attempted and cchs_walled == cchs_attempted:
            # Every CCHS county in this sweep was wall-blocked -- a distinct,
            # countable signal instead of folding into whatever the other (non-
            # CCHS) counties still contributed. See rod/cchs.py's CchsWall and
            # base_scraper's OUTCOME_PARTIAL/OUTCOME_BLOCKED.
            self.last_outcome = OUTCOME_PARTIAL if out else OUTCOME_BLOCKED
            self.last_reason = (
                f"CCHS vendor wall-blocked for all {cchs_walled} CCHS counties in "
                f"this sweep (Henderson/Lincoln) — other, non-CCHS "
                f"counties in this run are unaffected")
            log.warning("cash_buyer_deeds.cchs_all_walled", walled=cchs_walled,
                        attempted=cchs_attempted, total_rows=len(out))

        return list(out)
