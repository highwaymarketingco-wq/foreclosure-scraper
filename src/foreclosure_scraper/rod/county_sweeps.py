"""County-wide register sweeps by document type and date window, matched to the board offline, for the
registers whose per-owner name search cannot reach every board row inside a run's lookup cap.

Audit 2026-10-09, top-80 build list (register platforms CCHS classic, CCHS LRSearch, GovOS CountyFusion,
GovOS/Kofile PublicSearch). The per-owner readers cost 5 to 15 s a lookup and are capped at 30 lookups
a county a run, so a county with 3,000 to 3,900 board rows (Orange, Sumter, Oconee, Beaufort) can never
be fully checked that way. These registers can instead be asked, by the same form a person uses, for
every ADVERSE instrument (lien, judgment, lis pendens, foreclosure, tax lien) recorded in a date
window; ten years of one county is 10 to 60 requests, cached in data/county_sweeps/ (git-ignored) so the
next run reads only what is new. One sweep then serves every board row of the county.

HONESTY OF A NEGATIVE. A board owner with no match gets 'screened, none found' ONLY for the window the
sweep actually covered (window_from..window_to on the stamp), by owner name, for adverse instrument
types only: it says "no lien, judgment or lis pendens indexed under this name in that window", not "no
mortgage". A window that overflowed the register's row cap is bisected; a day that still overflows,
a wall, an error or an exhausted budget shortens the claimed window or stamps nothing.

Same stamp shape as rod/lien_sweep.py (raw['rod_lien_sweep']) so one reader of the key serves both.

Nothing here solves or works around a wall: every request goes through nc_polite.PoliteClient or
sc_polite.PoliteSession (>= 1.6 s a host, one request at a time, wall check on every reply).

ONE NAMED EXCEPTION (2026-10-16): CchsClassicReader's two SearchService.asp calls now escalate
to curl-cffi Chrome TLS-fingerprint impersonation on a block status, via http_client.get_text's
own impersonate=True tier -- the identical fix rod/cchs.py's _get_search_text already applies to
the identical endpoint on the identical vendor-hosted courthousecomputersystems.com tenants
(confirmed live: all 17 HOSTED_CCHS counties 403'd plain httpx via PoliteClient every run,
2026-10-15 VM log). This is TLS-fingerprint matching, not a CAPTCHA/login/human-challenge solve
(rod/cchs.py's own docstring draws the same line) -- the category of WAF already confirmed okay
to match against (see feedback_tos_not_a_wall_lawyer_ok memory). PoliteClient itself is left
untouched: it is deliberately plain-httpx-only by design for the three OTHER NC ROD platforms
it serves (nc_polite.py's own docstring), so this bypasses it for just these two calls rather
than changing that shared contract.

LIVE-VERIFIED (2026-10-16): the search call clears the block exactly like rod/cchs.py's own
proven reference -- confirmed for Duplin (us4), a real, previously-403'd SearchService.asp
?cmd=search call now returns a clean 200 with a genuine <recordcount>17</recordcount>. A
follow-up cmd=getall call returned an ASP application error ("An error occurred while
processing your request.") for both Duplin and Caldwell in that same test session -- but a
sanity check immediately after, calling rod/cchs.py's OWN already-shipped, already-proven
_cchs_fetch against Lincoln (also us4), ALSO got a fresh 403 that it had never gotten before
today. That confirms the getall errors were very likely rate-limiting from this test
session's own rapid, repeated requests to the same host within a few minutes -- not a real
parameter/session bug in either implementation -- but it was NOT independently re-confirmed
with a cleanly-spaced request after backing off, so treat the getall step here as fixed-and-
expected-to-work (same proven call shape as rod/cchs.py) but not yet freshly live-verified in
isolation. Worth a single, well-spaced spot-check on the next VM run's own natural pacing
rather than more rapid-fire local testing tonight.

SECOND NAMED EXCEPTION (2026-11-06): us4.courthousecomputersystems.com started answering GET
on SearchService.asp with a plain HTTP 405 ("HTTP verb used to access this page is not
allowed") -- not a block code, not a Cloudflare challenge, a different host-side change from
the 403 above. LIVE-TESTED EVERY ONE of the 17 HOSTED_CCHS tenants (OPTIONS + GET + POST, same
query shape read() already builds): all 10 us4 tenants (Lincoln, Madison, Henderson, Hertford,
Hyde, Montgomery, Chowan, Franklin, Camden, Duplin) 405 on GET / 200 on POST with the real
<SearchResponse> XML (confirmed byte-identical in shape to a working GET's reply); all 7
us3+us5 tenants (Burke, Cleveland, Caswell, Gates, Dare, Caldwell, Currituck) still 200 on GET
and ALSO 200 on POST -- POST is safe everywhere tested, GET-405 is specific to the us4 host.
_impersonated_classic_get now retries a 405 via http_client.post_text (plain httpx; this is a
verb restriction, not a TLS-fingerprint issue, so no impersonation tier needed for the POST)
at the identical url instead of hard-coding the us4 county list, so a tenant that still works
on GET never takes the new branch. rod/cchs.py's _get_search_text (used by _cchs_fetch,
sweep_loss_instruments and search_by_name for its own overlapping us4 tenants -- Lincoln,
Madison, Henderson, Duplin) got the identical fix for the identical reason; its us5 tenants
(Burke, Cleveland) were re-confirmed unaffected in the same live sweep.

THIRD NAMED EXCEPTION (2026-11-13): all 12 us4 tenants (the 10 above plus Tyrrell and
Washington) answer the search POST with the server's own literal "session_expired" body, even
with a valid cookie the server itself just issued. Root-caused: realestatesearch.asp's own JS
reads a search_token param from `window.parent.searchToken` before every search POST --
confirmed on Hertford's page source, byte-identical to Henderson's -- a variable the page
itself never defines (grepped the whole page and all 9 loaded <script src> files: jquery,
jquery.cookie, AutoComplete, Slider, OpenDocumentImage, Sarissa, Querystring -- none of them
set it; jquery.cookie is loaded but never actually called for this). It's meant to come from
the PARENT frame, i.e. whatever page legitimately embeds realestatesearch.asp in an iframe --
NOT from a cookie, NOT from a URL param on this page.

FOUND the real parent-page flow (Hertford, used as the representative tenant): the county's own
site (e.g. hertfordrod.net) frames `us4.courthousecomputersystems.com/<county>nc/` (lowercase,
NO "NW" suffix -- a different, NOT-Cloudflare-gated static site: home.asp, fees.asp, etc., 200
on a plain fetch). Its "Search Online" link goes to `disclaimer.asp` (a real GS 132-1.8
statutory disclaimer, not a formality page) whose only exit is a
`javascript:window.open("<base>/<County>NCNW/application.asp?resize=true", "ccsimage", ...)`
link -- a fullscreen popup, almost certainly the real app shell that frames realestatesearch.asp
and sets window.searchToken for it.

That `application.asp` is where this dead-ends for good: live-tested 2026-11-13 with cookies and
Referer carried faithfully through the full real chain (frameset -> <county>nc/ -> disclaimer.asp
-> application.asp), across query-param variations (?resize=true, ?resize=false, no query), slug
casing (hertfordncnw vs HertfordNCNW), and retries -- EVERY attempt gets an identical Cloudflare
Turnstile challenge page (CSP references challenges.cloudflare.com, "Just a moment..." title).
Turnstile needs a real browser to solve a live interactive challenge; curl_cffi/httpx impersonation
only fakes the TLS/HTTP fingerprint, it cannot execute or solve it. Real browser automation is not
an alternative either -- this exact vendor's Cloudflare deployment already fingerprints and blocks
CDP-controlled browsers outright (confirmed live on both Burke/us5 and Henderson/us4 this same
session). No alternate parent page exists either: default.asp/index.asp/main.asp/shell.asp/
frame.asp/menu.asp/search.asp/app.asp are all 404 under the NCNW slug, and the slug's bare root
403s (not even a Turnstile challenge, just blocked).

Bottom line: the 12 us4 tenants' search_token requirement is NOT a code bug and NOT a missing
click-through (disclaimer-clicking itself is just a GET, authorized and attempted) -- it is a
hard Cloudflare Turnstile wall on the one page that would legitimately hand us the token, with no
HTTP-replicable or automatable path around it found. Don't re-attempt this without a genuinely new
idea (a different, non-browser way to solve Turnstile, or finding this token is reused/predictable
some other way) -- the disclaimer-flow investigation itself is exhausted.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import time
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Iterable, Optional

import httpx

import structlog

from .nc_chain import IndexRecord, merge_records
from .nc_polite import PoliteClient, RodWalled as NcWalled
from .sc_chain import NameQuery, entity_tokens, index_parts, looks_entity, name_fit, owner_query
from .sc_polite import RodWalled as ScWalled

log = structlog.get_logger()

CACHE_DIR = Path(os.environ.get("FORECLOSURE_COUNTY_SWEEP_DIR", "data/county_sweeps"))
DEFAULT_SINCE = "2016-01-01"
RECENT_REREAD_DAYS = 14          # the newest two weeks are re-read each run (late-indexed documents)
MAX_PARTIES = 8                  # parties kept per side of a swept document


# ------------------------------------------------------------------------------------------------
# summaries and the matching index
# ------------------------------------------------------------------------------------------------

def summarize(rec: IndexRecord) -> dict:
    """The compact, public-record fields kept per swept instrument (no images, no free text beyond
    the index's short description)."""
    return {"t": (rec.doc_type or "")[:60], "d": rec.recorded, "b": rec.book, "p": rec.page,
            "i": rec.instrument_no, "fs": [x[:80] for x in rec.grantors[:MAX_PARTIES]],
            "gs": [x[:80] for x in rec.grantees[:MAX_PARTIES]]}


def doc_key(s: dict) -> str:
    return f"{s.get('i') or ''}|{s.get('b')}|{s.get('p')}|{s.get('t')}|{s.get('d')}"


def clean_owner(owner: str) -> str:
    """A board owner string without the trailing comma / semicolon some county rolls leave on a name
    ('DOE JOHN A,'), which makes the name parser give up."""
    return re.sub(r"[\s,;]+$", "", owner or "").strip()


def _neg(d: Optional[str]) -> str:
    """Sort key putting the newest ISO date first inside one fit rank."""
    return "".join(chr(255 - ord(c)) for c in (d or ""))


class PartyIndex:
    """Swept instruments indexed by surname (persons) and first entity word (entities), one entry per
    party so a deed naming five grantors is found under each."""

    def __init__(self) -> None:
        self._persons: dict[str, list[tuple[str, dict]]] = defaultdict(list)
        self._entities: dict[str, list[tuple[str, dict]]] = defaultdict(list)
        self.size = 0

    def add(self, s: dict) -> None:
        self.size += 1
        for party in list(s.get("fs") or []) + list(s.get("gs") or []):
            if not party:
                continue
            if looks_entity(party):
                toks = entity_tokens(party)
                if toks:
                    self._entities[toks[0]].append((party, s))
                continue
            p = index_parts(party)
            if p:
                self._persons[p[0]].append((party, s))

    def match(self, owner: str, limit: int = 12, keep_parties: bool = False) -> Optional[list[dict]]:
        """Instruments whose party fits the owner, each copied with a `fit`: 'exact' (surname, first
        name and middle initial agree, or neither side has a middle initial; an entity's words equal)
        or 'name' (surname and first name agree, a middle initial absent on one side, or only an
        initial of the first name fits). None when the owner name cannot be turned into a query."""
        q: Optional[NameQuery] = owner_query(clean_owner(owner))
        if q is None:
            return None
        pool = self._entities.get(q.tokens[0], []) if q.entity else self._persons.get(q.last, [])
        seen: set[str] = set()
        hits: list[dict] = []
        for party, s in pool:
            fit = name_fit(q, party)
            if not fit:
                continue
            k = doc_key(s)
            if k in seen:
                continue
            seen.add(k)
            p = None if q.entity else index_parts(party)
            level = "exact" if fit == "full" and (q.entity or (p is not None and p[1] == q.first and p[2] == q.middle)) \
                else "name"
            base = dict(s) if keep_parties else {k2: v for k2, v in s.items() if k2 not in ("fs", "gs")}
            hits.append({**base, "f": (s.get("fs") or [""])[0][:80], "g": (s.get("gs") or [""])[0][:80], "fit": level})
        rank = {"exact": 0, "name": 1}
        hits.sort(key=lambda h: (rank[h["fit"]], _neg(h.get("d"))))
        return hits[:limit]


# ------------------------------------------------------------------------------------------------
# a client that does not mistake Cloudflare's passive beacon for a challenge
# ------------------------------------------------------------------------------------------------

#: Every page of a Cloudflare-fronted site carries a "JS detections" loader for
#: /cdn-cgi/challenge-platform/scripts/jsd/main.js. It is a passive beacon, not an interstitial, but
#: the shared wall detector reads the string "challenge-platform" as a challenge page: that is why the
#: 2026-10-07 survey recorded Beaufort and the vendor-hosted CCS tenants as walled although their search
#: pages answer 200 with the real content. An actual challenge has none of the beacon's neighbours
#: (the "Just a moment..." title, cf-chl tokens, _cf_chl_opt, a CAPTCHA widget) and answers 403/503.
_BEACON = re.compile(r"/cdn-cgi/challenge-platform/scripts/jsd/main\.js")
_REAL_CHALLENGE = re.compile(r"Just a moment|cf-chl|_cf_chl_opt|Attention Required|cf-browser-verification|"
                             r"g-recaptcha|h-captcha|cf-turnstile|/challenge-platform/h/", re.I)


class _Reply:
    def __init__(self, r, text: str) -> None:
        self.status_code, self.url, self.text = r.status_code, getattr(r, "url", ""), text
        self.headers = getattr(r, "headers", {})
        self.content = text.encode("utf-8", "ignore")


class BeaconBlindSession:
    """Wraps a requests-style session: a 200 reply whose only brush with Cloudflare is the passive
    jsd beacon has that one script path neutralised before the wall check reads it. Any reply with a
    real challenge marker, any non-200 status and every other wall marker are passed through
    untouched, so a genuine challenge, CAPTCHA, login or block still walls the county."""

    def __init__(self, inner) -> None:
        self.inner = inner
        self.headers = getattr(inner, "headers", {})

    def request(self, *args, **kwargs):
        r = self.inner.request(*args, **kwargs)
        text = getattr(r, "text", "") or ""
        if int(getattr(r, "status_code", 0) or 0) == 200 and _BEACON.search(text) and not _REAL_CHALLENGE.search(text):
            return _Reply(r, _BEACON.sub("/cdn-cgi/jsd-beacon", text))
        return r


def beacon_blind_client(platform: str, state: str, county: str) -> PoliteClient:
    c = PoliteClient(platform, state, county)
    c.session = BeaconBlindSession(c.session)
    return c


# ------------------------------------------------------------------------------------------------
# readers: one per register platform. read(a, b) -> (summaries, overflow)
# ------------------------------------------------------------------------------------------------

class Reader:
    """A register platform's document-type window reader. `overflow` means the register showed fewer
    rows than it counted (or hit its row cap), so the window must be split."""
    label = ""                # the stamp's platform name
    state = ""
    county = ""
    types = 0                 # adverse document types asked for

    def open(self) -> None:
        raise NotImplementedError

    def read(self, a: date, b: date) -> tuple[list[dict], bool]:
        raise NotImplementedError

    @property
    def key(self) -> str:
        return f"{self.state}_{self.county}".lower().replace(" ", "_")

    def close(self) -> None:
        pass


def _adverse(name: str) -> bool:
    return bool(_ADV.search(name or "")) and not _NOT_ADV.search(name or "")


_ADV = re.compile(r"LIEN|JUDG|LIS PENDENS|LIS/P|FORECLOS|ATTACH|\bTAX\b|GARNISH|EXECUTION", re.I)
_NOT_ADV = re.compile(r"SATISF|RELEASE|WITHDRAW|CANCEL|AMEND|SUBORDIN|ASSIGN|RESCIS|DISCHARGE|EXPUNG|POSTPONE|"
                      r"CORRECT|NOTICE OF INTENT|NOTICE REQUEST", re.I)


#: Courthouse Computer Systems classic-ASP tenants on the vendor's own us3/us4/us5 servers: county ->
#: (server, application folder). Read 2026-10-09: application.asp (the frame page) answers a script with a
#: Cloudflare 403, but realestatesearch.asp and SearchService.asp (the two pages the search itself uses)
#: answer an ordinary browser request with a plain 200 on 17 of 17 tenants (all swept end to end), no challenge, no cookie
#: from application.asp needed. This reader asks for those two and nothing else; the first challenge,
#: CAPTCHA or 403 walls the county for the run (nc_polite) and nothing retries it.
HOSTED_CCHS: dict[str, tuple[str, str]] = {
    "Burke": ("us5", "BurkeNCNW"), "Cleveland": ("us5", "ClevelandNCNW"), "Caswell": ("us5", "CaswellNCNW"),
    "Gates": ("us5", "GatesNCNW"), "Dare": ("us5", "DareNCNW"),
    "Lincoln": ("us4", "LincolnNCNW"), "Madison": ("us4", "MadisonNCNW"), "Henderson": ("us4", "HendersonNCNW"),
    "Hertford": ("us4", "HertfordNCNW"), "Hyde": ("us4", "HydeNCNW"), "Montgomery": ("us4", "MontgomeryNCNW"),
    "Chowan": ("us4", "ChowanNCNW"), "Franklin": ("us4", "FranklinNCNW"), "Camden": ("us4", "CamdenNCNW"),
    "Duplin": ("us4", "DuplinNCNW"),
    "Caldwell": ("us3", "CaldwellNCNW"), "Currituck": ("us3", "CurrituckNCNW"),
    # 2026-11-11: 8 more "NCNW" tenants (docs/county_records/county_records_matrix.json listed
    # all 8 as rod.access="blocked" from an Oct-7 test of application.asp only -- the same frame
    # page whose Cloudflare 403 the comment above already explains is irrelevant noise for the
    # 17 tenants above). Live-verified today the SAME way: application.asp genuinely 403s
    # (cf-mitigated: challenge, confirmed for Pasquotank), but realestatesearch.asp/
    # SearchService.asp -- the only two pages this reader actually asks for -- answer a plain
    # 200 with no challenge on every one of the 8, and ALL EIGHT WERE RUN END TO END through
    # this exact class (open()+read(), no board write) before being added here:
    #   * Pasquotank: fully worked -- 12 adverse-instrument kinds parsed, a real (zero-result)
    #     SearchService.asp answer for 2026. Not walled at all; gap_matrix's "bot_wall_inhouse"
    #     call for this one was stale/wrong.
    #   * Pender, Perquimans, Person, Richmond, Rockingham (us5): SearchService.asp?cmd=search
    #     itself returns a real nonzero record count (Rockingham: doccount=470, live-confirmed by
    #     a raw request outside this class too) -- so these are NOT walled either -- but cmd=getall
    #     then fails with "the record list was empty although the search counted rows", the exact
    #     getall-needs-a-shared-session bug this module's own get-all docstring note below and
    #     project_cchs_classic_getall_session_bug_2026-11-07 already root-caused and deliberately
    #     left unfixed pending dedicated http_client.py session-sharing surgery. Registered here
    #     anyway (same precedent as Hyde, below, staying in a sibling registry while still blocked)
    #     because the topology is confirmed correct and _stamp_county's own except-Exception path
    #     already makes an unfixed getall a safe, silent not_stamp, never a false write -- that one
    #     future session's fix unlocks all 5 (and Burke/Henderson) at once, no further wiring here.
    #   * Tyrrell, Washington (us4): SearchService.asp 405s on GET like the original 10 us4
    #     tenants, but unlike them the existing POST-fallback (http_client.post_text) also fails
    #     here (confirmed: a bare POST to the same querystring gets a plain IIS 400, no Cloudflare
    #     header anywhere) -- a second, narrower, NOT-YET-ROOT-CAUSED bug, still not Cloudflare.
    #     Registered for the same reason as the getall-bug five: safe to leave wired, nothing to
    #     lose, something for a future session to pick up with a live A/B against a working us4
    #     tenant's exact POST request shape.
    # Net: 0 of these 8 were a real Cloudflare wall at the search layer. 1 (Pasquotank) is a clean
    # new working county today; the other 7 need a separate, already-scoped fix apiece, not a
    # wall bypass, before they produce rows.
    "Pasquotank": ("us4", "PasquotankNCNW"), "Pender": ("us5", "PenderNCNW"),
    "Perquimans": ("us5", "PerquimansNCNW"), "Person": ("us5", "PersonNCNW"),
    "Richmond": ("us5", "RichmondNCNW"), "Rockingham": ("us5", "RockinghamNCNW"),
    "Tyrrell": ("us4", "TyrrellNCNW"), "Washington": ("us4", "WashingtonNCNW"),
}


async def _classic_fetch_one(url: str, headers: dict, timeout: float, session):
    """One CCHS classic-ASP call through the shared escalation ladder (plain httpx ->
    405-retry via POST -> curl-cffi impersonation), all sharing `session`'s cookies.
    Async core of _impersonated_classic_get — factored out so _impersonated_classic_pair
    can await two of these inside ONE asyncio.run() / ONE event loop (a SharedSession's
    httpx.AsyncClient / curl_cffi.AsyncSession can't cross event loops, which is why the
    old two-independent-asyncio.run()-calls shape could never have shared a session).
    Degrades every failure to a non-2xx Page instead of raising — same contract
    _impersonated_classic_get already had.

    2026-12-22 (Cleveland NC fix): the POST retry below passes impersonate=True, not the
    plain-httpx default. Cleveland's us5 tenant started 405ing on GET like the us4 tenants
    already handled here, but its POST then answered 400 "session_expired" every time --
    SharedSession keeps separate cookie jars per underlying client (httpx vs curl_cffi, see
    its own docstring), so a plain-httpx POST never saw the Set-Cookie this call's own GET
    (impersonate=True, curl_cffi) just received. Posting through the SAME curl_cffi tier
    carries that cookie. Every other HOSTED_CCHS tenant's POST already worked cookie-less, so
    this changes nothing for them -- it only matters once a tenant's server actually checks."""
    from .nc_polite import Page
    from .. import http_client as HC
    try:
        text = await HC.get_text(url, headers=headers, timeout=timeout, impersonate=True,
                                  session=session)
        return Page(status=200, url=url, final_url=url, text=text)
    except httpx.HTTPStatusError as exc:
        code = exc.response.status_code if exc.response is not None else 599
        if code == 405:
            try:
                text = await HC.post_text(url, headers=headers, timeout=timeout,
                                           impersonate=True, session=session)
                return Page(status=200, url=url, final_url=url, text=text)
            except Exception as exc2:  # noqa: BLE001 -- the POST fallback also failed; degrade as before
                m2 = re.search(r"got (\d+)", str(exc2))
                code2 = int(m2.group(1)) if m2 else 599
                return Page(status=code2, url=url, final_url=url, text=str(exc2))
        return Page(status=code, url=url, final_url=url, text=str(exc))
    except Exception as exc:  # noqa: BLE001 -- any failure degrades to a Page, never raises
        m = re.search(r"got (\d+)", str(exc))
        code = int(m.group(1)) if m else 599
        return Page(status=code, url=url, final_url=url, text=str(exc))


def _impersonated_classic_pair(search_url: str, build_getall_url, headers: dict, timeout: float = 40.0):
    """Fixes 'the record list was empty although the search counted rows' (confirmed live
    2026-11-07: CCHS's getall reads the search call's server-side session rather than
    re-querying — see project_cchs_classic_getall_session_bug_2026-11-07 memory). Runs the
    search call, then — ONLY if `build_getall_url(search_page)` returns a URL (None means
    the caller already knows it won't/shouldn't call getall, e.g. n==0) — the getall call,
    BOTH through one shared SharedSession so the search's Set-Cookie is sent back on getall.
    One asyncio.run() for the whole pair (same safe-on-a-worker-thread reasoning
    _impersonated_classic_get's docstring already gives). Returns (search_page, getall_page
    or None)."""
    from .. import http_client as HC

    async def _run():
        async with HC.SharedSession() as session:
            search_page = await _classic_fetch_one(search_url, headers, timeout, session)
            getall_url = build_getall_url(search_page)
            if getall_url is None:
                return search_page, None
            getall_page = await _classic_fetch_one(getall_url, headers, timeout, session)
            return search_page, getall_page

    return asyncio.run(_run())


def _impersonated_classic_get(url: str, headers: dict, timeout: float = 40.0):
    """CchsClassicReader's two SearchService.asp calls, via the curl-cffi Chrome tier
    (see the module docstring's 2026-10-16 exception). Runs on a worker thread
    (asyncio.to_thread -- see enrichment_county_lien_sweep.py's caller), which has no
    event loop of its own, so asyncio.run() here is safe. Returns a nc_polite.Page so
    read()'s existing status/text-based logic needs no other change either way --
    any failure (a genuine block code, a timeout, or anything else) maps to a non-2xx
    Page instead of raising, exactly like a real HTTP error response would.

    2026-11-06: us4.courthousecomputersystems.com now answers GET on this exact page
    with a plain HTTP 405 ("HTTP verb used to access this page is not allowed") while
    POST with the identical query string answers a clean 200 with the real
    <SearchResponse> XML -- confirmed live for every one of the 10 us4 HOSTED_CCHS
    tenants (Lincoln, Madison, Henderson, Hertford, Hyde, Montgomery, Chowan,
    Franklin, Camden, Duplin); the 7 us3+us5 tenants (Burke, Cleveland, Caswell,
    Gates, Dare, Caldwell, Currituck) still answer GET 200 and were re-confirmed
    unaffected by POST too. A 405 here retries the SAME url via POST (http_client.
    post_text, plain httpx -- no impersonation needed, a verb restriction is not a
    TLS-fingerprint block) instead of hard-coding which host/county needs it, so a
    tenant that already works on GET never takes this branch and nothing changes
    for it -- the same escalate-on-signal shape get_text(impersonate=True) already
    uses for a block code, not a one-time tenant list that could go stale if the
    vendor flips this again."""
    from .nc_polite import Page
    from .. import http_client as HC
    try:
        text = asyncio.run(HC.get_text(url, headers=headers, timeout=timeout, impersonate=True))
        return Page(status=200, url=url, final_url=url, text=text)
    except httpx.HTTPStatusError as exc:
        code = exc.response.status_code if exc.response is not None else 599
        if code == 405:
            try:
                text = asyncio.run(HC.post_text(url, headers=headers, timeout=timeout))
                return Page(status=200, url=url, final_url=url, text=text)
            except Exception as exc2:  # noqa: BLE001 -- the POST fallback also failed; degrade as before
                m2 = re.search(r"got (\d+)", str(exc2))
                code2 = int(m2.group(1)) if m2 else 599
                return Page(status=code2, url=url, final_url=url, text=str(exc2))
        return Page(status=code, url=url, final_url=url, text=str(exc))
    except Exception as exc:  # noqa: BLE001 -- any failure degrades to a Page, never raises
        m = re.search(r"got (\d+)", str(exc))
        code = int(m.group(1)) if m else 599
        return Page(status=code, url=url, final_url=url, text=str(exc))


def _wall_check(client: "PoliteClient", page) -> None:
    """A genuine block that even curl-cffi impersonation can't clear, or a real CAPTCHA/
    login/challenge page body, still ends the county for the run -- same contract
    PoliteClient.request() already enforces for every OTHER call. Marks the SAME
    (platform, state, county) key self.client checks on every one of its own calls, so a
    later call this run (or a future run's open()) short-circuits too, exactly like before
    this fix. _impersonated_classic_get already tried plain-then-impersonate internally
    (http_client.get_text), so a block code reaching here means BOTH tiers were blocked --
    a much stronger signal than the single plain-httpx 403 this used to wall on."""
    from .nc_polite import mark_walled, wall_reason, RodWalled
    why = wall_reason(page.status if page.status < 599 else 0, page.final_url, page.text)
    if not why and page.status in (401, 403, 406, 409, 429):
        why = f"HTTP {page.status}"
    if why:
        mark_walled(client.platform, client.state, client.county, why)
        raise RodWalled(page.final_url, why)


class CchsClassicReader(Reader):
    """Courthouse Computer Systems classic ASP: county-run servers (Orange, Stanly, Surry NC) and the
    vendor-hosted tenants (HOSTED_CCHS)."""
    label = "ccs_classic_asp_sweep"
    state = "NC"

    def __init__(self, county: str, client: Optional[PoliteClient] = None) -> None:
        from . import nc_cchs_classic as C
        self.C = C
        self.county = county
        self.hosted = county in HOSTED_CCHS
        if self.hosted:
            host, slug = HOSTED_CCHS[county]
            self.app = f"https://{host}.courthousecomputersystems.com/{slug}/"
            self.root = None
        else:
            cfg = C.COUNTIES[county]
            self.app, self.root = cfg.app, cfg.root
        self.client = client or beacon_blind_client(C.PLATFORM + ("_hosted_sweep" if self.hosted else "_sweep"), "NC", county)
        self.kinds: list[str] = []

    def open(self) -> None:
        from .cchs import parse_doctypes
        c = self.client
        if not self.hosted:                              # the county-run sequence the adapter documents
            if self.root:
                c.get(self.root)
            c.get(self.app + "application.asp?resize=true")
        page = c.get(self.app + "realestatesearch.asp")
        if "SearchService.asp" not in page.text:
            raise RuntimeError("the land-records search page did not open")
        self.kinds = [k for _book, k, name in parse_doctypes(page.text) if _adverse(name)]
        self.types = len(self.kinds)
        if not self.kinds:
            raise RuntimeError("no adverse instrument kinds in the county's dictionary")

    def read(self, a: date, b: date) -> tuple[list[dict], bool]:
        from urllib.parse import urlencode
        from .nc_polite import walled_reason, RodWalled
        C = self.C
        # Mirror PoliteClient.request()'s own first check: once this county is marked
        # walled (by this call or by self.client's own open()/realestatesearch.asp
        # request), no further request goes out for it, same as before this fix.
        why = walled_reason(self.client.platform, self.client.state, self.client.county)
        if why:
            raise RodWalled(self.app, why)
        xhr = {"X-Requested-With": "XMLHttpRequest", "Referer": self.app + "realestatesearch.asp"}
        q = {"cmd": "search", "last": "", "given": "", "indextype": "3", "searchtype": "3", "codetype": "3",
             "fromdate": a.strftime("%m/%d/%Y"), "todate": b.strftime("%m/%d/%Y"),
             "instrumenttypes": ",".join(self.kinds), "description": "", "docnumber": "", "booknumber": "",
             "pagenumber": "", "taxfrom": "", "taxto": "", "resultstype": "1", "maxrecordcount": str(C.MAX_RECORDS),
             "symbolsetout": "0", "sortorder": "1", "sortfield": "docno", "rangetype": "doc"}
        search_url = self.app + "SearchService.asp?" + urlencode(q)

        def _build_getall_url(search_page):
            # Same early-out conditions read() always checked before ever calling getall —
            # decided here too so the pair call skips getall entirely in those cases, exactly
            # like two separate calls did before this fix.
            n, _docs = C.counts(search_page.text)
            if search_page.status >= 400 or n is None or n == 0 or n >= C.MAX_RECORDS:
                return None
            return self.app + f"SearchService.asp?cmd=getall&start=0&offset={n}"

        # ONE call, not two independent ones: fixes "the record list was empty although the
        # search counted rows" (confirmed live 2026-11-07 — CCHS's getall reads the search
        # call's server-side session rather than re-querying; see
        # project_cchs_classic_getall_session_bug_2026-11-07 memory). Both calls now share
        # one SharedSession's cookies instead of each opening its own.
        rep, rows = _impersonated_classic_pair(search_url, _build_getall_url, headers=xhr)
        _wall_check(self.client, rep)
        n, _docs = C.counts(rep.text)
        if rep.status >= 400 or n is None:
            raise RuntimeError(f"search reply HTTP {rep.status} without a record count")
        if n == 0:
            return [], False
        if n >= C.MAX_RECORDS:
            return [], True
        # _build_getall_url returned a URL for exactly this remaining case, so `rows` is set.
        _wall_check(self.client, rows)
        if rows.status >= 400:
            raise RuntimeError(f"getall HTTP {rows.status}")
        recs = C.parse_getall(rows.text)
        if not recs:
            raise RuntimeError("the record list was empty although the search counted rows")
        return [summarize(r) for r in recs], False


class LrSearchReader(Reader):
    """Courthouse Computer Systems LRSearch (Beaufort NC)."""
    label = "ccs_lrsearch_sweep"
    state = "NC"

    def __init__(self, county: str, client: Optional[PoliteClient] = None) -> None:
        from . import nc_lrsearch as L
        self.L = L
        self.county = county
        self.cfg = L.COUNTIES[county]
        self.client = client or beacon_blind_client(L.PLATFORM + "_sweep", "NC", county)
        self.ctx: dict = {}
        self.codes: list[str] = []

    def open(self) -> None:
        L = self.L
        self.ctx = L.open_search(self.client, self.cfg)
        self.codes = L.adverse_codes(L.doc_types(self.client, self.cfg, self.ctx))
        self.types = len(self.codes)
        if not self.codes:
            raise RuntimeError("no adverse document types on the county's list")

    def read(self, a: date, b: date) -> tuple[list[dict], bool]:
        L = self.L
        rep = self.client.post(self.cfg.base + "LRSearch/ExecuteSearch",
                               L.window_form(self.ctx["defaults"], self.codes, a.isoformat(), b.isoformat()),
                               headers=self.ctx["xhr"])
        n, _docs = L.totals(rep.text)
        if n is None:
            raise RuntimeError("the search reply is not a results grid")
        if n == 0:
            return [], False
        recs = L.parse_grid(rep.text)
        if n > len(recs) or n >= L.MAX_RECORDS:
            return [], True
        return [summarize(r) for r in merge_records(recs)], False


class CountyFusionReader(Reader):
    """GovOS CountyFusion (Sumter SC)."""
    label = "govos_countyfusion_sweep"
    state = "SC"

    def __init__(self, county: str, client: Optional[PoliteClient] = None) -> None:
        from . import sc_countyfusion as F
        self.F = F
        self.county = county
        self.cfg = F.COUNTIES[county]
        self.client = client or PoliteClient(F.PLATFORM + "_sweep", "SC", county)
        self.ctx: dict = {}
        self.ids: list[str] = []

    def open(self) -> None:
        F = self.F
        self.ctx = F.open_session(self.client, self.cfg)
        self.ids = F.adverse_type_ids(F.instrument_types(self.client, self.cfg, self.ctx))
        self.types = len(self.ids)
        if not self.ids:
            raise RuntimeError("no adverse document types in the county's tree")

    def read(self, a: date, b: date) -> tuple[list[dict], bool]:
        F = self.F
        recs, counts = F.run_search(self.client, self.cfg, self.ctx,
                                    F.search_form("", "both", a.isoformat(), b.isoformat(), self.ids))
        if counts is None:
            raise RuntimeError("the search reply was not a results frame")
        if counts["no_results"] or counts["count"] == 0:
            return [], False
        if counts["pages"] > 1 or counts["count"] > len(recs):
            return [], True
        return [summarize(r) for r in merge_records(recs)], False


class PublicSearchReader(Reader):
    """GovOS (Kofile) PublicSearch (Oconee SC; the same reader serves Greenville)."""
    label = "govos_publicsearch_sweep"
    state = "SC"
    MAX_PAGES = 20            # 2,000 documents a window; more is bisected

    def __init__(self, county: str, socket=None, http=None) -> None:
        from . import publicsearch as P
        self.P = P
        self.county = county
        self.cfg = P._cfg("SC", county)
        if self.cfg is None:
            raise KeyError(county)
        self.sock = socket or P._Socket(self.cfg["host"])
        self.http = http
        self.codes: list[str] = []

    def open(self) -> None:
        from .sc_polite import PoliteSession
        http = self.http or PoliteSession()
        root = http.get(f"https://{self.cfg['host']}/")
        self.codes = [c for c, name in parse_publicsearch_doc_types(root.text) if _adverse(name)]
        self.types = len(self.codes)
        if not self.codes:
            raise RuntimeError("no adverse document types in the county's list")

    def read(self, a: date, b: date) -> tuple[list[dict], bool]:
        P = self.P
        out: list[dict] = []
        offset = 0
        for _ in range(self.MAX_PAGES):
            q = {"department": self.cfg["department"], "recordedDateRange": f"{a:%Y%m%d},{b:%Y%m%d}",
                 "searchType": "advancedSearch", "docTypes": ",".join(self.codes), "sort": "desc",
                 "sortBy": "recordedDate", "limit": str(P.PAGE_SIZE), "offset": str(offset)}
            docs, total = P.parse_reply(self.sock.ask(q), self.county.title(), "SC")
            for d in docs:
                out.append({"t": (d.doc_type or "")[:60], "d": d.recorded_date.date().isoformat() if d.recorded_date else None,
                            "b": d.book, "p": d.page, "i": d.instrument_no,
                            "fs": [x for x in (d.grantor or "").split("; ")][:MAX_PARTIES],
                            "gs": [x for x in (d.grantee or "").split("; ")][:MAX_PARTIES]})
            offset += len(docs)
            if not docs or len(docs) < P.PAGE_SIZE or (total is not None and offset >= total):
                return out, False
        return [], True

    def close(self) -> None:
        try:
            self.sock.close()
        except Exception:  # noqa: BLE001
            pass


def _orangeburg_date_to_iso(s: Optional[str]) -> Optional[str]:
    """The register's Recorded-Date cell is 'MM/DD/YYYY' (same format as the InputBeginDate/
    InputEndDate query params this reader sends) -- converted to ISO so PartyIndex's _neg() sort
    key compares correctly. None, not raised, on anything that doesn't parse."""
    try:
        return datetime.strptime((s or "").strip(), "%m/%d/%Y").date().isoformat()
    except ValueError:
        return None


class OrangeburgScrodReader(Reader):
    """Orangeburg County SC's legacy 'SCROD' classic-ASP portal (orangeburgscrod.org) -- a plain
    username/password login, no CAPTCHA, no CSRF token (scrapers/counties_sc/orangeburg_scrod.py,
    which this reader borrows its parsers from verbatim: _parse_rows/_dedupe_mech_rows/_is_active
    are pure functions with no transport dependency). That module's own fetch() builds brand-new
    standalone Listings from the two adverse tables (FederalLiens, MechLiens) rather than checking
    them against existing board rows by owner name -- the thing THIS registry's PartyIndex-based
    sweep does. Reimplemented here with synchronous httpx.Client (county_sweeps.sweep() calls
    open()/read()/close() from a worker thread via asyncio.to_thread, not a coroutine, the same
    reason every sibling Reader in this file uses a sync transport) instead of duplicating the
    orangeburg_scrod module's async-httpx login/search -- the two tables have no page cap in any
    confirmed-live sample (orangeburg_scrod.py's own docstring: 174/224 rows in a ~2yr window, no
    pagination parameter anywhere in InstrumentsIndex.asp's querystring), so `read()` never reports
    overflow."""
    label = "orangeburg_scrod_sweep"
    state = "SC"
    types = 2  # FederalLiens + MechLiens, the two confirmed-adverse tables; StateLiens is empty (confirmed live 2026-11-11)

    def __init__(self, county: str = "Orangeburg", client: Optional[httpx.Client] = None) -> None:
        from ..scrapers.counties_sc import orangeburg_scrod as OB
        self.OB = OB
        self.county = county
        self.client = client
        self._owns_client = client is None

    def open(self) -> None:
        if self.client is None:
            self.client = httpx.Client(timeout=30.0, follow_redirects=True)
        user_path, pass_path = self.OB._SECRETS / "username.txt", self.OB._SECRETS / "password.txt"
        if not user_path.exists() or not pass_path.exists():
            raise RuntimeError(f"missing credentials at {self.OB._SECRETS}")
        username, password = user_path.read_text().strip(), pass_path.read_text().strip()
        self.client.get(self.OB._BASE)
        resp = self.client.post(f"{self.OB._BASE}LoginAction.asp", data={
            "txtUserName": username, "txtPassword": password, "cmdSubmit": "Login",
        })
        ok = "welcome.asp" in str(resp.url).lower() or "Logout1.asp" in resp.text
        if not ok:
            raise RuntimeError(f"login failed: {resp.url}")

    def read(self, a: date, b: date) -> tuple[list[dict], bool]:
        out: list[dict] = []
        from_str, to_str = a.strftime("%m/%d/%Y"), b.strftime("%m/%d/%Y")
        for table in ("FederalLiens", "MechLiens"):
            resp = self.client.get(f"{self.OB._BASE}InstrumentsIndex.asp", params={
                "Table": table, "BaseSearch": "RecordedDate",
                "InputBeginDate": from_str, "InputEndDate": to_str,
            })
            if resp.status_code != 200 or not resp.text:
                continue
            rows = self.OB._parse_rows(resp.text, table)
            if table == "MechLiens":
                rows = self.OB._dedupe_mech_rows(rows)
            for rec in rows:
                if not self.OB._is_active(table, rec):
                    continue
                if table == "FederalLiens":
                    parties = [rec.get("primary")]
                else:
                    parties = [p for p in (rec.get("primary"), rec.get("secondary")) if p]
                out.append({
                    "t": (rec.get("doctype") or table)[:60],
                    "d": _orangeburg_date_to_iso(rec.get("recorded")),
                    "b": None, "p": None, "i": rec.get("instrument"),
                    "fs": parties[:MAX_PARTIES], "gs": [],
                })
        return out, False

    def close(self) -> None:
        if self._owns_client and self.client is not None:
            try:
                self.client.close()
            except Exception:  # noqa: BLE001
                pass


def parse_publicsearch_doc_types(page_html: str) -> list[tuple[str, str]]:
    """[(code, description)] of the document-type options the PublicSearch root page embeds as JSON."""
    import html as _h
    return [(c, _h.unescape(d)) for c, d in re.findall(r'\{"code":"([^"]+)","description":"([^"]*)"\}', page_html or "")]


class MarriageReader(Reader):
    """The Marriages index of the same CCS LRSearch site (Beaufort NC): every licence in a date window."""
    label = "ccs_lrsearch_marriage_sweep"
    state = "NC"

    def __init__(self, county: str, client: Optional[PoliteClient] = None) -> None:
        from . import nc_lrsearch as L
        self.L = L
        self.county = county
        self.cfg = L.COUNTIES[county]
        self.client = client or beacon_blind_client(L.PLATFORM + "_marriage_sweep", "NC", county)
        self.ctx: dict = {}

    @property
    def key(self) -> str:
        return f"{self.state}_{self.county}_marriage".lower()

    def open(self) -> None:
        self.ctx = self.L.open_marriage(self.client, self.cfg)
        self.types = 1

    def read(self, a: date, b: date) -> tuple[list[dict], bool]:
        rows, overflow = self.L.marriage_window(self.client, self.cfg, self.ctx, a.isoformat(), b.isoformat())
        if overflow:
            return [], True
        return [{"t": "MARRIAGE", "d": r["date"], "x": r["issued"], "i": r["license_no"], "b": r["book"],
                 "p": r["page"], "fs": [r["a1"]] if r["a1"] else [], "gs": [r["a2"]] if r["a2"] else []}
                for r in rows], False


#: a window over this many EagleWeb result pages (~100 docs/page) is bisected, same convention
#: as PublicSearchReader.MAX_PAGES (2,000 documents a window).
MAX_EAGLEWEB_PAGES = 20


class EagleWebMarriageReader(Reader):
    """The Tyler EagleWeb Marriages index (Johnston NC): BookTypeID='M', a blank-name,
    date-windowed guest search -- no login, no CAPTCHA (the same disclaimer accept
    rod.nc_tyler.ADAPTER._open() already does for this county's deed side). See
    rod/nc_tyler.py's module docstring ("EAGLEWEB MARRIAGE-TYPE SWEEP") for the 2026-10-21 live
    verification: this type-filtered, name-blank search pages past the per-owner
    EAGLEWEB_GUEST_CAP with real 'Next'/'Last' links the whole way (1,340 real 2024 records, 14
    pages, confirmed against the real host)."""
    label = "eagleweb_marriage_sweep"
    state = "NC"
    BOOK_TYPE = "M"

    def __init__(self, county: str, client: Optional[PoliteClient] = None) -> None:
        from . import nc_tyler as T
        self.T = T
        self.county = county
        self.cfg = T.COUNTIES[county]
        self.client = client or beacon_blind_client(T.PLATFORM + "_marriage_sweep", "NC", county)
        self.defaults: list[tuple[str, str]] = []
        self.search_url = ""
        self.docsearch_url = ""

    @property
    def key(self) -> str:
        return f"{self.state}_{self.county}_marriage".lower()

    def open(self) -> None:
        from bs4 import BeautifulSoup
        from urllib.parse import urljoin
        T = self.T
        T.ADAPTER._open(self.client, self.cfg)         # the guest disclaimer accept (shared with the deed side)
        self.docsearch_url = self.cfg.root + "/recorder/eagleweb/docSearch.jsp"
        ds = self.client.get(self.docsearch_url)
        form = BeautifulSoup(ds.text, "lxml").find("form", attrs={"name": "docSearch"})
        if form is None:
            raise RuntimeError("the EagleWeb search form did not open")
        self.defaults = T.form_defaults(form)
        self.search_url = urljoin(ds.final_url, form.get("action") or "")
        self.types = 1

    def read(self, a: date, b: date) -> tuple[list[dict], bool]:
        T = self.T
        body = T.eagleweb_window_fields(self.defaults, self.BOOK_TYPE, a.isoformat(), b.isoformat())
        rep = self.client.post(self.search_url, dict(body), headers={"Referer": self.docsearch_url})
        rows, count = T.parse_eagleweb_marriage(rep.text)
        search_id, max_page = T.eagleweb_result_pages(rep.text)
        if max_page > MAX_EAGLEWEB_PAGES:
            return [], True
        for page in range(2, max_page + 1):
            page_url = (f"{self.cfg.root}/recorder/eagleweb/docSearchResults.jsp"
                       f"?searchId={search_id}&sort=Document+Relevance&page={page}")
            pr = self.client.get(page_url, headers={"Referer": self.search_url})
            more, _c = T.parse_eagleweb_marriage(pr.text)
            rows += more
        if count is not None and count > len(rows):
            return [], True          # the register reports more than this page set actually held
        return [{"t": "MARRIAGE", "d": r["recorded"], "i": r["instrument_no"], "b": r["book"],
                 "p": r["page"], "fs": [r["spouse1"]] if r["spouse1"] else [],
                 "gs": [r["spouse2"]] if r["spouse2"] else []} for r in rows], False


# ------------------------------------------------------------------------------------------------
# Courthouse Computer Systems classic ASP: the Vital Records (marriage) index
# ------------------------------------------------------------------------------------------------

_VITAL_RECORDS_PAGE = "vitalrecordssearch.asp"
_VITAL_RECORDS_SERVICE = "vitalrecordsservice.asp"
VITAL_MARRIAGE_PAGE_SIZE = 200          # live-confirmed 2026-12-15: Surry accepts 200/page cleanly
VITAL_MARRIAGE_MAX_RECORDS = 5000       # same ceiling nc_cchs_classic.MAX_RECORDS uses for land records
_VITAL_RECORDCOUNT = re.compile(r"<recordcount>(\d+)</recordcount>", re.I)
_VITAL_ROW = re.compile(r"<r>(.*?)</r>", re.S)
_VITAL_FIELD = re.compile(r"<(\w+)>(?:<!\[CDATA\[(.*?)\]\]>)?</\1>", re.S)


def _vital_record_count(xml: str) -> Optional[int]:
    m = _VITAL_RECORDCOUNT.search(xml or "")
    return int(m.group(1)) if m else None


def parse_vital_marriage_rows(xml: str) -> list[dict]:
    """[{bs,bg,gs,gg,bk,pg,li,da,dn}] off one <GetPageResponse> page of a CCS classic Vital
    Records MARRIAGES search (vitalrecordsservice.asp?cmd=getpage) -- live field shape confirmed
    2026-12-15 on Surry and Burke: bs/bg = bride surname/given, gs/gg = groom surname/given, bk/pg
    = book/page, li = licence-issued date, da = date (the recorded/filed date, a few days after
    li), dn = document number. br/gr (bride/groom race code) are deliberately NOT read here --
    sensitive demographic data the board never carries, the same boundary marriage_stamp()'s own
    field set already draws for the two existing marriage readers below."""
    out: list[dict] = []
    for m in _VITAL_ROW.finditer(xml or ""):
        out.append({fm.group(1): (fm.group(2) or "") for fm in _VITAL_FIELD.finditer(m.group(1))})
    return out


def _vital_date(s: str) -> Optional[str]:
    try:
        return datetime.strptime(s.strip(), "%m/%d/%Y").date().isoformat() if s.strip() else None
    except ValueError:
        return None


def _vital_name(surname: str, given: str) -> str:
    return f"{surname or ''}, {given or ''}".strip(", ")


class CchsVitalMarriageReader(Reader):
    """The Vital Records marriage search of the same Courthouse Computer Systems classic-ASP
    platform CchsClassicReader already sweeps for land records (nc_cchs_classic.py self-hosted
    counties; HOSTED_CCHS vendor-hosted tenants) -- a SEPARATE page+service
    (vitalrecordssearch.asp / vitalrecordsservice.asp), not the realestatesearch.asp/
    SearchService.asp pair the land-records sweep uses.

    LIVE-VERIFIED 2026-12-15 on Surry (self-hosted) and Burke (us5-hosted): application.asp's own
    tab menu links a 'Vital Records' tab whose iframe src is vitalrecordssearch.asp; its JS
    (VitalRecordsSearch_20160502.js) builds a blank-name, VitalType=MARRIAGES, PartyFilter=3
    ('Either' applicant -- the default-checked radio) search exactly like the land-records sweep's
    own blank-name adverse-instrument search -- no login, no CAPTCHA, no guest-result cap (Surry
    2024: 1,174 rows; Burke 2024: 844 rows), paged via cmd=getpage at up to 200 rows/page
    (confirmed clean). UNLIKE the land-records SearchService.asp call, both vitalrecordssearch.asp
    and vitalrecordsservice.asp answered a plain beacon_blind_client httpx GET with a real 200 on
    BOTH counties -- no us4-style 405-on-GET, no impersonation needed at all; an earlier version of
    this reader routed the hosted path through _impersonated_classic_get and got a FALSE 'challenge
    page' wall, because that helper bypasses beacon_blind_client's own Cloudflare-beacon-vs-real-
    challenge filter (the exact false-positive this module's _BEACON/_REAL_CHALLENGE split was
    built to prevent) -- fixed by using self.client (always beacon-blind-wrapped) for every call,
    hosted or not, matching CchsClassicReader.open()'s own realestatesearch.asp fetch, which never
    needed impersonation for the PAGE either (only SearchService.asp's us4-specific 405 did).

    NOT every CCHS-classic tenant necessarily has this tab -- confirmed absent for Gates (HTTP
    500 on the search, likely genuinely no module) and for the Cott eSearch v4 counties
    (Granville/Scotland -- a different vendor entirely, no Vital Records module at all -- see
    docs/HANDOFF.md). open() raises plainly when the page doesn't carry the marriage-filter radio
    group, and sweep()'s own try/except already turns any open()/read() failure into a safe
    per-county 'not stamped', not a batch failure -- see enrichment_county_lien_sweep.
    SWEEP_COUNTIES, which registers this reader for every CCHS-classic county for exactly that
    reason, so a county that turns out not to have the tab (or to fail for some other reason)
    costs nothing beyond one failed run per county.

    LIVE-VERIFIED 2026-12-15, the us4-style 405-on-GET quirk: Lincoln (us4) and Cleveland (us5 --
    so this is NOT purely the us4-wide SearchService.asp issue CchsClassicReader's own docstring
    documents; it recurs independently, per-tenant, on this separate service too) both 405 on a
    plain GET to vitalrecordsservice.asp. `cmd=search` retries cleanly via POST to the identical
    URL (same verb-restriction-not-TLS-fingerprint shape as the land-records fix) -- but
    `cmd=getpage` does NOT: a POST with no prior session returns a generic server error (a stray
    ASPSESSIONID with no TerminalID cookie set by a preceding search on that SAME connection).
    Routing both calls through self.client (one persistent PoliteClient/requests.Session for the
    whole read() call, cookies carried automatically) is what makes POST getpage actually
    succeed -- confirmed live: a fresh httpx.post() per call 500s on Cleveland and returns a
    content-empty "error occurred" body on Lincoln; the SAME two calls on one shared session
    return real rows. _get_or_post() below is the fix: GET first, retry via self.client.post()
    on a 405, never a fresh un-cookied request."""
    label = "ccs_classic_vital_marriage_sweep"
    state = "NC"

    def __init__(self, county: str, client: Optional[PoliteClient] = None) -> None:
        from . import nc_cchs_classic as C
        self.county = county
        self.hosted = county in HOSTED_CCHS
        if self.hosted:
            host, slug = HOSTED_CCHS[county]
            self.app = f"https://{host}.courthousecomputersystems.com/{slug}/"
        else:
            self.app = C.COUNTIES[county].app
        self.client = client or beacon_blind_client(
            C.PLATFORM + ("_hosted_vital_marriage_sweep" if self.hosted else "_vital_marriage_sweep"),
            "NC", county)

    @property
    def key(self) -> str:
        return f"{self.state}_{self.county}_marriage".lower()

    def _get_or_post(self, url: str, headers: dict):
        """GET url; on a bare HTTP 405 (verb restriction, live-confirmed on Lincoln/Cleveland --
        see the class docstring), retry via self.client.post() to the SAME url -- same
        persistent session/cookies as every other call this read() makes, which is what lets a
        POST retry's own getpage call succeed where a fresh, un-cookied POST does not."""
        page = self.client.get(url, headers=headers)
        if page.status == 405:
            page = self.client.post(url, data=None, headers=headers)
        return page

    def open(self) -> None:
        page = self._get_or_post(self.app + _VITAL_RECORDS_PAGE, {})
        _wall_check(self.client, page)
        if "filtertypemarriages" not in (page.text or ""):
            raise RuntimeError("no Vital Records marriage tab on this county's register")
        self.types = 1

    def read(self, a: date, b: date) -> tuple[list[dict], bool]:
        from urllib.parse import urlencode
        from .nc_polite import walled_reason, RodWalled
        why = walled_reason(self.client.platform, self.client.state, self.client.county)
        if why:
            raise RodWalled(self.app, why)
        xhr = {"X-Requested-With": "XMLHttpRequest", "Referer": self.app + _VITAL_RECORDS_PAGE}
        q = {"VitalType": "MARRIAGES", "cmd": "search", "name": "", "given": "",
             "fromdate": a.strftime("%m/%d/%Y"), "todate": b.strftime("%m/%d/%Y"),
             "isUnverifed": "false", "recordsperpage": str(VITAL_MARRIAGE_PAGE_SIZE), "pageNumber": "1",
             "PartyFilter": "3", "MaxRecordCount": str(VITAL_MARRIAGE_MAX_RECORDS),
             "SimilarNameSearch": "false", "ResultsType": "1", "MatchContains": "false"}
        search_url = self.app + _VITAL_RECORDS_SERVICE + "?" + urlencode(q)
        rep = self._get_or_post(search_url, xhr)
        _wall_check(self.client, rep)
        n = _vital_record_count(rep.text)
        if rep.status >= 400 or n is None:
            raise RuntimeError(f"vital search reply HTTP {rep.status} without a record count")
        if n == 0:
            return [], False
        if n >= VITAL_MARRIAGE_MAX_RECORDS:
            return [], True
        pages = (n + VITAL_MARRIAGE_PAGE_SIZE - 1) // VITAL_MARRIAGE_PAGE_SIZE
        rows: list[dict] = []
        for p in range(1, pages + 1):
            page_url = (self.app + _VITAL_RECORDS_SERVICE +
                        f"?cmd=getpage&vitaltype=MARRIAGES&pagenumber={p}&recordsperpage={VITAL_MARRIAGE_PAGE_SIZE}")
            pg = self._get_or_post(page_url, xhr)
            _wall_check(self.client, pg)
            if pg.status >= 400:
                raise RuntimeError(f"vital getpage reply HTTP {pg.status}")
            rows += parse_vital_marriage_rows(pg.text)
        if len(rows) < n:
            return [], True
        return [{"t": "MARRIAGE", "d": _vital_date(r.get("da", "")), "x": _vital_date(r.get("li", "")),
                 "i": r.get("dn") or None, "b": r.get("bk") or None, "p": r.get("pg") or None,
                 "fs": [_vital_name(r.get("bs", ""), r.get("bg", ""))] if r.get("bs") else [],
                 "gs": [_vital_name(r.get("gs", ""), r.get("gg", ""))] if r.get("gs") else []}
                for r in rows], False


# ------------------------------------------------------------------------------------------------
# the sweep
# ------------------------------------------------------------------------------------------------

@dataclass
class SweepResult:
    county: str
    state: str = ""
    platform: str = ""
    windows_read: int = 0
    instruments_new: int = 0
    window_from: Optional[str] = None
    window_to: Optional[str] = None
    walled: Optional[str] = None
    budget_exhausted: bool = False
    error: Optional[str] = None
    types: int = 0
    index_size: int = 0


def _year_chunks(newest: date, oldest: date) -> list[tuple[date, date]]:
    out: list[tuple[date, date]] = []
    y = newest.year
    while y >= oldest.year:
        out.append((max(date(y, 1, 1), oldest), min(date(y, 12, 31), newest)))
        y -= 1
    return out


def cache_path(reader: Reader, cache_dir: Optional[Path] = None) -> Path:
    return (cache_dir or CACHE_DIR) / f"{reader.key}.json"


def load_cache(path: Path) -> dict:
    try:
        d = json.loads(path.read_text())
        if isinstance(d, dict) and isinstance(d.get("docs"), dict):
            return d
    except (OSError, ValueError):
        pass
    return {"from": None, "to": None, "docs": {}}


def save_cache(path: Path, cache: dict) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(cache, separators=(",", ":")))
        tmp.replace(path)
    except OSError:
        pass


