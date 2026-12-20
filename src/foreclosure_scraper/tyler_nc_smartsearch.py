"""NC eCourts Smart Search over plain HTTP (no browser) once the AWS WAF is cleared.

Verified live 2026-12-19 on VM (see docs/NC_ECOURTS_SMARTSEARCH_HTTP.md):

* The WAF (amazon_waf, region us-gov-west-1 scripts) is cleared by 2Captcha. The
  usable cookie is the solver's ``existing_token`` (NOT ``captcha_voucher``): sending
  it as ``aws-waf-token`` with a curl_cffi chrome131 session returns HTTP 200
  "Smart Search - Portal" (466KB) instead of 405 "Human Verification".
* Smart Search is two plain requests: POST the ``frmSS`` form to
  ``/Portal/SmartSearch/SmartSearch/SmartSearch`` (server keeps the criteria in the
  session), then GET ``/Portal/SmartSearch/SmartSearchResults`` for the HTML grid.
* ``caseCriteria.CourtLocation`` takes ONE county ("Buncombe County") and really
  filters (checked: Buncombe/Wake results are 100% that clerk). A comma list is
  silently ignored and returns all locations, so never batch counties.
* ``caseCriteria.SearchCriteria`` takes a case-number wildcard like ``26E0*``.
  A bare ``26E*`` is rejected ("Smart Search is having trouble processing your
  search"); ``26E`` alone returns "No cases match". Results are capped at 200
  cases per search ("could have returned more"), so callers must split by date.
* Grid paging is server-side: ``?CasesGrid-page=N`` and ``?CasesGrid-pageSize=200``.

Everything that parses HTML is a pure function so it is testable on fixtures.
"""
from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Callable, Optional

import structlog
from bs4 import BeautifulSoup

log = structlog.get_logger()

BASE = "https://portal-nc.tylertech.cloud"
DASH_URL = f"{BASE}/Portal/Home/Dashboard/29"
POST_URL = f"{BASE}/Portal/SmartSearch/SmartSearch/SmartSearch"
RESULTS_URL = f"{BASE}/Portal/SmartSearch/SmartSearchResults"
IMPERSONATE = "chrome131"
RESULT_CAP = 200


# --------------------------------------------------------------------------- #
# Pure parsing
# --------------------------------------------------------------------------- #
def parse_goku_props(html: str) -> Optional[dict]:
    """Return {key, iv, context, challenge_js, captcha_js} from a WAF challenge page.

    2Captcha's amazon_waf needs ``sitekey`` = gokuProps.key (the long blob), plus
    ``iv`` and ``context`` separately and the two script URLs the page loads.
    """
    m = re.search(r"gokuProps\s*=\s*(\{.*?\});", html, re.S)
    if not m:
        return None
    try:
        g = json.loads(m.group(1))
    except ValueError:
        return None
    ch = re.search(r'src="([^"]+/challenge\.js)"', html)
    cap = re.search(r'src="([^"]+/captcha\.js)"', html)
    if not (g.get("key") and g.get("iv") and g.get("context")):
        return None
    return {
        "key": g["key"], "iv": g["iv"], "context": g["context"],
        "challenge_js": ch.group(1) if ch else None,
        "captcha_js": cap.group(1) if cap else None,
    }


def is_waf_challenge(status: int, html: str) -> bool:
    return status in (405, 403) or "Human Verification" in html[:3000] or "gokuProps" in html


def is_search_page(html: str) -> bool:
    return "caseCriteria_SearchCriteria" in html and "frmSS" in html


def parse_form_defaults(html: str) -> dict:
    """Default values of every non-checkbox, non-button field of the frmSS form."""
    form = BeautifulSoup(html, "html.parser").find("form", id="frmSS")
    if form is None:
        return {}
    out: dict = {}
    for i in form.find_all(["input", "select"]):
        n = i.get("name")
        if n and i.get("type") not in ("button", "checkbox"):
            out[n] = i.get("value") or ""
    return out


