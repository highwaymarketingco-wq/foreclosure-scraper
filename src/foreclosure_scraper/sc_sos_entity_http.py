"""Portable SC Secretary of State entity-status lookup: plain HTTP + 2Captcha.

Same data as scrapers/national/sc_sos_entity.py (businessfilings.sc.gov entity
search), without a browser, a display, Groq Whisper, or a residential IP.

How it works (live-proven 2026-12-19, tasks t_b3984ce5 / t_6a322204):
  * GET /BusinessFiling/Entity/Search sets ASP.NET_SessionId + a BIGip cookie.
  * The form carries a reCAPTCHA v2 (sitekey below). One 2Captcha visual token
    (~45-65 s, ~$0.003) is posted as ``g-recaptcha-response`` and the SAME
    session then serves many searches; this module re-solves only when a
    response stops containing a results table / "no results" marker.
  * POST multipart: EntityName, EntitySearchTypeEnumId (1 contains, 2 begins,
    3 exact), ButtonType=Search, g-recaptcha-response.
  * Result table columns: name | date of incorporation | entity type | status |
    incorporated state.

Silent-success guard: a response only counts as an answer if it contains the
``EntitySearchResultsTable`` or the site's explicit empty-result text. Anything
else (captcha rejected, WAF page, error) is reported as ``error``, never as
"not found".

The 2Captcha key is read from TWOCAPTCHA_API_KEY or .secrets/2captcha_api_key.txt
(via foreclosure_scraper.enrichment_2captcha.solve_recaptcha_v2).
"""
from __future__ import annotations

import asyncio
import re
from datetime import datetime, timezone
from typing import Optional

import httpx
import structlog
from selectolax.parser import HTMLParser

log = structlog.get_logger()

BASE = "https://businessfilings.sc.gov"
SEARCH_URL = f"{BASE}/BusinessFiling/Entity/Search"
SITEKEY = "6Leb4xEUAAAAABb-cJNQHgSXe100c1ch58rsqKJh"
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")

_SUFFIXES = ("LLC", "L L C", "INC", "CORP", "CORPORATION", "LLP", "LP", "LTD",
             "CO", "COMPANY", "INCORPORATED", "LIMITED")
_DISTRESS_MARKERS = ("dissol", "revok", "forfeit", "admin", "cancel", "withdraw")


def norm_core(name: str) -> str:
    """Upper-case, punctuation-free, suffix-free comparison key."""
    s = (name or "").upper().replace("&", " AND ").replace("'", "").replace("\u2019", "")
    s = re.sub(r"[^A-Z0-9 ]", " ", s)
    s = re.sub(r"\bL L C\b", "LLC", s)
    toks = s.split()
    while toks and toks[-1] in _SUFFIXES:
        toks.pop()
    return " ".join(toks)


def search_term(name: str) -> str:
    """What we type into the box: name minus trailing entity suffix and commas."""
    s = re.sub(r"\bL\.L\.C\.?", "LLC", name or "", flags=re.I)
    s = re.sub(r"[,.]", " ", s)
    toks = s.split()
    while toks and toks[-1].upper() in _SUFFIXES:
        toks.pop()
    return " ".join(toks)


def is_distress(status: str) -> bool:
    st = (status or "").lower()
    return any(m in st for m in _DISTRESS_MARKERS)


def parse_results(html: str) -> Optional[list[dict]]:
    """Rows of the results table; [] for an explicit empty result; None if the
    page is neither (captcha rejected / error / unexpected)."""
    tree = HTMLParser(html)
    table = tree.css_first("table#EntitySearchResultsTable")
    if table is not None:
        out = []
        for tr in table.css("tbody tr"):
            tds = tr.css("td")
            if len(tds) < 5:
                continue
            a = tds[0].css_first("a")
            href = a.attributes.get("href", "") if a else ""
            out.append({
                "name": (a.text() if a else tds[0].text()).strip(),
                "date_of_incorporation": tds[1].text().strip(),
                "entity_type": tds[2].text().strip(),
                "status": tds[3].text().strip(),
                "incorporated_state": tds[4].text().strip(),
                "url": (BASE + href) if href.startswith("/") else href,
                "former_name": "Former" in tds[0].text(),
            })
        return out
    # Verified live 2026-12-19: an empty search returns a 7.5 KB page with no
    # results table, a "This name is available" banner and a "No Results" block.
    if any(re.fullmatch(r"\s*No Results\s*", n.text() or "") for n in tree.css("h1,h2,h3,h4,p,span,div,td")):
        return []
    return None


