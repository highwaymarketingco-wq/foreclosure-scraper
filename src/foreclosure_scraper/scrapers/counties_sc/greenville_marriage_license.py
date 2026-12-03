"""Greenville County SC marriage license search (``apps/MLSearch`` — the Clerk/Probate Court's
own public portal). This is a DIFFERENT app from ``greenville_probate.py``'s ``appsAS400/Probate/``
site: same county, two separate ASP.NET WebForms applications, nothing shared between them.

WHY THIS MODULE EXISTS. ``marriage_license`` is blanket-declined for all of SC in
``docs/gap_matrix/declined_registry.json`` on the (correct, state-law) premise that SC marriage
licenses are issued by the county PROBATE COURT, never the Register of Deeds this project's SC
ROD platform adapters (sc_countyfusion.py, kofile.py, publicsearch.py, ...) reach — that premise
still holds for the OTHER 45 SC counties (Horry/Berkeley/Anderson/etc. have no equivalent public
search; not independently re-checked, but no sibling module or gap-sweep note claims one).
Greenville is the one confirmed exception: its own site runs a free, public, un-walled marriage-
license name search, so this module gives that ONE county a real producer instead of leaving it
under the statewide decline.

VERIFIED LIVE 2026-12-03 (direct httpx GET/POST, no browser needed -- no CAPTCHA, no login, no
JS challenge anywhere in this flow, unlike sc_public_index.py's F5/Shape-walled counties):

1. ``GET https://www.greenvillecounty.org/apps/MLSearch/default.aspx`` returns a plain ASP.NET
   WebForms page (standard ``__VIEWSTATE``/``__VIEWSTATEGENERATOR``/``__EVENTVALIDATION`` hidden
   trio, no encryption flag) with a form (``id="form1"``, posts to itself) carrying three real
   search fields: ``ctl00$PageContent$txt_BrideName`` (labeled "Applicant Name" in the UI; format
   hint "Last, First Middle"), ``ctl00$PageContent$txt_GroomName`` (labeled "Applicant 2 Name",
   row hidden by default but still a submittable field), and ``ctl00$PageContent$txt_LicenseYear``
   (4-digit year). The visible "AND / OR" caption between the name rows and the year row is the
   whole form's combining rule, not a widget: fields you fill narrow the search, fields you leave
   blank are ignored.
2. The Search control is an ``<a onclick="DoSearch();" href="javascript:__doPostBack('ctl00$Page
   Content$lnk_Search','')">`` — ``DoSearch()`` itself only toggles a "Searching..." spinner, it
   does not touch field values — so the real submission is a plain POST to the same
   ``default.aspx`` URL with ``__EVENTTARGET=ctl00$PageContent$lnk_Search``, ``__EVENTARGUMENT=''``,
   the three hidden state fields echoed back unchanged, and whichever search fields are filled.
3. Despite the historical Bride/Groom field names, the site no longer treats them as sex-specific:
   searching the SAME name in ``txt_BrideName`` alone vs. ``txt_GroomName`` alone returns the
   IDENTICAL row, with the matched applicant always normalized into the "Applicant 1" column of
   the result and the other party into "Applicant 2" (confirmed live both directions, a real
   license, 1971-2413). So a single-party lookup only needs ONE field filled (this module always
   uses ``txt_BrideName``) to catch a match regardless of which original slot the person's name
   was recorded under. Filling BOTH fields together is a genuine two-sided AND (confirmed live:
   ``BrideName=Smith`` + ``GroomName=Reese`` returned only the 8 real Smith-x-Reese pairs, not the
   union of every Smith and every Reese) — not used here since a board row names one owner, not a
   couple, but available if a future caller has both spouses' names.
4. Results are a plain table, ``class="SearchResults"``, no element id, ALWAYS present (even on a
   genuine zero-match search it renders with just its header row — there is no separate "no
   results" interstitial to special-case). Columns, confirmed live: License # (``YYYY-NNNN``),
   Applicant 1 Name, Applicant 2 Name, Date Married (``MM/DD/YYYY``), then two action links
   ("Opt-Out", "Request Copy") this module ignores. Every record carries BOTH full applicant names
   and a license number inline — unlike ``greenville_probate.py``'s two-step summary+detail
   pattern, there is no second page to fetch.
5. The server caps display at 500 rows and shows "Over 500 records found, please refine search for
   better results" instead of a real count when a search (almost always a bare surname with no
   first name) is too broad (confirmed live on an unqualified "Smith" search, 500 rows returned).
   A capped list proves nothing either way, so it is never stamped as a match OR a no-match.
6. Name matching on the server side is permissive (confirmed live: "Smith, Henry Silas" returned
   the exact Henry Silas Smith record plus two unrelated "Smith, Henry" records) — this module
   re-verifies every candidate row itself (``_name_matches``) before accepting it, the same
   conservative last-name-plus-first-name-stem rule ``rod/register_checks.py``'s own
   ``_side_has()`` uses for the NC Cott marriage-index search, so a loose server-side match can't
   silently mis-stamp an unrelated same-surname person as this owner's marriage record.

This module follows the same GET-page -> lift the hidden VIEWSTATE trio -> POST-with-state
postback mechanics every other ASP.NET WebForms source in this codebase uses (see
``greenville_hard_distress.py``'s own ``probate_search``/``collect_probate`` against a THIRD
Greenville WebForms app, or ``sc_public_index.py``'s disclaimer-accept step) — nothing here is a
new/guessed mechanism. It reuses ``rod/nc_chain.parse_owner``/``OwnerName`` (the shared board-
owner-string parser every register/marriage module in this project already uses) rather than
re-parsing names locally, and writes ``raw['marriage_license']`` in the exact same shape
``rod/register_checks.py``'s ``marriage_block``/``no_match_block`` use for the NC Cott marriage
search (``spouse_name``, ``license_date``, ``county_issued``, ``book``, ``page``, ``license_no``,
``match_confidence``, ``searched_name``, ``source``, ``checked_at`` / ``{'status': 'no_match', ...}``)
so the gap-matrix cube's existing "is this cell checked" logic (``scripts/gap_matrix.py``) needs no
new code to read it — only its own ``source`` differs (``"greenville_marriage_license"``, not
``"register_checks"``), since this is a genuinely different office/platform, not the Cott v4
guest search.

SCOPE. Greenville only, person owners only (an entity/LLC owner never has a marriage license).
Flag ``FORECLOSURE_GREENVILLE_MARRIAGE`` (default 1) gates the whole pass. A board row that
already carries a ``raw['marriage_license']`` block (match or dated no-match) is skipped.
"""
from __future__ import annotations

