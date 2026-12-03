"""Richland County SC marriage license CONFIRMATION check (``MarriageLicenseCertifiedCopy`` --
the Probate Court's certified-copy-order portal). A SEPARATE host/app from
``greenville_marriage_license.py``'s ``apps/MLSearch`` -- a different county, a different
vendor-built WebForms app, and (critically) a DIFFERENT search shape: Greenville discovers an
unknown spouse from one name; Richland only CONFIRMS a license when BOTH parties' full names are
already known. See that module's own docstring for the shared WebForms postback mechanics this
one reuses; only the live-verified specifics below are Richland's own.

READ THIS BEFORE CHANGING THE PRODUCER SHAPE. This is NOT a discovery producer like Greenville's.
A board row only yields a search here when its own ``owner_name`` string already names TWO real
people (e.g. a married couple listed as joint/tenancy-by-entirety co-owners, "SMITH JOHN &
SMITH MARY"). It can never find an unknown spouse for a single-owner row -- there is nothing to
search with. Expected yield is therefore narrow: only the subset of Richland rows whose owner
string already carries two full person names, not a general sweep of Richland's person rows.

VERIFIED LIVE 2026-12-03 (direct httpx GET/POST against the real site, no browser, no CAPTCHA,
no login -- same no-automation-obstacle finding as Greenville, independently re-confirmed here):

1. ``GET https://www7.richlandcountysc.gov/MarriageLicenseCertifiedCopy/default.aspx`` returns a
   plain ASP.NET WebForms page (``<form method="post" action="./default.aspx" id="ctl01"
   enctype="multipart/form-data">``) with SEVEN hidden state fields -- ``__LASTFOCUS``,
   ``__EVENTTARGET``, ``__EVENTARGUMENT``, ``__VIEWSTATE``, ``__VIEWSTATEGENERATOR``,
   ``__VIEWSTATEENCRYPTED`` (present but empty, unlike Greenville which has no such field at all),
   ``__EVENTVALIDATION`` -- all of which must be echoed back on POST. Despite the page's declared
   ``multipart/form-data`` enctype, a plain ``application/x-www-form-urlencoded`` POST (httpx's
   default for a dict ``data=``) is accepted and processed correctly by the ASP.NET backend
   (confirmed live: both probe POSTs below returned real, correctly-rendered server responses,
   not a encoding-mismatch error) -- ASP.NET's ``Request.Form`` collection parses either encoding
   identically, so no multipart encoding is needed here.
2. FOUR real search fields, First/Last split per party (not single combined-name fields like
   Greenville's ``txt_BrideName``): ``ctl00$MainContent$txtNameFirstA``,
   ``ctl00$MainContent$txtNameLastA`` (Party A), ``ctl00$MainContent$txtNameFirstB``,
   ``ctl00$MainContent$txtNameLastB`` (Party B). The page's own caption confirms order doesn't
   matter: "Party names can be in any order." The Search control,
   ``<input type="submit" name="ctl00$MainContent$btnContinue" value="Continue" ...>``, is a REAL
   HTML submit button (unlike Greenville's ``javascript:__doPostBack(...)`` link) -- a plain POST
   with ``ctl00$MainContent$btnContinue=Continue`` plus the four name fields and the seven hidden
   fields reproduces it exactly; ``__EVENTTARGET``/``__EVENTARGUMENT`` stay blank the whole time
   (a server ``Button`` control posts back via its own name being present, not a
   ``__doPostBack`` call -- confirmed live, both probes below processed correctly with both left
   blank).
3. ALL FOUR fields are server-side REQUIRED, not merely client-side-validated: a deliberate
   last-name-only probe (``txtNameLastA="Smith"``, both first names blank) came back with
   ``<span id="MainContent_lblError" class="error">Party A first name is required.</span>`` --
   i.e. unlike Greenville, a single-sided or partial search is not just unproductive here, the
   SERVER REFUSES it outright. This module therefore never attempts a search unless it already
   has a non-blank first AND last name for BOTH parties.
4. The SAME ``<span id="MainContent_lblError" class="error">`` that carries that validation
   message also carries the real search result: a deliberately MISMATCHED real test pair
   (Party A "John Smith" / Party B "Mary Smith", a combination that does not name a real married
   couple on file) returned ``0 licenses found for names entered.`` -- a genuine, dynamic,
   zero-result answer, not a blind payment funnel (this is the live confirmation behind this
   module's whole reason to exist: the memory file this module was built from explicitly flagged
   that this needed to be checked and not assumed). The message is always "<N> license(s) found
   for names entered.", so ``N`` is parsed directly off this span rather than guessing a page
   layout for the (unobserved this pass) N>=1 case.
5. CRITICAL LIMITATION, confirmed by what is and is NOT on this page: a found license is reported
   only as a COUNT (N>=1). This portal's whole purpose is to route a found license into a PAID
   ($8) certified-copy mail-order flow (static page text: "If you find the license you are
   searching for, you can order it online only by following the instructions below" /
   "Fee: The fee is $8.00 per copy"), not to publish license numbers, dates, or book/page -- there
   is no further detail to extract even on a match. ``raw['marriage_license']['license_date']``,
   ``['license_no']``, ``['book']``, ``['page']`` are therefore always ``None`` here (unlike
   Greenville, which reads real values off its results table). A match found this way answers
   only "are these two co-owners married to each other, per Richland Probate Court" -- it is a
   CONFIRMATION of a relationship already suspected from the board's own two co-owner names, not
   a new fact about who the spouse is.

SCOPE. Richland only. A board row is a candidate only when its own ``owner_name`` splits (via
``quiet_title.names.split_owners`` -- the same shared splitter ``enrichment_heir_candidates.py``
already uses for a combined "owner-of-record string ... ('DOE JOHN HEIRS; DOE MARY')") into
EXACTLY two parts. Party A is parsed with ``rod.nc_chain.parse_owner`` (the same entity-detector
Greenville's module uses) as a normal, independent "LAST FIRST MIDDLE" county-roll name. Party B
is reconciled against Party A's OWN last name by ``_second_owner`` -- NOT parsed as an
independent name the naive way Party A is: a live sample of real Richland board rows (2026-12-03,
pulled read-only via ``board_stream.iter_board_rows`` while building this module) found the clear
majority of genuine two-owner rows write the shared-surname shape
"LASTNAME FIRST1 MI1 & FIRST2 MI2" ('CHRISTIE CHARLES C & CASSANDRA J', 'FRYAR THOMAS M & KAREN
N') -- treating "CASSANDRA J" as an independent name backwards-parses it as last name "Cassandra",
first name "J". See ``_second_owner``'s own docstring for exactly how a trailing single-letter
token (shared surname) is told apart from a trailing multi-letter one (Party B's own distinct
surname, 'SUMTER SHIRLEY A & CONNIE D GADSDEN') and how joint-tenancy noise words ("RON HILDRETH
/JTWRS", "DENISE SURVIVORSHIP") are stripped first. A single-owner row, an entity owner on either
side, or a co-owner that still has no first AND last name after this reconciliation is skipped
before any network call -- same discipline as Greenville's entity-skip, just gating on "two
complete person names" instead of "one non-entity name". Flag ``FORECLOSURE_RICHLAND_MARRIAGE``
(default 1) gates the whole pass. A board row that already carries a ``raw['marriage_license']``
block (from this module, Greenville's, or any other producer) is skipped.

Writes the exact same ``raw['marriage_license']`` shape ``rod/register_checks.py``'s
``marriage_block``/``no_match_block`` and ``greenville_marriage_license.py`` use (``spouse_name``,
``license_date``, ``county_issued``, ``book``, ``page``, ``license_no``, ``match_confidence``,
``searched_name``, ``source``, ``checked_at`` / ``{'status': 'no_match', ...}``, plus an extra
``licenses_found`` count this module alone reports) -- only ``source`` differs
(``"richland_marriage_license"``), so the gap-matrix cube's existing "is this cell checked" logic
needs no new code to read it. ``match_confidence`` is always ``"high"`` on a match: both parties'
COMPLETE names (first and last, both sides) were supplied and the server's own validation is
strict about requiring them, a stronger basis than Greenville's single fuzzy-matched name.
"""
from __future__ import annotations