def pick_match(name: str, rows: list[dict]) -> tuple[Optional[dict], str]:
    """Choose the row for ``name``. Returns (row, quality): exact (same core
    name), or ambiguous/none. Never guesses among non-exact rows."""
    want = norm_core(name)
    exact = [r for r in rows if norm_core(r["name"]) == want and not r["former_name"]]
    if not exact:
        exact = [r for r in rows if norm_core(r["name"]) == want]
    if len(exact) == 1:
        return exact[0], "exact"
    if len(exact) > 1:
        # Same core name registered more than once (e.g. an old dissolved entity
        # and a re-registered one, seen live for PADGETT HOLDINGS LLC).
        # several entities share the core name (e.g. LLC + Inc, or re-registered):
        # prefer one whose suffix matches the query's, else flag ambiguous.
        q = re.sub(r"[^A-Z0-9 ]", " ", name.upper()).split()
        qsuf = q[-1] if q else ""
        same = [r for r in exact
                if (re.sub(r"[^A-Z0-9 ]", " ", r["name"].upper()).split() or [""])[-1] == qsuf]
        if len(same) == 1:
            return same[0], "exact_suffix"
        # Several equally good rows: report the live one if any exists, and let
        # lookup() decide distress conservatively from ALL of them.
        live = [r for r in exact if not is_distress(r["status"])]
        return (live or exact)[0], "ambiguous"
    return None, "none"


class SCSOSHttp:
    """One HTTP session + one reusable CAPTCHA token."""

    def __init__(self, solver=None, max_solves: int = 5):
        self._solver = solver
        self._client: Optional[httpx.AsyncClient] = None
        self._token: Optional[str] = None
        self.solves = 0
        self.max_solves = max_solves

    async def __aenter__(self):
        self._client = httpx.AsyncClient(
            timeout=45, follow_redirects=True,
            headers={"User-Agent": UA, "Accept": "text/html,application/xhtml+xml"})
        return self

    async def __aexit__(self, *a):
        if self._client:
            await self._client.aclose()

    async def _new_session(self) -> None:
        r = await self._client.get(SEARCH_URL)
        if r.status_code != 200 or "EntitySearchForm" not in r.text:
            raise RuntimeError(f"search page not served: HTTP {r.status_code}, {len(r.text)}B")
        self._token = None

    async def _solve(self) -> str:
        if self.solves >= self.max_solves:
            raise RuntimeError(f"max_solves={self.max_solves} reached")
        solver = self._solver
        if solver is None:
            from .enrichment_2captcha import solve_recaptcha_v2 as solver
        self.solves += 1
        tok = await solver(SITEKEY, SEARCH_URL)
        if not tok:
            raise RuntimeError("2Captcha returned no token")
        return tok

    async def _post(self, term: str, search_type: int) -> str:
        files = {
            "EntityName": (None, term),
            "EntitySearchTypeEnumId": (None, str(search_type)),
            "ButtonType": (None, "Search"),
            "g-recaptcha-response": (None, self._token or ""),
        }
        r = await self._client.post(SEARCH_URL, files=files, headers={"Referer": SEARCH_URL})
        if r.status_code != 200:
            raise RuntimeError(f"search POST HTTP {r.status_code}")
        return r.text

    async def search(self, term: str, search_type: int = 1) -> list[dict]:
        """Raw result rows for ``term``. Raises if no verifiable answer."""
        if self._client is None:
            raise RuntimeError("use 'async with SCSOSHttp()'")
        for attempt in range(2):
            if self._token is None:
                await self._new_session()
                self._token = await self._solve()
            html = await self._post(term, search_type)
            rows = parse_results(html)
            if rows is not None:
                return rows
            log.info("sc_sos_http.token_rejected_or_unexpected", attempt=attempt,
                     bytes=len(html))
            self._token = None  # force fresh session + token
        raise RuntimeError("no results table or empty marker after re-solve")

    async def lookup(self, entity_name: str) -> dict:  # noqa: C901
        """Status record for one entity name, shaped like sc_sos_entity.py's
        raw['sc_sos_entity'] (plus match metadata). ``found`` False means the
        site answered and had no matching entity."""
        term = search_term(entity_name)
        now = datetime.now(timezone.utc).isoformat()
        if len(term) < 3:
            return {"name": entity_name, "found": False, "error": "name too short",
                    "checked_at": now}
        rows = await self.search(term, 1)
        row, quality = pick_match(entity_name, rows)
        rec = {"name": entity_name, "search_term": term, "n_candidates": len(rows),
               "match_quality": quality, "checked_at": now, "method": "http_2captcha"}
        if row is None:
            rec.update(found=False, status=None, distress=False, url=SEARCH_URL,
                       candidates=[r["name"] for r in rows[:5]])
            return rec
        rec.update(found=True, matched_name=row["name"], status=row["status"],
                   entity_type=row["entity_type"],
                   original_filing_date=row["date_of_incorporation"],
                   incorporated_state=row["incorporated_state"],
                   registered_agent=None, url=row["url"],
                   distress=is_distress(row["status"]))
        if quality == "ambiguous":
            same = [r for r in rows if norm_core(r["name"]) == norm_core(entity_name)]
            rec["same_name_statuses"] = [r["status"] for r in same]
            # distress only when EVERY same-name entity is distressed
            rec["distress"] = all(is_distress(r["status"]) for r in same)
            rec["distress_possible"] = any(is_distress(r["status"]) for r in same)
        return rec


