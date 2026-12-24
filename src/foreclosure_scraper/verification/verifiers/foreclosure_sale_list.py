"""foreclosure_sale_list, NC + SC: is the sale the row was built from still on the trustee's (or
tax-foreclosure attorney's) own public sale list, for this property, or did the firm take it off
before the sale date (cancelled, reinstated, postponed off the calendar)?

THE CLAIMS. Law-firm scrapers turn each firm's public sale calendar into a foreclosure_sale (or a
tax-foreclosure tax_sale) lead with the court case number, the sale date and the address. The row
is carried after the firm drops the sale, so a cancelled sale keeps scoring until its date passes.
Measured on the 2026-10-08 pre_publish checkpoint sample (30 NC + 30 SC foreclosure_sale rows, 30
NC tax_sale rows): every row of a firm this module reads was still listed with the same date but
one (a Shapiro & Ingle sale set for 2026-11-17, gone from the firm's list on 2026-10-08).

THE SOURCES (each the firm's own public page, read the way the production scraper reads it, with
the scraper's own parser; one list per firm per sweep process, cached):
    law_firms.hutchens              sales.hutchenslawfirm.com NC / SC sales lists (one page each,
                                    "page 1 of 1"; the plain GET only, never the scraper's browser
                                    fallback)
    law_firms.shapiro_ingle_powerbi the firm's public Power BI report (JSON querydata)
    law_firms.bell_carrington       the firm's published Google Sheet (CSV)
    law_firms.rogers_townsend       the firm's SC listings PDF
    law_firms.kania                 the tax-foreclosure listings JSON (also national.nc_upset_bids
                                    rows whose source_url is that page)
    counties_sc.terry_howe_flc      Terry Howe & Associates' free unauthenticated WordPress REST
                                    catalog (terryhowe.com/wp-json/wp/v2/auctions), the SC
                                    Forfeited Land Commission auctioneer for Chester, Fairfield,
                                    Laurens and Spartanburg today -- the producer's own `.fetch()`,
                                    re-used directly, no new parsing code. Added round 78
                                    (2026-11-20): a genuine "verifier narrower than producer" gap
                                    -- the module is live, wired in main.py's DATELESS_OK_SOURCES,
                                    and gap_matrix.py's own fresh run that day carried Chester (28
                                    rows) and Fairfield (7) as `built-not-verified` before this
                                    entry existed, with nothing in this file or elsewhere ever
                                    having recognized the source. Live-checked 2026-11-20: of its
                                    54 current board rows, 30 carry a usable house-numbered street
                                    address (e.g. "817 Saxon Ave") this file's existing address
                                    match already handles with zero new matching code; the other
                                    24 are "Off <street>" locator parcels or bundle rows with
                                    neither a case number nor a numbered address and correctly
                                    stay out of `applies()`'s scope, same as every other firm here.
    law_firms.brock_scott           brockandscott.com/foreclosure-sales, one state at a time
                                    (?_sft_foreclosure_state=nc|sc, /page/N/), plain GET only.
                                    Added 2026-12-24: the site answered a plain client with the
                                    full table again (it refused one in 11/2026). Never the
                                    scraper's browser fallback: any refusal or short page makes
                                    the whole list unreadable. Every page must be read and the
                                    row count must reach the site's own "of N foreclosure sales"
                                    total, so a partial list can never call a sale removed.
NOT read (walls, recorded in docs/walls_register.json): Zacchaeus (its grid needs a browser), the
ncnotices.com / scpublicnotices.com notice bodies (cards nc_notice_body, sc_notice_body), and the
special-proceeding file itself in NC eCourts (card nc_sp: hearing, sale, report of sale, upset
bids). Aggregators (foreclosure.com, Zillow, Realtor) are not a primary source. counties_sc.sc_flc
(the statewide SC FLC doc scraper, Anderson's own producer) is NOT added here even though it is
the same claim shape: its `.fetch()` is a multi-page OCR run against a shared, quota-limited OCR
pool (600s timeout) and re-running it from inside a verification sweep risks starving that pool
for the production scrape -- a bigger, riskier lift than reusing a single free JSON endpoint,
not this round's fix.

MATCHING. By the court case number (letters and digits only), else, for a row with no case number,
by a house-numbered address that core.address_relation calls a match, in the same county.

VERDICTS (core.py's meanings):
  confirmed    the case is on the firm's list today. Evidence: the sale date now (a postponed sale
               shows its new date), the row's date, the bid text when the list carries one.
  stale        the case is NOT on a healthy list (at least MIN_LIST_ROWS rows parsed) and the
               row's sale date is today or later: the firm took it off before the sale
               (removed_before_sale). The sale is not going ahead as the row says.
  refuted      the case is on the list but for another property: the row has a numbered address
               and the firm's address for that case is a different house (case_address_conflict).
  unconfirmed  not listed and the sale date has passed (sale_held_or_cancelled: the list cannot
               tell a held sale from a cancelled one; the scorer's own date rule ends a passed
               sale), not listed with no sale date on the row, an unreadable or empty list
               (list_unreadable / list_empty, retried in 6 hours).

GOVERNS (per record): a foreclosure claim ("foreclosure_sale", "upset_bid", "court_sale"), a tax
foreclosure claim ("tax_sale", "upset_bid"). A sale taken off the calendar opens no upset-bid
window either.

PRIVACY: evidence holds the firm, the case number, dates, the match basis and the address
relation category; never a name. ROW_SUMMARY_EXCLUDE drops owner_name.
"""
from __future__ import annotations