import asyncio
import os
import re
from datetime import datetime, timezone
from typing import Optional

import httpx
import structlog
from tenacity import AsyncRetrying, retry_if_exception_type, stop_after_attempt, wait_exponential_jitter

from ...config import RuntimeConfig
from ...models import Listing
from ...name_normalize import is_entity
from ...quiet_title.names import split_owners
from ...rod.nc_chain import OwnerName, parse_owner, party_name

log = structlog.get_logger()

SOURCE = "richland_marriage_license"

BASE_URL = "https://www7.richlandcountysc.gov/MarriageLicenseCertifiedCopy/"
SEARCH_URL = BASE_URL + "default.aspx"

# Form field names, confirmed live 2026-12-03 off the real page (see module docstring points 1-2).
_FIELD_FIRST_A = "ctl00$MainContent$txtNameFirstA"
_FIELD_LAST_A = "ctl00$MainContent$txtNameLastA"
_FIELD_FIRST_B = "ctl00$MainContent$txtNameFirstB"
_FIELD_LAST_B = "ctl00$MainContent$txtNameLastB"
_BUTTON = "ctl00$MainContent$btnContinue"
_STATE_KEYS = ("__LASTFOCUS", "__EVENTTARGET", "__EVENTARGUMENT", "__VIEWSTATE",
               "__VIEWSTATEGENERATOR", "__VIEWSTATEENCRYPTED", "__EVENTVALIDATION")

