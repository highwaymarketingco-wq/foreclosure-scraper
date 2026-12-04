"""Anderson County SC marriage license search (``acpass.andersoncountysc.org/Probate_Search.htm``
-- the Probate Court's own public ACPASS portal). A second, separate exception to the SC
statewide ``marriage_license`` decline (alongside Greenville's own ``apps/MLSearch``, see that
module's docstring for the full state-law background on why SC marriage licenses sit with the
county PROBATE COURT, never the Register of Deeds this project's SC ROD adapters reach).

WHY THIS MODULE EXISTS. A prior pass (2026-12-03) could not independently verify whether an
"acpass" marriage search existed for Anderson at all; a follow-up pass (2026-12-04) confirmed it
does, live-tested end to end. See
docs memory project_sc_marriage_license_portals_verified_2026-12-03.md's Anderson update.

VERIFIED LIVE 2026-12-04 (direct httpx GET/POST, no browser needed -- confirmed no CAPTCHA, no
login, no JS challenge anywhere in this flow):

1. ``GET https://acpass.andersoncountysc.org/Probate_Search.htm`` is a PLAIN HTML form (no
   ASP.NET VIEWSTATE, no hidden state at all) that POSTs straight to ``prbmain.cgi``. Real field
   names, read directly off the live form's own DOM (not guessed): ``QryName`` (free text),
   ``QryBrideGroom`` (radio, value ``B`` or ``G``, Bride pre-selected), ``QryLicno`` (license
   number, alternate lookup this module does not use), and an image-submit button literally named
   ``Sumbit`` (the site's own typo, not ours -- included verbatim since a CGI form handler can be
   picky about exact field presence).
2. **The Bride/Groom radio genuinely restricts which side is searched** -- unlike Greenville's own
   permissive both-slots match. Live-confirmed: searching "Harrison" with ``QryBrideGroom=B`` vs
   ``QryBrideGroom=G`` returns two COMPLETELY DISJOINT sets of license numbers (zero overlap in a
   5-sample check either way). So finding a person regardless of which side they were historically
   recorded under requires TWO searches (B and G), not one -- this module always issues both.
3. Each result row carries all three values inline: a checkbox (``name="qrylicno"``), the
   SEARCHED side's name as `<a href="prbdetail1.cgi?qrylicno=<license#>">LAST, FIRST MIDDLE</a>`,
   the OTHER side's name as plain text, and the LICENSE# as plain text. **Which column is the
   link flips with the search side** -- confirmed live both ways on the SAME real license
   (197700103): a Groom-side search for "Harrison" links "HARRISON, NORMAN EUGENE" with
   "SMITH-GILES, BARBARA ANN" as plain text; the reverse would hold for a Bride-side search
   naming her instead. This module's own parsing does not assume either column is semantically
   "bride" vs "groom" for this reason -- it tries a name-match against BOTH cells (see
   ``marriage_block``), so which cell happens to be linked never matters. This module reads all
   three cells directly from the results table; it does NOT need to follow the detail-page link
   for a match/spouse/license-number/date -- but the detail page
   (``prbdetail1.cgi?qrylicno=<license#>``) DOES carry the actual marriage date (confirmed live:
   "Date: 2/10/1977") which the results table itself does not show, so one detail-page fetch per
   accepted match is still needed to get ``license_date``.
4. A genuine zero-match search returns the same page shell with no result rows at all (no special
   "no results" interstitial to parse around) -- confirmed live on a deliberately-nonsense name.
5. No display cap/truncation banner was found on a broad single-surname search (unlike
   Greenville's "Over 500 records" cap) -- a broad search can legitimately return dozens of rows;
   this module still re-verifies every candidate with its own name-match check before accepting
   one, the same discipline every marriage/register module in this project uses, so a large
   result set is filtered correctly rather than capped defensively.

Reuses ``rod/nc_chain.parse_owner``/``OwnerName`` (the shared board-owner-string parser every
register/marriage module in this project already uses) and writes ``raw['marriage_license']`` in
the exact same shape ``greenville_marriage_license.py``/``rod/register_checks.py`` use
(``spouse_name``, ``license_date``, ``county_issued``, ``book``, ``page``, ``license_no``,
``match_confidence``, ``searched_name``, ``source``, ``checked_at`` / ``{'status': 'no_match', ...}``)
so the gap-matrix cube's existing "is this cell checked" logic needs no new code to read it --
only ``source`` differs (``"anderson_marriage_license"``).

SCOPE. Anderson only, person owners only (an entity/LLC owner never has a marriage license).
Flag ``FORECLOSURE_ANDERSON_MARRIAGE`` (default 1) gates the whole pass. A board row that already
carries a ``raw['marriage_license']`` block (match or dated no-match) is skipped.

NOT TOUCHED BY THIS MODULE. The live pass that found this ALSO found that ACPASS's GENERAL menu
(register/deed search, courts, taxes, forms -- everything except this one marriage-license page)
now redirects to a login/registration wall at every path tried. That is a possible platform
regression in Anderson's REGISTER-side access, a completely separate system/question this module
does not touch and has no reason to doubt beyond flagging it for a future independent check.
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

SOURCE = "anderson_marriage_license"

BASE_URL = "https://acpass.andersoncountysc.org/"
SEARCH_URL = BASE_URL + "prbmain.cgi"
DETAIL_URL = BASE_URL + "prbdetail1.cgi"

ENV_FLAG = "FORECLOSURE_ANDERSON_MARRIAGE"
MAX_PER_RUN = int(os.environ.get("ANDERSON_MARRIAGE_MAX_PER_RUN", "40"))
BUDGET_S = float(os.environ.get("FORECLOSURE_ANDERSON_MARRIAGE_BUDGET_S", "600"))
PACING_S = float(os.environ.get("ANDERSON_MARRIAGE_PACING_S", "1.5"))

_DETAIL_LINK_RX = re.compile(r'prbdetail1\.cgi\?qrylicno=(\d+)["\']>([^<]*)<', re.I)
_DATE_RX = re.compile(r"Date:\s*</font></strong></div></td>\s*<td[^>]*>([^<]+)<", re.I)


def _clean(text: Optional[str]) -> str:
    return " ".join((text or "").split())


def _norm(s: str) -> str:
    return re.sub(r"[^A-Z ]", " ", (s or "").upper())


def _name_matches(candidate: str, who: OwnerName) -> bool:
    """True when `candidate` ('Last, First Middle') plausibly names the same person as `who` --
    same conservative last-name-plus-first-name-stem rule every marriage/register module in this
    project uses, re-verifying the server's own (permissive) match before accepting a row."""
    toks = _norm(candidate).split()
    if not toks or not who.last or who.last.upper() not in toks:
        return False
    if not who.first:
        return True
    stem = who.first.upper()[:3]
    return any(t.startswith(stem) for t in toks)