import asyncio
import re
from datetime import date, datetime
from typing import Any, Awaitable, Callable, Optional

from ..core import VerificationResult, address_relation, case_id, result

SIGNAL = "foreclosure_sale_list"
VERSION = "v1"
TTL_DAYS = 7           # firms re-post their calendars weekly; a sale moves within days
RETRY_DAYS = 2
SOURCE = "trustee / tax-foreclosure attorney public sale lists"
GOVERNS = ("foreclosure_sale", "upset_bid", "court_sale", "tax_sale")
ROW_SUMMARY_EXCLUDE = ("owner_name",)
IDENTITY = "case"
TRANSIENT_REASONS = ("list_unreadable", "list_empty", "list_loading")
MIN_LIST_ROWS = 5

KANIA_PAGE = "kanialawfirm.com/tax-foreclosures"
#: board source slug -> (list key, claim kind)
FIRMS: dict[str, tuple[str, str]] = {
    "law_firms.hutchens": ("hutchens_{st}", "foreclosure"),
    "law_firms.shapiro_ingle_powerbi": ("shapiro", "foreclosure"),
    "law_firms.bell_carrington": ("bell_carrington", "foreclosure"),
    "law_firms.rogers_townsend": ("rogers_townsend", "foreclosure"),
    "law_firms.brock_scott": ("brock_scott_{st}", "foreclosure"),
    "law_firms.kania": ("kania", "tax"),
    "counties_sc.terry_howe_flc": ("terry_howe_flc", "tax"),
}

#: firm keys whose OWN catalog never carries a case/docket number (an FLC auction has no court
#: case) -- a row's board-level case_number for one of these is cross-source enrichment noise
#: (e.g. a dedupe fingerprint like "trulia-11805212_ZPID", live-confirmed on real Spartanburg
#: counties_sc.terry_howe_flc board rows 2026-11-20), never this firm's own identifier, so find()
#: below must not let it block its address fallback the way a REAL non-matching case number
#: correctly would for every other firm here.
NO_CASE_FIRMS = frozenset({"terry_howe_flc"})
_NAME = __name__.rsplit(".", 1)[-1]

#: list key -> async () -> list of Listing (the firm's current list); tests replace entries
PROVIDERS: dict[str, Callable[[], Awaitable[list]]] = {}
_LISTS: dict[str, Any] = {}
#: list key -> (event loop, task reading the list). ONE READ PER RUN (2026-12-24): a list is read
#: in its own task, not inside the row that first asks for it. The sweep gives a row 120 s; the
#: Brock & Scott NC list is about 13 pages 8 s apart, so the read was cancelled with the row,
#: nothing was cached, and every later row started the 13 pages again.
_READS: dict[str, tuple] = {}
#: how long one row waits for a list still being read before answering list_loading (transient:
#: the sweep asks the row again after its main pass). Below the sweep's per-row timeout.
LIST_WAIT_S = 90.0