@dataclass
class ResultsPage:
    state: str            # "rows" | "empty" | "error" | "unknown"
    rows: list = field(default_factory=list)
    total: int = 0
    capped: bool = False  # server says "could have returned more" (200 cap)
    page_range: tuple = (0, 0)
    snippet: str = ""   # visible text head, kept only when state is unknown


_ITEMS_RE = re.compile(r"(\d+)\s*-\s*(\d+)\s+of\s+(\d+)\s+items")


def parse_results(html: str) -> ResultsPage:
    """Parse a SmartSearchResults HTML fragment/page. Never guesses: anything it
    cannot positively recognise is state='unknown', never 'empty'."""
    if "No cases match your search" in html:
        return ResultsPage("empty")
    if "having trouble processing your search" in html:
        return ResultsPage("error")
    soup = BeautifulSoup(html, "html.parser")
    grid = soup.select_one("#CasesGrid")
    if grid is None:
        return ResultsPage("unknown", snippet=re.sub(r"\s+", " ", soup.get_text(" "))[:200])
    rows = []
    for tr in grid.select("tbody tr"):
        a = tr.select_one("a.caseLink")
        if a is None:
            continue

        def cell(cls: str) -> str:
            td = tr.select_one(f"td.{cls}")
            return td.get_text(" ", strip=True) if td else ""

        rows.append({
            "caseNumber": a.get_text(strip=True),
            "caseId": a.get("data-caseid") or "",
            "style": cell("party-case-style"),
            "filed": cell("party-case-filedate").split(" ")[0],
            "caseType": cell("party-case-type"),
            "status": cell("party-case-status"),
            "location": cell("party-case-location"),
            "partyName": cell("party-case-partyname"),
        })
    m = _ITEMS_RE.search(soup.get_text(" "))
    total = int(m.group(3)) if m else len(rows)
    rng = (int(m.group(1)), int(m.group(2))) if m else (1 if rows else 0, len(rows))
    capped = "could have returned more" in html
    return ResultsPage("rows" if rows else "unknown", rows, total, capped, rng)


def hit_to_row(hit: dict, fallback_county: str) -> dict:
    """Map a parse_results() row to the dict shape nc_ecourts_estates._row_to_listing
    already consumes (title -> decedent is recovered by _parties_from_text)."""
    style = hit.get("style") or ""
    parties = []
    if hit.get("partyName"):
        parties.append({"name": hit["partyName"], "role": ""})
    else:
        # Estate case titles read "IN THE MATTER OF THE ESTATE OF <Decedent>"
        m = re.search(r"ESTATE OF\s+(.+?)(?:,\s*(?:DECEASED|DEC'?D).*)?$", style, re.I)
        if m:
            parties.append({"name": m.group(1).strip(), "role": "Decedent"})
    return {
        "case_number": hit["caseNumber"],
        "case_type": hit.get("caseType") or "",
        "location": hit.get("location") or f"{fallback_county} Clerk of Superior Court",
        "status": hit.get("status") or "",
        "filed_date": hit.get("filed") or "",
        "detail_url": "",
        "parties": parties,
        "style": style,
        "rawText": style,
    }


def build_form(defaults: dict, *, criteria: str, county: str,
               start: date, end: date, case_type: str = "Estates") -> dict:
    d = dict(defaults)
    d.update({
        "caseCriteria.SearchCriteria": criteria,
        "caseCriteria.CourtLocation": f"{county} County" if not county.endswith("County") else county,
        "caseCriteria.CaseType": case_type,
        "caseCriteria.FileDateStart": start.strftime("%m/%d/%Y"),
        "caseCriteria.FileDateEnd": end.strftime("%m/%d/%Y"),
        "caseCriteria.AdvancedSearchOptionsOpen": "true",
        "caseCriteria.SearchCases": "true",
    })
    return d