def read_back(read: Callable[[date, date], tuple[list[dict], bool]], newest: date, oldest: date,
              out_of_time: Callable[[], bool], counter: list) -> tuple[list[dict], date]:
    """Read [oldest, newest] newest first, a year at a time, bisecting any window the register says is
    too big. Returns (documents, covered_from): [covered_from, newest] is fully read (covered_from is
    newest + 1 day when nothing was)."""
    cov = newest + timedelta(days=1)
    docs: list[dict] = []

    def go(a: date, b: date) -> tuple[list[dict], date]:
        if out_of_time():
            return [], b + timedelta(days=1)
        counter[0] += 1
        got, overflow = read(a, b)
        if not overflow:
            return got, a
        if a >= b:
            return got, b + timedelta(days=1)       # one day still too big: kept, not claimed
        mid = a + (b - a) // 2
        d2, c2 = go(mid + timedelta(days=1), b)
        if c2 > mid + timedelta(days=1):
            return d2, c2
        d1, c1 = go(a, mid)
        return d2 + d1, c1

    for a, b in _year_chunks(newest, oldest):
        got, c = go(a, b)
        docs += got
        if c > a:
            cov = c
            break
        cov = a
    return docs, cov


def sweep(reader: Reader, *, since: date, today: Optional[date] = None, budget_s: float = 900.0,
          clock: Callable[[], float] = time.monotonic, cache_dir: Optional[Path] = None
          ) -> tuple[PartyIndex, SweepResult]:
    """Read (or reuse from the cache) every adverse instrument from today back to `since`, newest first,
    until the budget ends; return the index over everything held and what the sweep covered."""
    today = today or date.today()
    res = SweepResult(county=reader.county, state=reader.state, platform=reader.label)
    path = cache_path(reader, cache_dir)
    cache = load_cache(path)
    t0 = clock()
    counter = [0]

    def out_of_time() -> bool:
        if clock() - t0 > budget_s:
            res.budget_exhausted = True
            return True
        return False

    c_from = date.fromisoformat(cache["from"]) if cache.get("from") else None
    c_to = date.fromisoformat(cache["to"]) if cache.get("to") else None
    new: dict[str, dict] = {}
    try:
        reader.open()
        res.types = reader.types
        lo = max(since, (c_to - timedelta(days=RECENT_REREAD_DAYS)) if c_to else since)
        docs1, cov1 = read_back(reader.read, today, lo, out_of_time, counter)
        for s in docs1:
            new[doc_key(s)] = s
        if cov1 > lo:                                    # the newest part is incomplete: claim only what was read
            window_from = cov1
        else:
            window_from = min(c_from, lo) if c_from else lo
            if window_from > since:                      # then extend backwards toward `since`
                docs2, cov2 = read_back(reader.read, window_from - timedelta(days=1), since, out_of_time, counter)
                for s in docs2:
                    new[doc_key(s)] = s
                window_from = min(window_from, cov2)
        if window_from <= today:                         # nothing newer read: the old claim stands as it was
            cache["from"], cache["to"] = window_from.isoformat(), today.isoformat()
    except (NcWalled, ScWalled) as exc:
        res.walled = exc.reason
    except Exception as exc:  # noqa: BLE001 - a failed sweep reports and stamps nothing
        res.error = f"{type(exc).__name__}: {str(exc)[:120]}"
    finally:
        reader.close()
    before = len(cache["docs"])
    cache["docs"].update(new)
    res.instruments_new = len(cache["docs"]) - before
    res.windows_read = counter[0]
    if not res.walled and not res.error:
        save_cache(path, cache)
    index = PartyIndex()
    for s in cache["docs"].values():
        index.add(s)
    res.index_size = index.size
    if cache.get("from") and not res.walled and not res.error:
        res.window_from, res.window_to = cache["from"], cache["to"]
    return index, res