def reset_caches() -> None:
    _LISTS.clear()
    for _loop, task in _READS.values():
        if not task.done():
            try:
                task.cancel()
            except RuntimeError:        # its loop is closed
                pass
    _READS.clear()


async def _hutchens(state: str) -> list:
    from ...http_client import get_text
    from ...scrapers.law_firms import hutchens as h
    url = {s: u for u, s in h.URLS}[state]
    html = await get_text(url, timeout=120.0)
    _, kept = h.Hutchens()._parse_grid(html or "", url, state)
    return list(kept)


async def _scraper_list(module: str, cls: str) -> list:
    import importlib
    m = importlib.import_module(f"...scrapers.law_firms.{module}", __package__)
    return list(await getattr(m, cls)().fetch())


async def _terry_howe_flc() -> list:
    """The same free WordPress REST catalog counties_sc.terry_howe_flc.TerryHoweFLC already
    fetches for production -- one call returns every SC county's current FLC auction, not a
    per-firm page the way the law_firms.* providers above are, so this lives in counties_sc, not
    law_firms (_scraper_list's import path is hardcoded to the latter)."""
    from ...scrapers.counties_sc.terry_howe_flc import TerryHoweFLC
    return list(await TerryHoweFLC().fetch())


#: seconds between two page reads of brockandscott.com. robots.txt asks for 1, but 2.5 drew an
#: HTTP 429 part way through the NC pages (2026-12-24)
BROCK_PAUSE_S = 8.0
_BROCK_TOTAL = re.compile(r"Showing\s+[\d,]+\s+of\s+([\d,]+)\s+foreclosure sales", re.I)


async def _plain_get(url: str) -> str:
    """One plain GET: no proxy, no impersonation, no browser. Any non-200 raises."""
    import httpx

    from ...http_client import DEFAULT_HEADERS
    async with httpx.AsyncClient(headers=DEFAULT_HEADERS, timeout=45.0, trust_env=False,
                                 follow_redirects=True) as c:
        r = await c.get(url)
    if r.status_code != 200:
        raise RuntimeError(f"HTTP {r.status_code}")
    return r.text


async def _brock_scott(state: str) -> list:
    """Every sale the firm lists for one state, or an exception: never a partial list."""
    from selectolax.parser import HTMLParser

    from ...scrapers.law_firms import brock_scott as b
    st = state.lower()
    out: list = []
    total = None
    for page in range(1, b.MAX_PAGES + 1):
        if page > 1:
            await asyncio.sleep(BROCK_PAUSE_S)
        url = b.BrockScott._page_url(st, page)
        try:
            html = await _plain_get(url)
        except Exception as exc:
            raise RuntimeError(f"page {page}, {len(out)} of {total} read: {exc}") from exc
        if total is None:
            m = _BROCK_TOTAL.search(re.sub(r"<[^>]+>", " ", html))
            if not m:
                raise RuntimeError("no sale total on page 1 (layout changed or blocked)")
            total = int(m.group(1).replace(",", ""))
        table = HTMLParser(html).css_first("table")
        rows = table.css("tbody tr") if table else []
        cols = b._table_header_indices(table) if table else {}
        parsed = [li for li in (b._parse_row(tr, cols, st, b.BrockScott.slug, url)
                                for tr in rows) if li is not None]
        if not parsed:
            raise RuntimeError(f"page {page} has no rows, {len(out)} of {total} read")
        if any(li.state != state for li in parsed):
            raise RuntimeError("state filter ignored")
        out.extend(parsed)
        if len(out) >= total:
            # the pages are read 8 s apart: a sale added or removed meanwhile shifts the rows,
            # one shows on two pages and another on none, and the count still reaches the total.
            # A row read twice therefore means the list is not whole.
            seen = {(ncase(li.case_number), _county(li.county), str(li.street_address or "").strip().lower(),
                     str(li.sale_date or "")) for li in out}
            if len(seen) != len(out):
                raise RuntimeError(f"{len(out) - len(seen)} of {len(out)} rows read twice "
                                   f"(the list moved while it was read)")
            return out
    raise RuntimeError(f"page cap reached, {len(out)} of {total} read")