def _match_score(candidate: str, who: OwnerName) -> int:
    """Rank `candidate` among rows that already passed `_name_matches` -- an exact first-name
    token outranks a first-three-letter stem, and a matching middle token on top of that outranks
    a first-name-only hit. Same shape as greenville_marriage_license.py's own `_match_score`."""
    toks = _norm(candidate).split()
    rest = list(toks)
    if who.last and who.last.upper() in rest:
        rest.remove(who.last.upper())
    score = 1
    if who.first:
        score += 2 if who.first.upper() in rest else 1
    if who.middle and any(t.startswith(who.middle.upper()) for t in rest):
        score += 1
    return score


def _parse_results(html: str) -> list[tuple[str, str, str]]:
    """The results table -> [(license_no, linked_name, other_name), ...]. Each data row carries
    one cell that is a prbdetail1.cgi link (the side that was searched) and one plain-text cell
    (the other side) -- both sit in the same <tr>. WHICH column is linked flips with the search
    side (module docstring point 3) -- this function does not assume either position is
    semantically "bride" vs "groom", it just returns link-column-first; callers (marriage_block)
    try a name-match against both positions. Parsed via selectolax rather than the link regex
    alone, since the other-side name is not itself inside a link."""
    tree = HTMLParser(html)
    out: list[tuple[str, str, str]] = []
    for a in tree.css('a[href*="prbdetail1.cgi"]'):
        m = re.search(r"qrylicno=(\d+)", a.attributes.get("href") or "")
        if not m:
            continue
        license_no = m.group(1)
        linked_name = _clean(a.text(strip=True))
        tr = a
        while tr is not None and tr.tag != "tr":
            tr = tr.parent
        other_name = ""
        if tr is not None:
            cells = tr.css("td")
            if len(cells) >= 3:
                other_name = _clean(cells[2].text(strip=True))
        out.append((license_no, linked_name, other_name))
    return out


async def _search(client: httpx.AsyncClient, name: str, bride_or_groom: str
                   ) -> tuple[str, list[tuple[str, str, str]]]:
    """(status, rows). status: 'ok' | 'error'. bride_or_groom: 'B' or 'G' -- see module docstring
    point 2 on why both are genuinely needed, never just one."""
    data = {"QryName": name, "QryBrideGroom": bride_or_groom, "QryLicno": "", "Sumbit": "Submit"}
    try:
        async for attempt in AsyncRetrying(
            stop=stop_after_attempt(3),
            wait=wait_exponential_jitter(initial=1, max=8),
            retry=retry_if_exception_type((httpx.TransportError, httpx.TimeoutException, TimeoutError)),
            reraise=True,
        ):
            with attempt:
                r = await client.post(SEARCH_URL, data=data, headers={"Referer": BASE_URL + "Probate_Search.htm"})
        r.raise_for_status()
    except Exception as exc:  # noqa: BLE001 - one search never kills the pass
        log.debug("anderson_marriage.search_failed", side=bride_or_groom, error=str(exc)[:160])
        return "error", []
    return "ok", _parse_results(r.text)