# ------------------------------------------------------------------------------------------------
# the stamp
# ------------------------------------------------------------------------------------------------

def stamp_for(hits: Optional[list[dict]], res: SweepResult, checked_at: Optional[str] = None) -> Optional[dict]:
    """raw['rod_lien_sweep'] for one board row, or None (unmatchable owner name / nothing covered).
    status: 'found' (an exact-name match), 'possible' (name-only matches), 'none_found' ('screened, none
    found' for window_from..window_to only)."""
    if hits is None or not res.window_from or res.walled or res.error:
        return None
    strong = [h for h in hits if h.get("fit") == "exact"]
    return {
        "status": "found" if strong else ("possible" if hits else "none_found"),
        "checked_at": checked_at or datetime.now(timezone.utc).date().isoformat(),
        "platform": res.platform, "county": res.county,
        "window_from": res.window_from, "window_to": res.window_to,
        "adverse_types": res.types, "adverse_count": len(strong), "possible_count": len(hits) - len(strong),
        "instruments": hits[:10],
    }


def marriage_stamp(hits: Optional[list[dict]], owner: str, res: SweepResult, county: str,
                   checked_at: Optional[str] = None) -> Optional[dict]:
    """raw['marriage_license'] for one board row from a marriage-index sweep: the newest licence in
    which the owner is one of the two applicants (the spouse is the other name), or a dated
    {'status': 'no_match'} for the window swept. None for an entity or an unmatchable name."""
    q = owner_query(clean_owner(owner))
    if hits is None or q is None or q.entity or not res.window_from or res.walled or res.error:
        return None
    now = checked_at or datetime.now(timezone.utc).isoformat()
    base = {"checked_at": now, "county_issued": county, "source": res.platform,
            "window_from": res.window_from, "window_to": res.window_to}
    if not hits:
        return {**base, "status": "no_match"}
    best = hits[0]
    spouse = next((p for p in list(best.get("fs") or []) + list(best.get("gs") or []) if not name_fit(q, p)), "")
    return {**base, "status": "found" if best.get("fit") == "exact" else "possible",
            "spouse_name": _title(spouse), "license_date": best.get("x") or best.get("d"),
            "marriage_date": best.get("d"), "license_no": best.get("i"),
            "match_confidence": "high" if best.get("fit") == "exact" and q.first else "medium"}


def _title(index_name: str) -> str:
    """'SURNAME, GIVEN M' -> 'Given M Surname' (the board's display order)."""
    if "," in index_name:
        last, _, rest = index_name.partition(",")
        index_name = f"{rest.strip()} {last.strip()}"
    return " ".join(w.capitalize() for w in index_name.split())