_HIDDEN_RX = re.compile(r'<input type="hidden" name="([^"]+)"[^>]*value="([^"]*)"')
#: The one span that carries BOTH a field-validation error ("Party A first name is required.")
#: AND the real search result ("0 licenses found for names entered.") -- module docstring point 4.
_ERROR_SPAN_RX = re.compile(r'id="MainContent_lblError"[^>]*>([^<]*)</span>')
_COUNT_RX = re.compile(r"^\s*(\d+)\s+licenses?\s+found", re.I)

#: Joint-tenancy/survivorship words a SECOND co-owner's name segment sometimes trails ("RON
#: HILDRETH /JTWRS", "DENISE SURVIVORSHIP", "MICHAEL JTWRS", live board samples, 2026-12-03) --
#: none of them are part of a real person's name. The vocabulary mirrors block_binding.py's own
#: _NAME_NOISE list (same real-world tax-roll abbreviations: WROS/HUSBAND/WIFE/SURVIVOR/
#: SURVIVORSHIP/ENTIRETY/TENANTS/COMMON), plus JTWRS/JTRS/JT/TWRS, which that list does not carry
#: either. Verified disjoint from name_normalize._ENTITY_MARKERS (TRUST/LLC/INC/CORP/... are
#: deliberately NOT here) -- stripping these can never hide a real entity marker from is_entity().
_OWNER_NOISE = {"JTWRS", "JTRS", "JT", "TWRS", "WROS", "SURVIVOR", "SURVIVORSHIP", "TENANTS",
                "TENANCY", "ENTIRETY", "COMMON", "HUSBAND", "WIFE", "ETUX", "ETAL", "ET", "UX",
                "AL", "LE", "TEN"}

#: A board owner_name containing un-unescaped HTML ('&amp;', '&#39;') makes split_owners' own
#: ';'/'&'/'AND' split unreliable: the ';' terminating an HTML entity is itself one of
#: split_owners' own separators, so 'SC DEPT OF PARKS RECREATION &amp; TOURISM' silently splits
#: at the ';' inside '&amp;' instead of at a real owner boundary -- a live board sample
#: (2026-12-03) found this corrupts roughly a dozen distinct Richland rows into fake two-owner
#: shapes. None of it is this module's bug to fix (the board's own owner_name field was never
#: HTML-unescaped upstream of here); this module simply refuses to split a string it can't
#: trust, exactly the "skip when the shape is not genuinely two co-owners" discipline the module
#: docstring already commits to.
_HTML_ENTITY_RX = re.compile(r"&(?:amp|#\d+);", re.I)

#: Words a live board sample (2026-12-03) found inside '&'/'AND'-joined RICHLAND rows that are
#: NOT two people at all -- government agencies ('SC DEPT OF PARKS RECREATION & TOURISM',
#: 'RICHLAND COUNTY PARKS & RECREATION'), businesses ('NILSON VAN & STORAGE', 'SOUTHERN BELL TEL
#: & TEL', 'SPACE ROOFING & SHEET METAL', 'BLUE CROSS AND BLUE SHIELD...'), and one street
#: address that landed in the owner_name field by data-placement error ('... MAIN STREET AND ...
#: CONFEDERATE AVE'). None of these trip name_normalize._ENTITY_MARKERS (that list is built for
#: LLC/INC/TRUST/CHURCH/BANK-style corporate suffixes, not government-department or address
#: words), so this module carries its own small, deliberately narrow, NOT-exhaustive blocklist --
#: same spirit as block_binding.py's own _NAME_NOISE, just a different vocabulary for a different
#: false-positive class. A row tripping this is skipped, never searched.
_NON_PERSON_WORDS = {
    "DEPT", "DEPARTMENT", "COUNTY", "BOARD", "PARKS", "RECREATION", "TOURISM", "ZOO", "GARDEN",
    "TEL", "CROSS", "SHIELD", "STREET", "AVE", "AVENUE", "ROAD", "RD", "DRIVE", "DR", "LANE",
    "LN", "BLVD", "SITE", "STORAGE", "ROOFING", "METAL", "SHEET", "LAUNDRY", "CLEANERS",
    "ENVIRONMENTAL", "CONTROL", "BUDGET", "HEALTH",
}