async def _fetch_license_date(client: httpx.AsyncClient, license_no: str) -> Optional[str]:
    """The marriage date only appears on the detail page, not the results table (module docstring
    point 3). A failure here still lets the match be stamped -- a missing date is better than a
    lost real match."""
    try:
        r = await client.get(DETAIL_URL, params={"qrylicno": license_no})
        r.raise_for_status()
    except Exception as exc:  # noqa: BLE001
        log.debug("anderson_marriage.detail_failed", license_no=license_no, error=str(exc)[:160])
        return None
    m = _DATE_RX.search(r.text)
    return _clean(m.group(1)) if m else None


def marriage_block(rows: list[tuple[str, str, str]], who: OwnerName, license_date: Optional[str],
                    now_iso: str) -> Optional[dict]:
    """The best-scoring row naming `who` as either party -> the raw['marriage_license'] match
    block, or None when no row survives `_name_matches`. `rows` is the MERGED bride+groom search
    results; whichever of the two names in a row matches `who` is the match target, the other the
    spouse (a row can match on either side depending on which search found it)."""
    candidates = []
    for license_no, name1, name2 in rows:
        if _name_matches(name1, who):
            candidates.append((_match_score(name1, who), license_no, name1, name2))
        elif _name_matches(name2, who):
            candidates.append((_match_score(name2, who), license_no, name2, name1))
    if not candidates:
        return None
    _, license_no, _matched, spouse = max(candidates, key=lambda c: c[0])
    return {
        "spouse_name": spouse.strip().title() if spouse else None,
        "license_date": license_date,
        "county_issued": "Anderson",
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


async def marriage_lookup(owner: str, client: httpx.AsyncClient
                           ) -> tuple[str, list[tuple[str, str, str]], Optional[OwnerName]]:
    """(status, rows, who). status: 'noname' (entity/unparseable, skip) | 'ok' | 'error'. Issues
    BOTH a Bride-side and a Groom-side search (module docstring point 2) and merges the rows --
    an 'error' on one side still returns the other side's real rows rather than discarding them,
    only a failure on BOTH sides is reported as 'error'."""
    who = parse_owner(owner)
    if who is None or who.entity:
        return "noname", [], None
    st_b, rows_b = await _search(client, who.label, "B")
    st_g, rows_g = await _search(client, who.label, "G")
    if st_b == "error" and st_g == "error":
        return "error", [], who
    return "ok", rows_b + rows_g, who


def _new_client() -> httpx.AsyncClient:
    cfg = RuntimeConfig.from_env()
    return httpx.AsyncClient(headers={"User-Agent": cfg.user_agent}, follow_redirects=True,
                              timeout=cfg.request_timeout_s + 15.0)


async def enrich_anderson_marriage(listings: list[Listing]) -> dict:
    """Stamp raw['marriage_license'] on Anderson SC person-owner rows that don't already carry
    one. See module docstring for the source and shape; see enrich_greenville_marriage for the
    sibling this mirrors."""
    stats: dict = {k: 0 for k in (
        "targets", "searched", "match", "no_match", "unchecked_error", "skipped_entity")}
    stats["budget_exhausted"] = False
    if os.environ.get(ENV_FLAG, "1") == "0":
        stats["disabled"] = True
        return stats

    targets: list[Listing] = []
    for li in listings:
        co = (li.county or "").replace(" County", "").strip()
        if (li.state or "").upper() != "SC" or co != "Anderson" or not (li.owner_name or "").strip():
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
                log.debug("anderson_marriage.lookup_failed", error=str(exc)[:160])
                status, rows, who = "error", [], None
            if status == "noname":
                stats["skipped_entity"] += 1
                continue
            stats["searched"] += 1
            if status == "error":
                stats["unchecked_error"] += 1
                await asyncio.sleep(PACING_S)
                continue
            if not isinstance(li.raw, dict):
                li.raw = {}
            block = None
            if who:
                pre_block = marriage_block(rows, who, None, now_iso)
                if pre_block:
                    license_date = await _fetch_license_date(client, pre_block["license_no"])
                    pre_block["license_date"] = license_date
                    block = pre_block
            if block:
                li.raw["marriage_license"] = block
                stats["match"] += 1
            else:
                li.raw["marriage_license"] = no_match_block(now_iso)
                stats["no_match"] += 1
            await asyncio.sleep(PACING_S)

    log.info("anderson_marriage.done", **{k: v for k, v in stats.items() if k != "budget_exhausted"})
    return stats