import asyncio
import os
import re
from datetime import datetime, timezone
from typing import Optional

import httpx
import structlog
from selectolax.parser import HTMLParser
from tenacity import AsyncRetrying, retry_if_exception_type, stop_after_attempt, wait_exponential_jitter

from ...config import RuntimeConfig
from ...models import Listing
from ...rod.nc_chain import OwnerName, parse_owner

log = structlog.get_logger()

SOURCE = "greenville_marriage_license"

BASE_URL = "https://www.greenvillecounty.org/apps/MLSearch/"
SEARCH_URL = BASE_URL + "default.aspx"

# Form field names, confirmed live 2026-12-03 off the real page (see module docstring point 1).
_FIELD_APPLICANT1 = "ctl00$PageContent$txt_BrideName"
_FIELD_APPLICANT2 = "ctl00$PageContent$txt_GroomName"
_FIELD_YEAR = "ctl00$PageContent$txt_LicenseYear"
_EVENT_TARGET = "ctl00$PageContent$lnk_Search"
_STATE_KEYS = ("__VIEWSTATE", "__VIEWSTATEGENERATOR", "__EVENTVALIDATION")

_HIDDEN_RX = re.compile(r'<input type="hidden" name="([^"]+)"[^>]*value="([^"]*)"')
_TOO_MANY_RX = re.compile(r"over\s*500\s*records?\s*found", re.I)