def windows_to_prefixes(start: date, end: date) -> list[tuple[str, date, date]]:
    """Split [start, end] by calendar year; each gets its ``YYE0*`` case-number
    wildcard (6-digit sequences, so ``E0*`` covers 000000-099999)."""
    out = []
    y = start.year
    while y <= end.year:
        s = max(start, date(y, 1, 1))
        e = min(end, date(y, 12, 31))
        out.append((f"{y % 100:02d}E0*", s, e))
        y += 1
    return out


# --------------------------------------------------------------------------- #
# Network
# --------------------------------------------------------------------------- #
def _twocaptcha_key() -> Optional[str]:
    import os
    k = os.environ.get("TWOCAPTCHA_API_KEY")
    if k:
        return k
    for p in (".secrets/2captcha_api_key.txt", os.path.expanduser("~/.secrets/2captcha_api_key.txt")):
        try:
            v = open(p).read().strip()
            if v:
                return v
        except OSError:
            pass
    return None


def solve_waf_cookies(goku: dict, page_url: str = DASH_URL, *, api_key: Optional[str] = None,
                      timeout: float = 150.0) -> Optional[dict]:
    """2Captcha amazon_waf with the FULL parameter set. Returns the result dict."""
    from curl_cffi import requests as cr
    key = api_key or _twocaptcha_key()
    if not key:
        return None
    p = {"key": key, "method": "amazon_waf", "pageurl": page_url, "sitekey": goku["key"],
         "iv": goku["iv"], "context": goku["context"], "json": "1"}
    if goku.get("challenge_js"):
        p["challenge_script"] = goku["challenge_js"]
    if goku.get("captcha_js"):
        p["captcha_script"] = goku["captcha_js"]
    d = cr.post("https://2captcha.com/in.php", data=p, timeout=30).json()
    if d.get("status") != 1:
        log.warning("tyler_nc.2captcha_submit_error", err=str(d)[:120])
        return None
    t0 = time.time()
    while time.time() - t0 < timeout:
        time.sleep(5)
        r = cr.get("https://2captcha.com/res.php",
                   params={"key": key, "action": "get", "id": d["request"], "json": "1"},
                   timeout=30).json()
        if r.get("request") == "CAPCHA_NOT_READY":
            continue
        tok = r.get("request")
        if isinstance(tok, str) and tok.startswith("{"):
            tok = json.loads(tok)
        return tok if (r.get("status") == 1 and isinstance(tok, dict)) else None
    return None


class SmartSearchSession:
    """curl_cffi session that has cleared the WAF. Create with ``open_session()``."""

    def __init__(self, session, defaults: dict, reopen: Optional[Callable] = None):
        self.s = session
        self.defaults = defaults
        self._reopen = reopen

    def refresh(self) -> None:
        """Re-clear the WAF and swap in a fresh underlying session."""
        if self._reopen:
            new = self._reopen()
            if new:
                self.s, self.defaults = new.s, new.defaults

    def search(self, *, criteria: str, county: str, start: date, end: date,
               case_type: str = "Estates", pause: float = 0.4) -> list[ResultsPage]:
        """Run one search and return every grid page (page size 200)."""
        form = build_form(self.defaults, criteria=criteria, county=county,
                          start=start, end=end, case_type=case_type)
        self.s.get(DASH_URL, timeout=60)
        self.s.post(POST_URL, data=form, timeout=90,
                    headers={"Referer": DASH_URL, "Origin": BASE})
        hdr = {"Referer": RESULTS_URL, "X-Requested-With": "XMLHttpRequest"}
        first = self.s.get(RESULTS_URL + "?CasesGrid-pageSize=200", headers=hdr, timeout=90)
        pg = parse_results(first.text)
        pages = [pg]
        if pg.state != "rows":
            return pages
        n = 2
        while pg.page_range[1] < pg.total and n < 50:
            time.sleep(pause)
            nxt = self.s.get(f"{RESULTS_URL}?CasesGrid-page={n}", headers=hdr, timeout=90)
            pg = parse_results(nxt.text)
            pages.append(pg)
            if pg.state != "rows":
                break
            n += 1
        return pages