ENV_FLAG = "FORECLOSURE_RICHLAND_MARRIAGE"
MAX_PER_RUN = int(os.environ.get("RICHLAND_MARRIAGE_MAX_PER_RUN", "40"))
BUDGET_S = float(os.environ.get("FORECLOSURE_RICHLAND_MARRIAGE_BUDGET_S", "600"))
PACING_S = float(os.environ.get("RICHLAND_MARRIAGE_PACING_S", "1.5"))


def _clean(text: Optional[str]) -> str:
    return " ".join((text or "").split())


def _hidden_fields(html: str) -> dict[str, str]:
    return {m.group(1): m.group(2) for m in _HIDDEN_RX.finditer(html or "")}


def _result_message(html: str) -> Optional[str]:
    m = _ERROR_SPAN_RX.search(html or "")
    return _clean(m.group(1)) if m else None


def _strip_owner_noise(part: str) -> str:
    """`part` as space-joined upper-case tokens with every _OWNER_NOISE word dropped."""
    toks = re.sub(r"[^A-Za-z ]", " ", part or "").upper().split()
    return " ".join(t for t in toks if t not in _OWNER_NOISE)


def _second_owner(part2: str, first_last: str) -> Optional[OwnerName]:
    """Party B's OwnerName from the SECOND of two split owner segments, reconciling a real,
    common tax-roll shape a live board sample (2026-12-03) surfaced: a joint owner sharing the
    FIRST owner's own surname is written with NO surname of its own -- 'CHRISTIE CHARLES C &
    CASSANDRA J' names Party B as "Christie, Cassandra J", not a person whose last name is
    literally "Cassandra". Treating each split segment as a fully independent name (the naive
    first version of this function, caught against real Richland rows before this module shipped)
    silently mis-splits the clear majority of real same-surname joint-owner rows backwards.

    is_entity() is checked on the raw segment, before any stripping (module's _OWNER_NOISE is
    verified disjoint from name_normalize._ENTITY_MARKERS regardless, so stripping first could
    never have hidden a real entity marker either -- checked this order anyway since the raw text
    is always a superset of the stripped one). A segment with an explicit comma ('SMITH, JANE A')
    is always its own independent name (the same surname-first convention party_name()/
    parse_owner() use elsewhere in this codebase) -- comma presence is this project's own signal
    for "this is a complete name on its own", so it is trusted over the shared-surname heuristic
    below. Without a comma, four shapes are tried in order on the noise-stripped tokens: (1) the
    first token literally repeats `first_last` -- the shared surname written out again rather
    than omitted ('SMITH JOHN & SMITH MARY'), so whatever follows it is first [middle]; (2) a
    single remaining token is a bare first name, still sharing `first_last` ('... & MICHAEL'
    after stripping a trailing 'JTWRS'); (3) two or more tokens ending in a SINGLE-LETTER token --
    that trailing letter is a middle initial, the surname is still shared ('CASSANDRA J' -> first
    Cassandra, middle J, shares the first owner's own surname); (4) anything else is read as this
    owner's own, genuinely distinct last name (the final token), with the first token as the
    first name and, when there are exactly three tokens, the middle one as a middle name
    ('CONNIE D GADSDEN', 'RON HILDRETH'). This loses precision only on a multi-word surname (a
    Hispanic double surname, 'MUNOZ MORA') and on a second segment that both drops its own
    surname AND happens to end in a token that merely looks like a middle initial -- both rare,
    flagged limitations, not a backwards-by-default bug."""
    if is_entity(part2):
        return None
    if "," in (part2 or ""):
        return party_name(part2)
    toks = _strip_owner_noise(part2).split()
    if not toks:
        return None
    if toks[0] == first_last:                      # the shared surname written out again
        rest = toks[1:]
        if not rest:
            return None
        return OwnerName(raw=part2, last=first_last, first=rest[0],
                         middle=rest[1] if len(rest) >= 2 else "")
    if len(toks) == 1:
        return OwnerName(raw=part2, last=first_last, first=toks[0])
    if len(toks[-1]) == 1:                                # trailing middle initial -> shared surname
        return OwnerName(raw=part2, last=first_last, first=toks[0], middle=toks[-1])
    middle = toks[1] if len(toks) >= 3 else ""             # a genuine, distinct last name of its own
    return OwnerName(raw=part2, last=toks[-1], first=toks[0], middle=middle)