#: The site's own display cap (module docstring point 5) -- a result page at or over this many
#: rows is a "refine your search" truncation, not an exhaustive answer, whether or not the banner
#: text is present (belt-and-suspenders: match on count OR text).
MAX_ROWS = 500

ENV_FLAG = "FORECLOSURE_GREENVILLE_MARRIAGE"
MAX_PER_RUN = int(os.environ.get("GREENVILLE_MARRIAGE_MAX_PER_RUN", "40"))
BUDGET_S = float(os.environ.get("FORECLOSURE_GREENVILLE_MARRIAGE_BUDGET_S", "600"))
PACING_S = float(os.environ.get("GREENVILLE_MARRIAGE_PACING_S", "1.5"))


def _clean(text: Optional[str]) -> str:
    return " ".join((text or "").split())


def _hidden_fields(html: str) -> dict[str, str]:
    return {m.group(1): m.group(2) for m in _HIDDEN_RX.finditer(html or "")}


def _norm(s: str) -> str:
    return re.sub(r"[^A-Z ]", " ", (s or "").upper())


def _name_matches(candidate: str, who: OwnerName) -> bool:
    """True when `candidate` (an 'Applicant 1 Name' cell, 'Last, First Middle') plausibly names
    the same person as `who` -- see module docstring point 6 on why this re-check exists."""
    toks = _norm(candidate).split()
    if not toks or not who.last or who.last.upper() not in toks:
        return False
    if not who.first:
        return True
    stem = who.first.upper()[:3]
    return any(t.startswith(stem) for t in toks)


def _parse_results(html: str) -> list[list[str]]:
    """table.SearchResults -> rows of [license_no, name1, name2, date_married], header dropped.
    The table is always present, even on a genuine zero-match search (module docstring point 4)."""
    tree = HTMLParser(html)
    tabs = tree.css("table.SearchResults")
    if not tabs:
        return []
    out: list[list[str]] = []
    for tr in tabs[0].css("tr")[1:]:
        cells = tr.css("td")
        if len(cells) < 4:
            continue
        out.append([_clean(c.text(strip=True)) for c in cells[:4]])
    return out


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