def open_session(max_attempts: int = 3, solver: Callable = solve_waf_cookies,
                 proxy: Optional[str] = None) -> Optional[SmartSearchSession]:
    """Clear the WAF and return a ready session, or None (a real wall, logged)."""
    from curl_cffi import requests as cr
    px: dict | None = {"https": proxy, "http": proxy} if proxy else None
    for attempt in range(1, max_attempts + 1):
        s = cr.Session(impersonate=IMPERSONATE, proxies=px)  # type: ignore[arg-type]
        r = s.get(DASH_URL, timeout=60)
        if is_search_page(r.text):
            return SmartSearchSession(s, parse_form_defaults(r.text), lambda: open_session(1, solver, proxy))
        goku = parse_goku_props(r.text)
        if not goku:
            log.warning("tyler_nc.no_goku_props", status=r.status_code, attempt=attempt)
            continue
        tok = solver(goku)
        if not tok or not tok.get("existing_token"):
            log.warning("tyler_nc.solver_no_token", attempt=attempt)
            continue
        for name in ("existing_token",):  # captcha_voucher is NOT accepted as the cookie
            s.cookies.set("aws-waf-token", tok[name], domain="portal-nc.tylertech.cloud")
        for c in ("AWSALB", "AWSALBCORS"):
            if tok.get(c):
                s.cookies.set(c, tok[c], domain="portal-nc.tylertech.cloud")
        r2 = s.get(DASH_URL, timeout=60)
        if is_search_page(r2.text):
            log.info("tyler_nc.waf_cleared", attempt=attempt, bytes=len(r2.text))
            return SmartSearchSession(s, parse_form_defaults(r2.text), lambda: open_session(max_attempts, solver, proxy))
        log.warning("tyler_nc.token_rejected", status=r2.status_code, attempt=attempt)
    return None


def enumerate_county(sess, county: str, start: date, end: date, *, depth: int = 0) -> tuple[list[dict], list[str]]:
    """All estate hits for one county in [start, end]. Windows that hit the 200 cap
    are bisected by date until under the cap; a single day still capped is reported
    in the second return value (truncated windows), never silently accepted."""
    hits: dict[str, dict] = {}
    truncated: list[str] = []
    for crit, s, e in windows_to_prefixes(start, end):
        _enum(sess, county, crit, s, e, hits, truncated)
    return list(hits.values()), truncated


def _enum(sess, county, crit, s, e, hits, truncated):
    pages = sess.search(criteria=crit, county=county, start=s, end=e)
    first = pages[0]
    # Live: after ~60-90s of continuous use a window answered with an unrecognised
    # page although the identical query succeeded when re-run. Retry, then re-clear
    # the WAF once, before reporting the window as truncated.
    for retry in range(3):
        if first.state != "unknown":
            break
        time.sleep(3 * (retry + 1))
        if retry == 2 and getattr(sess, "refresh", None):
            sess.refresh()
        pages = sess.search(criteria=crit, county=county, start=s, end=e)
        first = pages[0]
    if first.state == "error":
        truncated.append(f"{county} {s}..{e}: server error")
        return
    if first.state == "unknown":
        truncated.append(f"{county} {s}..{e}: unrecognised response")
        return
    if first.state == "empty":
        return
    got = [r for p in pages if p.state == "rows" for r in p.rows]
    # The server's cap is on RAW matches (one per party), so a capped window can show
    # fewer than 200 grouped cases (live: 197/198). Trust the flag, not the count.
    if first.capped and s < e:
        mid = s + (e - s) // 2
        _enum(sess, county, crit, s, mid, hits, truncated)
        _enum(sess, county, crit, mid + timedelta(days=1), e, hits, truncated)
        return
    if first.capped:
        truncated.append(f"{county} {s}: single day capped at {first.total}")
    for r in got:
        hits[r["caseNumber"]] = r