def _plausible_name_token(tok: str) -> bool:
    """False for a bare single letter or a roman-numeral-only token ('I', 'II') -- a real
    first/last name component this module would actually submit to Richland's search, not an
    initial-only fragment or a suffix/phase-number stray left over from stripping ('PALMETTO
    TERRACE I & II', a live board sample, 2026-12-03: an apartment complex's two phases, not two
    people)."""
    return len(tok) >= 2 and not re.fullmatch(r"[IVX]+", tok)


def _two_owners(owner_name: str) -> Optional[tuple[OwnerName, OwnerName]]:
    """The two co-owners a board ``owner_name`` string names when it genuinely carries TWO full
    person names (first AND last, both sides) -- Richland's search requires all four fields
    (module docstring point 3), so a row missing either name on either side can never be searched
    here. None for a single-owner row, an entity owner on either side, a co-owner missing a first
    name, an HTML-entity-corrupted string (_HTML_ENTITY_RX), a government/business/address word
    on either side (_NON_PERSON_WORDS), or a name component too short/numeral-only to be a real
    search term (_plausible_name_token). See _second_owner() for why Party B is reconciled
    against Party A's own last name rather than parsed as a fully independent segment."""
    if _HTML_ENTITY_RX.search(owner_name or ""):
        return None
    parts = split_owners(owner_name)
    if len(parts) != 2:
        return None
    if any(w in _NON_PERSON_WORDS
           for p in parts for w in re.sub(r"[^A-Za-z ]", " ", p).upper().split()):
        return None
    a = parse_owner(parts[0])
    if a is None or a.entity or not (a.first and a.last):
        return None
    if not (_plausible_name_token(a.first) and _plausible_name_token(a.last)):
        return None
    b = _second_owner(parts[1], a.last)
    if b is None or not (b.first and b.last):
        return None
    if not (_plausible_name_token(b.first) and _plausible_name_token(b.last)):
        return None
    return a, b


async def _fetch_state(client: httpx.AsyncClient) -> dict[str, str]:
    async for attempt in AsyncRetrying(
        stop=stop_after_attempt(3),
        wait=wait_exponential_jitter(initial=1, max=8),
        retry=retry_if_exception_type((httpx.TransportError, httpx.TimeoutException, TimeoutError)),
        reraise=True,
    ):
        with attempt:
            r = await client.get(SEARCH_URL)
    r.raise_for_status()
    return {k: v for k, v in _hidden_fields(r.text).items() if k in _STATE_KEYS}


async def _search(client: httpx.AsyncClient, first_a: str, last_a: str,
                   first_b: str, last_b: str) -> tuple[str, int]:
    """(status, count). status: 'ok' | 'error'. count is the real "<N> licenses found" number
    Richland reported (module docstring point 4); only meaningful when status == 'ok'."""
    state = await _fetch_state(client)
    if not state.get("__VIEWSTATE"):
        return "error", 0
    data = {k: state.get(k, "") for k in _STATE_KEYS}
    data.update({
        _FIELD_FIRST_A: first_a, _FIELD_LAST_A: last_a,
        _FIELD_FIRST_B: first_b, _FIELD_LAST_B: last_b,
        _BUTTON: "Continue",
    })
    async for attempt in AsyncRetrying(
        stop=stop_after_attempt(3),
        wait=wait_exponential_jitter(initial=1, max=8),
        retry=retry_if_exception_type((httpx.TransportError, httpx.TimeoutException, TimeoutError)),
        reraise=True,
    ):
        with attempt:
            r = await client.post(SEARCH_URL, data=data, headers={"Referer": SEARCH_URL})
    r.raise_for_status()
    msg = _result_message(r.text)
    if msg is None:
        return "error", 0
    cm = _COUNT_RX.match(msg)
    if not cm:
        # e.g. a validation message ("... is required.") -- our own request was malformed
        # (should not happen given _two_owners' gate), never a real zero -- never stamp it.
        return "error", 0
    return "ok", int(cm.group(1))