async def _search(client: httpx.AsyncClient, applicant1: str = "", applicant2: str = "",
                   license_year: str = "") -> tuple[str, list[list[str]]]:
    """(status, rows). status: 'ok' | 'too_many' | 'error'."""
    state = await _fetch_state(client)
    if not state.get("__VIEWSTATE"):
        return "error", []
    data = dict(state)
    data.update({
        "__EVENTTARGET": _EVENT_TARGET, "__EVENTARGUMENT": "",
        _FIELD_APPLICANT1: applicant1, _FIELD_APPLICANT2: applicant2, _FIELD_YEAR: license_year,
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
    rows = _parse_results(r.text)
    if len(rows) >= MAX_ROWS or _TOO_MANY_RX.search(r.text):
        return "too_many", rows
    return "ok", rows


def _match_score(candidate: str, who: OwnerName) -> int:
    """Rank `candidate` against `who` among rows that already passed `_name_matches` (last name
    confirmed) -- an exact first-name token outranks a first-three-letter stem, and a matching
    middle-initial/name token on top of that outranks a first-name-only hit. Live-verified
    2026-12-03 point: the server's own match is permissive enough that a search for a full name
    can return a WEAKER same-surname row (e.g. a bare 'Smith, Henry') ahead of the exact one
    ('Smith, Henry Silas') in the result order -- picking the first survivor rather than the
    best-scoring one would risk pairing the wrong spouse/date with a 'high' confidence label.
    The last-name token is dropped from the middle-initial check (`rest`) so a one-letter middle
    initial (this project's parse_owner often reduces a middle name to its initial) can't
    spuriously 'match' as a prefix of the last name itself (e.g. 'S' is a prefix of 'SMITH')."""
    toks = _norm(candidate).split()
    rest = list(toks)
    if who.last and who.last.upper() in rest:
        rest.remove(who.last.upper())
    score = 1                                             # last name already confirmed
    if who.first:
        score += 2 if who.first.upper() in rest else 1
    if who.middle and any(t.startswith(who.middle.upper()) for t in rest):
        score += 1
    return score


def marriage_block(rows: list[list[str]], who: OwnerName, now_iso: str) -> Optional[dict]:
    """The best-scoring row naming `who` as one applicant -> the raw['marriage_license'] match
    block, in the exact shape rod/register_checks.marriage_block uses for the NC Cott search, or
    None when no row survives `_name_matches`. A single-field search always returns the searched
    person as name1/Applicant-1 regardless of which original party they were (module docstring
    point 3), so name1 is the match target and name2 the spouse. match_confidence follows
    rod/register_checks.py's own convention: 'high' only when a first name was given at all (a
    last-name-only search is 'medium' no matter how it scored, since many unrelated people can
    share a surname)."""
    candidates = [(_match_score(name1, who), license_no, name1, name2, license_date)
                  for license_no, name1, name2, license_date in rows if _name_matches(name1, who)]
    if not candidates:
        return None
    _, license_no, name1, name2, license_date = max(candidates, key=lambda c: c[0])
    return {
        "spouse_name": name2.strip().title() if name2 else None,
        "license_date": license_date or None,
        "county_issued": "Greenville",
        "book": None,
        "page": None,
        "license_no": license_no or None,
        "match_confidence": "high" if who.first else "medium",
        "searched_name": who.label,
        "source": SOURCE,
        "checked_at": now_iso,
    }


def no_match_block(now_iso: str) -> dict:
    return {"status": "no_match", "checked_at": now_iso, "source": SOURCE}


async def marriage_lookup(owner: str, client: httpx.AsyncClient) -> tuple[str, list[list[str]], Optional[OwnerName]]:
    """(status, rows, who). status: 'noname' (entity/unparseable, skip) | 'ok' | 'too_many' | 'error'."""
    who = parse_owner(owner)
    if who is None or who.entity:
        return "noname", [], None
    status, rows = await _search(client, applicant1=who.label)
    return status, rows, who


def _new_client() -> httpx.AsyncClient:
    cfg = RuntimeConfig.from_env()
    return httpx.AsyncClient(headers={"User-Agent": cfg.user_agent}, follow_redirects=True,
                              timeout=cfg.request_timeout_s + 15.0)


async def enrich_greenville_marriage(listings: list[Listing]) -> dict:
    """Stamp raw['marriage_license'] on Greenville SC person-owner rows that don't already carry
    one. See module docstring for the source and shape; see enrichment_register_checks.py for the
    equivalent NC Cott-register pass this mirrors."""
    stats: dict = {k: 0 for k in (
        "targets", "searched", "match", "no_match", "truncated_not_stamped",
        "unchecked_error", "skipped_entity")}
    stats["budget_exhausted"] = False
    if os.environ.get(ENV_FLAG, "1") == "0":
        stats["disabled"] = True
        return stats

    targets: list[Listing] = []
    for li in listings:
        co = (li.county or "").replace(" County", "").strip()
        if (li.state or "").upper() != "SC" or co != "Greenville" or not (li.owner_name or "").strip():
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
                status, rows, who = await marriage_lookup(li.owner_name or "", client)
            except Exception as exc:  # noqa: BLE001 - one lookup never kills the pass
                log.debug("greenville_marriage.lookup_failed", error=str(exc)[:160])
                status, rows, who = "error", [], None
            if status == "noname":
                stats["skipped_entity"] += 1
                continue
            stats["searched"] += 1
            if status == "error":
                stats["unchecked_error"] += 1
                await asyncio.sleep(PACING_S)
                continue
            if status == "too_many":
                stats["truncated_not_stamped"] += 1
                await asyncio.sleep(PACING_S)
                continue
            if not isinstance(li.raw, dict):
                li.raw = {}
            block = marriage_block(rows, who, now_iso) if who else None
            if block:
                li.raw["marriage_license"] = block
                stats["match"] += 1
            else:
                li.raw["marriage_license"] = no_match_block(now_iso)
                stats["no_match"] += 1
            await asyncio.sleep(PACING_S)

    log.info("greenville_marriage.done", **{k: v for k, v in stats.items() if k != "budget_exhausted"})
    return stats