def _default_providers() -> dict:
    return {
        "hutchens_NC": lambda: _hutchens("NC"),
        "hutchens_SC": lambda: _hutchens("SC"),
        "shapiro": lambda: _scraper_list("shapiro_ingle_powerbi", "ShapiroInglePowerBI"),
        "bell_carrington": lambda: _scraper_list("bell_carrington", "BellCarrington"),
        "rogers_townsend": lambda: _scraper_list("rogers_townsend", "RogersTownsend"),
        "kania": lambda: _scraper_list("kania", "KaniaLawFirm"),
        "terry_howe_flc": _terry_howe_flc,
        "brock_scott_NC": lambda: _brock_scott("NC"),
        "brock_scott_SC": lambda: _brock_scott("SC"),
    }


def _get(row: Any, k: str) -> Any:
    return row.get(k) if isinstance(row, dict) else getattr(row, k, None)


def firm_of(row: Any) -> Optional[tuple[str, str]]:
    """(list key, claim kind) of the row's firm, or None."""
    src = str(_get(row, "source") or "")
    st = str(_get(row, "state") or "").strip().upper()
    if src == "national.nc_upset_bids" and KANIA_PAGE in str(_get(row, "source_url") or ""):
        return "kania", "tax"
    f = FIRMS.get(src)
    if not f:
        return None
    return f[0].format(st=st), f[1]


def _county(v: Any) -> str:
    return re.sub(r"\s+county$", "", str(v or "").strip().lower())


def ncase(v: Any) -> str:
    return re.sub(r"[^A-Z0-9]", "", str(v or "").upper())


def _numbered(addr: Any) -> bool:
    return bool(re.match(r"\s*\d+\s+\S", str(addr or "")))


def applies(row: dict) -> bool:
    if str(_get(row, "state") or "").strip().upper() not in ("NC", "SC"):
        return False
    f = firm_of(row)
    if f is None:
        return False
    return bool(ncase(_get(row, "case_number")) or _numbered(_get(row, "street_address")))


def case_identity(row: Any) -> Optional[str]:
    f = firm_of(row)
    if f is None:
        return None
    c = ncase(_get(row, "case_number"))
    if c:
        return case_id("fsale", f[0], c)
    a = str(_get(row, "street_address") or "")
    return case_id("fsale", f[0], str(_get(row, "county") or ""), a) if _numbered(a) else None


def _day(v: Any) -> Optional[date]:
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})", str(v or ""))
    return date(int(m.group(1)), int(m.group(2)), int(m.group(3))) if m else None


class ListLoading(Exception):
    """The firm's list is still being read; ask again later in this run."""


async def current_list(key: str, wait_s: Optional[float] = None) -> list:
    """The firm's list, read at most once per process whether the read succeeds or fails (a
    refusal such as HTTP 429 is remembered: no second request this run, and the sweep rests the
    verifier on the answers that follow). Raises ListLoading when the read is still going after
    wait_s; the read itself goes on."""
    if key in _LISTS:
        v = _LISTS[key]
        if isinstance(v, Exception):
            raise v
        return v
    loop = asyncio.get_running_loop()
    held = _READS.get(key)
    if held is None or held[0] is not loop:
        prov = PROVIDERS.get(key) or _default_providers().get(key)
        if prov is None:
            raise LookupError(f"no list provider for {key}")

        async def read() -> None:
            try:
                _LISTS[key] = list(await prov())
            except Exception as exc:  # noqa: BLE001 - remembered: one failure per firm per run
                _LISTS[key] = exc

        held = _READS[key] = (loop, loop.create_task(read()))
    # shield: a row that gives up (its own deadline, or wait_s) must not cancel the read
    done, _ = await asyncio.wait({held[1]}, timeout=LIST_WAIT_S if wait_s is None else wait_s)
    if not done:
        raise ListLoading(f"{key} is still being read")
    if key not in _LISTS:               # the read task itself was cancelled
        _READS.pop(key, None)
        raise ListLoading(f"{key}: the read was interrupted")
    v = _LISTS[key]
    if isinstance(v, Exception):
        raise v
    return v


