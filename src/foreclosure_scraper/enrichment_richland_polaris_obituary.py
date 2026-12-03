"""Richland County SC obituary CITATIONS from the Richland Library's "Local History and
Obituary Index" (Polaris ILS public catalog, rlcpro2.richlandlibrary.com/polaris).

WHY THIS EXISTS. SC/Richland's atty_obituary_match gap (~3,071 rows) was declined once
(funeral_home_rss.py checked 15 populous counties, zero usable Richland hits). A live
2026-12-03 re-check found Richland Library's own catalog carries a real, current,
keyword-searchable obituary index -- but on a DIFFERENT platform than the CONTENTdm landing
page that names it (see project memory "richland-sc-obituary-index-polaris-needs-poc" for the
discovery trail). This module is the follow-up POC-turned-build.

THE SITE, live-verified 2026-12-03 -- NOT the WebForms-postback dead end it looked like at a
glance. The landing page's own search BOX does carry __VIEWSTATE/__EVENTVALIDATION (classic
ASP.NET WebForms), which is exactly the shape that has been a dead end elsewhere in this
project (Currituck NC tax: a nested GridView-row postback 500s every time via plain HTTP; see
feedback_webforms_postback_dead_end.md). Richland's case is NOT that pattern:
  1. Submitting the search box POSTs to default.aspx, which replies with a 302 redirect to a
     plain, fully GET-addressable, BOOKMARKABLE results URL:
       search/searchresults.aspx?ctx=1.1033.0.0.1&type=Keyword&term=<term>&by=KW&sort=TI
       &limit=OWN=4&query=&page=0&searchid=1
     ("limit=OWN=4" is the "Obituary Index" record-type scope; confirmed from the landing
     page's own <select> options -- OWN=4/5/3/6 are Obituary/Photograph/Newspaper-Index/
     Vertical-Files). Live-confirmed this URL is reachable with a completely FRESH, cookie-less
     GET (no session at all) -- the __VIEWSTATE dance the search BOX uses is cosmetic; it is not
     required to reach a specific search result set, unlike Currituck's nested postback.
  2. The actual result ROWS are not in that page's initial HTML (a loading spinner is); they
     load via one more plain GET the page's own JS fires:
       search/components/ajaxResults.aspx?page=1&hpp=<hits-per-page>
     This second GET reads the active search from the ASP.NET_SessionId cookie the FIRST GET
     set -- so the only "state" involved is an ordinary cookie jar across two GETs, not a
     VIEWSTATE/EVENTVALIDATION round-trip and not a nested control-specific postback. No
     __EVENTTARGET, no JS execution, no browser required.
  3. Each result row (live-confirmed against real Richland board surnames -- Feagins, Haynes,
     Christie) carries: a deceased-person name (incl. maiden/married parentheticals, e.g.
     "Scott, Juanita Feagins"), a "cn" control number, a Full-Display detail_url, and a
     "Publication:" line shaped "<Paper Name> <M>/<D>/<YYYY>" (e.g. "The State 7/9/1973").

CITATION ONLY -- NOT A DEATH DATE. The "Publication:" date is when the PAPER ran the notice,
not a confirmed death date (a paper can run an obituary days after death). This module never
writes a death_date and never claims one. raw['obituary'] here carries 'published' (the paper's
own date) and 'citation_only': True instead, and 'note' says so plainly. Full obituary TEXT is
not available at all through this index -- only the citation (who/what paper/when); getting the
actual text requires manually "ordering a copy" from the library, no automated path exists.

PRECISION. The site's own default search scope ("Any Field") is noisy for a common first name
that also happens to be someone else's surname (searching "Christie" also matches "Adams,
Christie" where Christie is a first name). Reuses enrichment_obituary_match.py's own
owner_readings() / obit_person() / name_level() / death_signal_on_roll() unmodified -- the same
attorney full-name rule and the same conservative given_surname-needs-another-death-signal gate
already applied to every other obituary source in this project -- rather than trusting the raw
keyword hit. Writes raw['obituary'] directly onto the matching Richland row in place (this is a
live per-owner lookup keyed to a known board lead, not an independent feed of rows to dedupe/
merge, so it does not go through enrichment_obituary_match.py's cross-reference store/harvest
path and is not added to that module's OBITUARY_SOURCES tuple).

Free, no login, no CAPTCHA, no WAF, no browser -- plain httpx with an ordinary cookie jar.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Iterable, Optional

import structlog

from .enrichment_obituary_match import (
    death_signal_on_roll, name_level, obit_person, owner_readings,
)
from .models import Listing

log = structlog.get_logger()

BASE = "https://rlcpro2.richlandlibrary.com/polaris"
SEARCH_URL = (
    BASE + "/search/searchresults.aspx?ctx=1.1033.0.0.1&type=Keyword"
    "&term={term}&by=KW&sort=TI&limit=OWN=4&query=&page=0&searchid=1"
)
AJAX_URL = BASE + "/search/components/ajaxResults.aspx?page=1&hpp={hpp}"
SRC_KEY = "richland_polaris_obituary_search"
RAW_KEY = "obituary"
SOURCE_SLUG = "richland_polaris_obituary_index"
COUNTY = "Richland"

_COUNT_RE = re.compile(r'c-results-utility-result-count">\s*(\d+)\s*-\s*(\d+)\s*of\s*(\d+)')
_NAME_RE = re.compile(
    r'nsm-brief-primary-title-group">\s*<a[^>]*href="([^"]+)"[^>]*>\s*<span[^>]*>(.*?)</span>', re.S)
_PUB_RE = re.compile(r'nsm-brief-label nsm-e102">Publication:\s*</span><span[^>]*>([^<]*)</span>')
_CN_RE = re.compile(r"cn=(\d+)")
_TAG_RE = re.compile(r"<[^>]+>")
_PUBDATE_RE = re.compile(r"(\d{1,2})/(\d{1,2})/(\d{4})")


def _already_done(raw) -> bool:
    return isinstance(raw, dict) and isinstance(raw.get(SRC_KEY), dict)


def _eligible(li: Listing) -> bool:
    raw = li.raw if isinstance(li.raw, dict) else None
    return bool(
        (li.state or "").strip().upper() == "SC"
        and (li.county or "").replace(" County", "").strip().lower() == COUNTY.lower()
        and (li.owner_name or "").strip()
        and not _already_done(raw)
    )


def _parse_results(html: str) -> tuple[Optional[int], list[dict]]:
    """Pure: (total_count, rows). Each row: name, publication (paper name), published (ISO date
    or None), cn, detail_url."""
    m = _COUNT_RE.search(html)
    total = int(m.group(3)) if m else None
    rows: list[dict] = []
    # zero hits renders no result-count div at all (live-confirmed) -- an absent div with no
    # row markers either is a genuine zero, not an unknown count
    if total is None and 'id="searchResultsDIV"' in html and 'search__position' not in html:
        total = 0
    for block in html.split('class="search__position"')[1:]:
        name_m = _NAME_RE.search(block)
        if not name_m:
            continue
        pub_m = _PUB_RE.search(block)
        cn_m = _CN_RE.search(name_m.group(1))
        name = _TAG_RE.sub("", name_m.group(2)).strip()
        pub_text = pub_m.group(1).strip() if pub_m else ""
        pub_date = None
        paper = pub_text
        dm = _PUBDATE_RE.search(pub_text)
        if dm:
            mo, da, yr = int(dm.group(1)), int(dm.group(2)), int(dm.group(3))
            try:
                pub_date = datetime(yr, mo, da).date().isoformat()
            except ValueError:
                pub_date = None
            paper = pub_text[:dm.start()].strip()
        rows.append({
            "name": name,
            "publication": paper or None,
            "published": pub_date,
            "cn": cn_m.group(1) if cn_m else None,
            "detail_url": name_m.group(1).replace("&amp;", "&"),
        })
    return total, rows


def search_obituary_index(session, term: str, hpp: int = 50) -> tuple[Optional[int], list[dict]]:
    """One live search: GET sets the session's active search (query string carries the term and
    the Obituary Index record-type scope OWN=4), then GET the AJAX results fragment the page's
    own JS would load -- same ASP.NET_SessionId cookie, no VIEWSTATE round-trip needed for
    either step. Raises on a network/HTTP failure; the caller decides how to treat that."""
    r1 = session.get(SEARCH_URL.format(term=term))
    r1.raise_for_status()
    r2 = session.get(AJAX_URL.format(hpp=hpp))
    r2.raise_for_status()
    return _parse_results(r2.text)


def _best_fit(li: Listing, rows: list[dict]) -> Optional[dict]:
    """The single best-fitting citation for this row's owner, under the same full-name rule and
    the same conservative given_surname gate enrichment_obituary_match.py already applies to
    every other obituary source -- or None if nothing fits confidently enough."""
    readings = owner_readings(li.owner_name)
    if not readings:
        return None
    best = None
    best_rank = {"given_surname": 1, "middle_initial": 2, "full": 3}
    for row in rows:
        dp = obit_person(row["name"])
        if not dp:
            continue
        for reading, how in readings:
            if reading.last != dp.last:
                continue
            level, reasons = name_level(reading, dp)
            if not level:
                continue
            if level == "given_surname" and not death_signal_on_roll(li):
                continue  # a common first+last with no middle name and no other death signal
            if best is None or best_rank[level] > best_rank[best["level"]]:
                best = {"row": row, "level": level, "reasons": reasons,
                        "owner_reading": f"{reading.last} {' '.join(reading.given)} (read as {how})",
                        "decedent_reading": f"{dp.last} {' '.join(dp.given)}"}
    return best


NOTE = ("Richland Library's Local History & Obituary Index lists a citation (who, what "
        "newspaper, when it ran) that fits this owner's name. This is NOT the full obituary "
        "text, and 'published' is the newspaper's own publication date, not a confirmed death "
        "date -- a notice can run days after death. Full text requires ordering a copy from the "
        "library; no automated delivery exists. A name fit is not a finding of identity.")


def enrich_richland_polaris_obituary(listings: Iterable[Listing], *, session=None,
                                     max_rows: Optional[int] = None) -> dict[str, int]:
    """Walk SC Richland rows with a person-shaped owner, search the Obituary Index LIVE by
    surname (one search per row), and write raw['obituary'] when a confident name fit is found.
    Always records the search attempt in raw[SRC_KEY] so a re-run skips rows already checked."""
    import httpx

    stats = {"eligible": 0, "searched": 0, "matched": 0, "search_errors": 0}
    sess = session or httpx.Client(timeout=25, follow_redirects=True)
    for li in listings:
        if not _eligible(li):
            continue
        stats["eligible"] += 1
        if max_rows is not None and stats["searched"] >= max_rows:
            break
        readings = owner_readings(li.owner_name)
        if not readings:
            continue
        surname = readings[0][0].last
        try:
            total, rows = search_obituary_index(sess, surname)
        except Exception:  # noqa: BLE001 -- one bad search must not kill the run
            stats["search_errors"] += 1
            log.error("richland_polaris_obituary.search_failed", owner=li.owner_name)
            continue
        stats["searched"] += 1
        if not isinstance(li.raw, dict):
            li.raw = {}
        li.raw[SRC_KEY] = {"surname": surname, "total_hits": total,
                           "checked_at": datetime.now(timezone.utc).isoformat()}
        fit = _best_fit(li, rows)
        if fit:
            row = fit["row"]
            li.raw[RAW_KEY] = {
                "decedent": row["name"],
                "source": SOURCE_SLUG,
                "url": row["detail_url"],
                "citation_only": True,
                "publication": row["publication"],
                "published": row["published"],
                "county": COUNTY,
                "state": "SC",
                "name_fit": {"level": fit["level"], "reasons": fit["reasons"],
                             "owner_reading": fit["owner_reading"],
                             "decedent_reading": fit["decedent_reading"]},
                "note": NOTE,
            }
            stats["matched"] += 1
    log.info("richland_polaris_obituary.done", **stats)
    return stats