def match_block(owner_a: OwnerName, owner_b: OwnerName, count: int, now_iso: str) -> dict:
    """The raw['marriage_license'] match block for a confirmed (count >= 1) Richland pair -- see
    module docstring's final paragraph for why every field not given to us as input stays None,
    and why match_confidence is always 'high'."""
    return {
        "spouse_name": owner_b.label.title(),
        "license_date": None,          # not exposed by this flow -- module docstring point 5
        "county_issued": "Richland",
        "book": None,
        "page": None,
        "license_no": None,            # not exposed by this flow -- module docstring point 5
        "match_confidence": "high",
        "searched_name": f"{owner_a.label} & {owner_b.label}",
        "source": SOURCE,
        "checked_at": now_iso,
        "licenses_found": count,
    }


def no_match_block(now_iso: str) -> dict:
    return {"status": "no_match", "checked_at": now_iso, "source": SOURCE}


async def marriage_lookup(owner: str, client: httpx.AsyncClient
                           ) -> tuple[str, int, Optional[tuple[OwnerName, OwnerName]]]:
    """(status, count, pair). status: 'notwoowners' (not a two-full-person-name row, skip --
    never touches the network) | 'ok' | 'error'."""
    pair = _two_owners(owner)
    if pair is None:
        return "notwoowners", 0, None
    owner_a, owner_b = pair
    status, count = await _search(client, owner_a.first, owner_a.last, owner_b.first, owner_b.last)
    return status, count, pair


def _new_client() -> httpx.AsyncClient:
    cfg = RuntimeConfig.from_env()
    return httpx.AsyncClient(headers={"User-Agent": cfg.user_agent}, follow_redirects=True,
                              timeout=cfg.request_timeout_s + 15.0)


async def enrich_richland_marriage(listings: list[Listing]) -> dict:
    """Stamp raw['marriage_license'] on Richland SC rows whose own owner_name already names two
    full co-owners, confirming (never discovering) a marriage between them. See module docstring
    for the source, shape, and the real narrow yield this implies; see
    greenville_marriage_license.py for the discovery-shaped sibling this is deliberately NOT."""
    stats: dict = {k: 0 for k in (
        "targets", "searched", "match", "no_match",
        "unchecked_error", "skipped_not_two_owners")}
    stats["budget_exhausted"] = False
    if os.environ.get(ENV_FLAG, "1") == "0":
        stats["disabled"] = True
        return stats

    targets: list[Listing] = []
    for li in listings:
        co = (li.county or "").replace(" County", "").strip()
        if (li.state or "").upper() != "SC" or co != "Richland" or not (li.owner_name or "").strip():
            continue
        if isinstance(li.raw, dict) and li.raw.get("marriage_license"):
            continue                                  # a match or a dated no-match already
        targets.append(li)
    if not targets:
        return stats

    targets = targets[:MAX_PER_RUN]
    stats["targets"] = len(targets)
    now_iso = datetime.now(timezone.utc).isoformat()
    t0 = asyncio.get_event_loop().time()

    async with _new_client() as client:
        for li in targets:
            if asyncio.get_event_loop().time() - t0 > BUDGET_S:
                stats["budget_exhausted"] = True
                break
            try:
                status, count, pair = await marriage_lookup(li.owner_name or "", client)
            except Exception as exc:  # noqa: BLE001 - one lookup never kills the pass
                log.debug("richland_marriage.lookup_failed", error=str(exc)[:160])
                status, count, pair = "error", 0, None
            if status == "notwoowners":
                stats["skipped_not_two_owners"] += 1
                continue
            stats["searched"] += 1
            if status == "error":
                stats["unchecked_error"] += 1
                await asyncio.sleep(PACING_S)
                continue
            if not isinstance(li.raw, dict):
                li.raw = {}
            owner_a, owner_b = pair
            if count >= 1:
                li.raw["marriage_license"] = match_block(owner_a, owner_b, count, now_iso)
                stats["match"] += 1
            else:
                li.raw["marriage_license"] = no_match_block(now_iso)
                stats["no_match"] += 1
            await asyncio.sleep(PACING_S)

    log.info("richland_marriage.done", **{k: v for k, v in stats.items() if k != "budget_exhausted"})
    return stats