def find(row: Any, listings: list) -> tuple[Optional[Any], str]:
    """The firm's listing of the row's sale. One case can list several parcels (a tax
    foreclosure of a person's lots, one row each): the listing of the case whose address is the
    row's own wins, then one with no conflicting address, then the first.

    A row whose firm is in NO_CASE_FIRMS always goes straight to the address path below: its
    board-level case_number (when it has one at all) is enrichment noise from a different
    source, never this firm's own docket -- matching it against a catalog that has no case
    numbers of its own would only ever miss, masking a real address match."""
    f = firm_of(row)
    c = "" if f and f[0] in NO_CASE_FIRMS else ncase(_get(row, "case_number"))
    if c:
        same = [li for li in listings if ncase(_get(li, "case_number")) == c]
        if not same:
            return None, ""
        # a special-proceeding number (26SP000123) is one county's: the same number in another
        # county is another sale. A listing or row with no county is not ruled out by it.
        co = _county(_get(row, "county"))
        here = [li for li in same if not co or not _county(_get(li, "county"))
                or _county(_get(li, "county")) == co]
        if not here:
            return None, "case_in_another_county"
        same = here
        a = _get(row, "street_address")
        rels = [address_relation(a, _get(li, "street_address")) for li in same]
        for want in ("match", "unknown"):
            for li, rel in zip(same, rels):
                if rel == want:
                    return li, "case_number"
        return same[0], "case_number"
    a = _get(row, "street_address")
    co = _county(_get(row, "county"))
    for li in listings:
        if _county(_get(li, "county")) == co and \
                address_relation(a, _get(li, "street_address")) == "match":
            return li, "address"
    return None, ""


def governs_for(record: dict) -> tuple[str, ...]:
    kind = ((record or {}).get("evidence") or {}).get("claim_kind")
    if kind == "tax":
        return ("tax_sale", "upset_bid")
    if kind == "foreclosure":
        return ("foreclosure_sale", "upset_bid", "court_sale")
    return GOVERNS


def _res(verdict: str, ev: dict) -> VerificationResult:
    return result(SIGNAL, verdict, ev, source=SOURCE, version=VERSION, verifier=_NAME)


async def verify(row: dict, client=None, *, today: Optional[date] = None) -> VerificationResult:
    today = today or datetime.utcnow().date()
    f = firm_of(row)
    if f is None:
        return _res("unconfirmed", {"reason": "no_firm"})
    key, kind = f
    sale_row = _day(_get(row, "sale_date"))
    ev: dict = {"firm": key, "claim_kind": kind, "case_number": _get(row, "case_number") or None,
                "sale_date_row": sale_row.isoformat() if sale_row else None}
    try:
        listings = await current_list(key)
    except ListLoading as exc:
        ev.update(reason="list_loading", detail=str(exc)[:120])
        return _res("unconfirmed", ev)
    except Exception as exc:  # noqa: BLE001
        ev.update(reason="list_unreadable", detail=f"{type(exc).__name__}: {str(exc)[:120]}")
        return _res("unconfirmed", ev)
    ev["list_rows"] = len(listings)
    if len(listings) < MIN_LIST_ROWS:
        ev["reason"] = "list_empty"
        return _res("unconfirmed", ev)
    li, basis = find(row, listings)
    if li is not None:
        sale_now = _day(_get(li, "sale_date"))
        rel = address_relation(_get(row, "street_address"), _get(li, "street_address"))
        ev.update(match_basis=basis, sale_date_now=sale_now.isoformat() if sale_now else None,
                  address_relation=rel)
        if basis == "case_number" and rel == "conflict" and _numbered(_get(row, "street_address")) \
                and _numbered(_get(li, "street_address")):
            ev["reason"] = "case_address_conflict"
            return _res("refuted", ev)
        ev["reason"] = "listed"
        if sale_row and sale_now and sale_now != sale_row:
            ev["reason"] = "listed_new_date"
        return _res("confirmed", ev)
    if basis == "case_in_another_county":
        # the number is listed, under another county: not proof this sale was taken down
        ev["reason"] = "case_listed_in_another_county"
        return _res("unconfirmed", ev)
    if sale_row is None:
        ev["reason"] = "not_listed_no_date"
        return _res("unconfirmed", ev)
    if sale_row >= today:
        ev["reason"] = "removed_before_sale"
        return _res("stale", ev)
    ev["reason"] = "sale_held_or_cancelled"
    return _res("unconfirmed", ev)