async def lookup_many(names: list[str], pause_s: float = 1.5, solver=None) -> list[dict]:
    """Look up names sequentially over one session/token. Failures become
    {'error': ...} records (never 'not found')."""
    out = []
    async with SCSOSHttp(solver=solver) as s:
        for nm in names:
            try:
                out.append(await s.lookup(nm))
            except Exception as exc:  # noqa: BLE001
                out.append({"name": nm, "found": None, "error": str(exc)[:200]})
            await asyncio.sleep(pause_s)
        log.info("sc_sos_http.done", n=len(names), solves=s.solves)
    return out


async def enrich_sc_sos_entity_http(listings, max_check: Optional[int] = None,
                                    solver=None) -> dict:
    """Drop-in portable twin of sc_sos_entity.enrich_sc_sos_entity(): same
    target selection, same raw['sc_sos_entity'] key, no browser. Errors are
    counted and leave the row untouched (so it is retried next run); a verified
    "No Results" answer is stored as found=False so it is not re-paid for."""
    import os
    from .name_normalize import is_entity
    cap = max_check if max_check is not None else int(os.environ.get("SC_SOS_ENTITY_MAX", "40"))
    stats = {"targets": 0, "checked": 0, "found": 0, "not_found": 0, "distress": 0,
             "errors": 0, "solves": 0}
    by_key: dict[str, list] = {}
    order: list[str] = []
    for li in listings:
        if li.state != "SC":
            continue
        nm = li.owner_name or li.defendant or ""
        if not nm or not is_entity(nm):
            continue
        raw = li.raw if isinstance(li.raw, dict) else {}
        if raw.get("sc_sos_entity"):
            continue
        key = norm_core(nm)
        if len(search_term(nm)) < 3:
            continue
        if key not in by_key:
            if len(order) >= cap:
                continue
            by_key[key] = []
            order.append(key)
        by_key[key].append((nm, li))
    stats["targets"] = len(order)
    if not order:
        return stats
    async with SCSOSHttp(solver=solver) as s:
        for key in order:
            nm, _ = by_key[key][0]
            try:
                rec = await s.lookup(nm)
            except Exception as exc:  # noqa: BLE001
                stats["errors"] += 1
                log.warning("sc_sos_http.error", name=nm, error=str(exc)[:120])
                continue
            stats["checked"] += 1
            stats["found" if rec.get("found") else "not_found"] += 1
            if rec.get("distress"):
                stats["distress"] += 1
            for n2, li in by_key[key]:
                if not isinstance(li.raw, dict):
                    li.raw = {}
                li.raw["sc_sos_entity"] = {**rec, "name": n2}
            await asyncio.sleep(1.5)
        stats["solves"] = s.solves
    return stats
