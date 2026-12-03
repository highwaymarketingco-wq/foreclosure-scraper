"""sc_public_index_charleston v1: is this Charleston SC Public Index case still an open lead,
re-checked live against the SAME jcmsweb.charlestoncounty.org copy of the index
scrapers/national/sc_public_index.py already reads for Charleston?

WHY THIS EXISTS (2026-12-03). court_walls.py's SC_INDEX_SOURCES wall used to cover every
national.sc_public_index / counties_sc.sc_public_index* row, Charleston included -- wrong: commit
3e2797fa7f (same day) fixed card_of() to exclude county == "charleston" because, in its own words,
"Charleston's own copy of the index is open; no verifier reads it yet, so its rows carry no
label." This module is that verifier. Every OTHER SC county's copy of the same ASP.NET WebForms
software sits behind an F5 BIG-IP / Shape bot challenge (this file's own scraper's module
docstring, and counties_sc/sc_public_index.py's separately-measured F5/Shape "Client Challenge"
finding for its own 46-county sweep) -- those rows stay walled under card sc_publicindex exactly
as before. This verifier's applies() is scoped to county == "charleston" only, so it never
touches a row the wall still covers.

THE CLAIM. national.sc_public_index (and its judgment-lien sub-slug,
national.sc_public_index.judgment_lien) builds a lis_pendens / distressed row from one row of
Charleston's own SearchResults grid (scrapers/national/sc_public_index.py,
_parse_charleston_results): a case number, a lane (foreclosure, partition, quiet_title,
lis_pendens, judgment -- charleston_lane()), a status and a disposition date. The scraper's own
case_lead() rule decided the row was a lead (open, or a foreclosure whose judgment was entered
recently) at SCRAPE time; nothing re-reads the case's live status once the row is on the board.

THE SOURCE (open, no login, no CAPTCHA; the SAME curl-cffi disclaimer/search flow the scraper's
own _curl_search_county("charleston") uses, through the verification framework's own throttled
form_session() instead of a bare curl_cffi session -- reusing the scraper's hidden-field, date-
form and grid-parsing helpers rather than duplicating them):
    GET  https://jcmsweb.charlestoncounty.org/PublicIndex/            (disclaimer + hidden fields)
    POST https://jcmsweb.charlestoncounty.org/PublicIndex/            (accept -> search page, with
                                                                        the Case Filed date form)
    POST .../PISearch.aspx   (Court Type postback, only when the live page's own onchange wires
                              one -- _date_form()'s court_postback)
    POST .../PISearch.aspx   (Case Type postback, same condition -- case_postback)
    POST .../PISearch.aspx   (the real search: Case Filed date-filter narrowed to a window around
                              the row's OWN filed date, blank last name -- the form's own
                              documented empty-name, date-bounded browse,
                              scrapers/counties_sc/sc_public_index.py's module docstring: "a
                              designed feature of the public-records front end ... not a bypass")
A narrow window (WINDOW_PAD_DAYS) around the row's own date_filed keeps the answer to a handful
of cases, read by case number -- never a name-indexed sweep. It is also narrowed by the row's own
lane via _subtype_plan() when the live page offers one -- mirroring _date_window_search()'s own
"one lead subtype at a time" design. LIVE-MEASURED 2026-12-03 (read-only smoke test, 3 real board
rows): an UNFILTERED "All Common Pleas" search over a 7-day window (the first default tried, the
same width the scraper's own WINDOW_DAYS_ALL_CP uses) returned 390-494 cases, over the grid's
250-row cap, on every one of the 3 rows -- all legacy rows from before the lane-labelling feature
(2026-10-07), so stored lane/subtype/case_type were all None and the subtype narrowing above never
fires for them. A +-1 day (3-day-wide) window stayed under the cap (131-241 rows) on the same 3
rows live. WINDOW_PAD_DAYS defaults to 1 for that measured margin; env-tunable
(SC_PI_CHARLESTON_WINDOW_PAD_DAYS) if a later session measures it needs to move.

VERDICTS (core.py's meanings):
  confirmed    the case is in the window under the row's own case number, and the scraper's own
               case_lead() rule (reused, not re-derived) still calls it a lead from today's live
               status/disposition/lane.
  stale        the case is in the window under the row's own case number, but case_lead() no
               longer calls it a lead (dismissed, satisfied, vacated, a foreclosure's judgment now
               too old, a lien released -- the exact rules documented in
               scrapers/national/sc_public_index.py's case_lead()/case_is_open()).
  refuted      never: this verifier only re-reads the SAME case by its own number; it has no
               independent owner-of-record source to call a different property's case false.
  unconfirmed  the row has no case number, no parseable filed date, or a court/case-type/date
               field the live page no longer offers (layout changed); the case is not found in
               the window (an off-by-a-day filing date, a case the grid's 250-row cap pushed out
               -- never guessed either way); or the fetch itself failed. LIVE-MEASURED 2026-12-03:
               one of the 3 sampled legacy rows' own stored case number did not come back even
               from a direct last-name search of the live index at all (a nearby-but-different
               case number for the same surname did) -- a pre-existing board/scrape-era data
               quality question on some legacy rows, not a bug in this verifier's search logic;
               it correctly answers unconfirmed rather than guessing either way.
  wall         never: Charleston's copy is open (see WHY above).

GOVERNS: a judgment-lane row's claim is `judgment_lien` (the source itself carries the
.judgment_lien suffix); every other kept lane's claim is `lis_pendens`. governs_for() reads which
from the stored evidence's claim_kind so a ledger rewrite is never needed if that changes.

PRIVACY (the ledger is pushed to a PUBLIC repo): evidence holds the case number, lane, status and
dates only -- never a party name. ROW_SUMMARY_EXCLUDE drops owner_name, the same precedent
court_walls.py already sets for this exact source.
"""
from __future__ import annotations

import os
from datetime import date, timedelta
from typing import Any, Optional

from selectolax.parser import HTMLParser

from ..core import VerificationResult, case_id, result
from ...scrapers.national import sc_public_index as mod

SIGNAL = "sc_public_index_charleston"
VERSION = "v1"
TTL_DAYS = 14          # a case's status/disposition can change any week; same cadence as nc_ecourts_case
RETRY_DAYS = 3
SOURCE = "jcmsweb.charlestoncounty.org (Charleston's own copy of the SC Public Index, open)"
GOVERNS = ("lis_pendens", "judgment_lien")
ROW_SUMMARY_EXCLUDE = ("owner_name",)
IDENTITY = "case"
TRANSIENT_REASONS = ("fetch_failed",)

#: this verifier's own claim sources -- court_walls.SC_INDEX_SOURCES scoped to the two slugs
#: Charleston's lanes can actually produce (never counties_sc.sc_public_index*: that scraper
#: never queries Charleston -- see its own COUNTIES/module docstring).
SOURCES = frozenset({"national.sc_public_index", mod.JUDGMENT_LIEN_SOURCE})
#: +-days around the row's own date_filed. LIVE-MEASURED 2026-12-03 (module docstring): a +-3 day
#: pad (7-day window, matching the scraper's own WINDOW_DAYS_ALL_CP) hit the grid's 250-row cap on
#: every one of 3 real, unlabeled legacy rows (390-494 rows); +-1 day stayed under it (131-241).
WINDOW_PAD_DAYS = int(os.environ.get("SC_PI_CHARLESTON_WINDOW_PAD_DAYS", "1"))

_NAME = __name__.rsplit(".", 1)[-1]


def _get(row: Any, k: str) -> Any:
    return row.get(k) if isinstance(row, dict) else getattr(row, k, None)


def _val(v: Any) -> Any:
    return getattr(v, "value", v)


def _block(row: Any) -> dict:
    raw = _get(row, "raw")
    raw = raw if isinstance(raw, dict) else {}
    blk = raw.get("sc_public_index")
    return blk if isinstance(blk, dict) else {}


def applies(row: Any) -> bool:
    if str(_get(row, "state") or "").strip().upper() != "SC":
        return False
    if str(_get(row, "source") or "") not in SOURCES:
        return False
    if str(_get(row, "county") or "").strip().lower() != "charleston":
        return False
    lt = str(_val(_get(row, "listing_type")) or "")
    if lt not in ("lis_pendens", "distressed"):
        return False
    return bool(str(_get(row, "case_number") or "").strip())


def case_identity(row: Any) -> Optional[str]:
    """Case-scoped (IDENTITY = "case"): two Charleston cases resolved to the same downstream
    parcel (the scraper's own docstring: these rows are name-indexed, "the owner->property
    resolver / GIS backfill attaches the parcel downstream") must never share one verdict --
    same risk nc_ecourts_case.py's case_identity() fixed for NC's judgment search."""
    case_number = str(_get(row, "case_number") or "").strip()
    county = str(_get(row, "county") or "").strip().lower()
    if not case_number or not county:
        return None
    return case_id("sc_pi", "SC", county, case_number)


def governs_for(record: dict) -> tuple:
    kind = ((record or {}).get("evidence") or {}).get("claim_kind")
    return ("judgment_lien",) if kind == "judgment_lien" else ("lis_pendens",)


def _res(verdict: str, ev: dict) -> VerificationResult:
    return result(SIGNAL, verdict, ev, source=SOURCE, version=VERSION, verifier=_NAME)


async def _advance(s: Any, url: str, data: dict) -> Any:
    """One POST; returns the FormResponse. The caller checks .status itself (never raises on an
    HTTP status -- form_session's own contract)."""
    return await s.post_form(url, data)


async def verify(row: Any, client: Any, *, today: Optional[date] = None) -> VerificationResult:
    today = today or date.today()
    case_number = str(_get(row, "case_number") or "").strip()
    blk = _block(row)
    claim_kind = "judgment_lien" if str(_get(row, "source") or "") == mod.JUDGMENT_LIEN_SOURCE \
        else "lis_pendens"
    ev: dict = {"case_number": case_number or None, "claim_kind": claim_kind,
               "lane_was": blk.get("lane") or None, "status_was": blk.get("status") or None}
    if not case_number:
        ev["reason"] = "no_case_number"
        return _res("unconfirmed", ev)
    filed = mod._mdy(blk.get("date_filed"))
    if filed is None:
        ev["reason"] = "no_filed_date"
        return _res("unconfirmed", ev)
    win_from = filed - timedelta(days=WINDOW_PAD_DAYS)
    win_to = min(filed + timedelta(days=WINDOW_PAD_DAYS), today)
    ev["window"] = [win_from.isoformat(), win_to.isoformat()]

    try:
        async with client.form_session() as s:
            g = await s.get(mod.CHARLESTON_BASE)
            if g.status != 200:
                ev.update(reason="fetch_failed", detail=f"http {g.status} on disclaimer GET")
                return _res("unconfirmed", ev)
            hidden = mod._get_hidden_fields(g.text)
            hidden["ctl00$ContentPlaceHolder1$ButtonAccept"] = "Accept"
            p = await _advance(s, mod.CHARLESTON_BASE, hidden)
            if p.status != 200:
                ev.update(reason="fetch_failed", detail=f"http {p.status} on disclaimer accept")
                return _res("unconfirmed", ev)

            form = mod._date_form(p.text)
            if not form:
                ev["reason"] = "no_date_filter"
                return _res("unconfirmed", ev)

            page_html = p.text
            base: dict = {}
            if form.get("court") and form.get("court_value") is not None:
                base[form["court"]] = form["court_value"]
                if form.get("court_postback"):
                    r = await _advance(s, mod.CHARLESTON_SEARCH,
                                       {**mod._get_hidden_fields(page_html), **base,
                                        "__EVENTTARGET": form["court"], "__EVENTARGUMENT": ""})
                    if r.status != 200:
                        ev.update(reason="fetch_failed", detail=f"http {r.status} on court postback")
                        return _res("unconfirmed", ev)
                    page_html = r.text

            case_sel = mod._select(HTMLParser(page_html), "DropDownListCaseTypes")
            case_name = case_sel.attributes.get("name") if case_sel is not None else form.get("case")
            case_value = mod._pick(mod._options(case_sel) or form.get("case_options") or [],
                                   "common pleas")
            if case_name and case_value is not None:
                base[case_name] = case_value
                if mod._postback(case_sel) or form.get("case_postback"):
                    r = await _advance(s, mod.CHARLESTON_SEARCH,
                                       {**mod._get_hidden_fields(page_html), **base,
                                        "__EVENTTARGET": case_name, "__EVENTARGUMENT": ""})
                    if r.status != 200:
                        ev.update(reason="fetch_failed", detail=f"http {r.status} on case postback")
                        return _res("unconfirmed", ev)
                    page_html = r.text

            # Narrow to the row's OWN lane's subtype (MEASURED live 2026-12-03: Charleston's
            # real "All Common Pleas" daily volume runs 390-494 cases in a 7-day window, well
            # over the 250-row grid cap -- every one of a 3-row live smoke sample came back
            # window_capped before this filter was added. One subtype's share is the volume the
            # scraper's own WINDOW_DAYS (30-day default) is calibrated against, comfortably
            # under the cap at this verifier's much narrower +-WINDOW_PAD_DAYS. No postback of
            # its own (mirrors _date_window_search()'s query(): the subtype value rides along in
            # the final search POST). Skipped (falls back to the wider, uncapped search) only
            # when the page never offers a subtype select, or the row's own lane names none of
            # its options -- never a reason to fail the check.
            sub_name, plan = mod._subtype_plan(page_html)
            stored_lane = blk.get("lane") or ""
            sub_value = next((v for v, _, lane in plan if lane == stored_lane), None) if sub_name else None
            if sub_name and sub_value is not None:
                base[sub_name] = sub_value
                ev["subtype_filtered"] = True

            query = {**mod._get_hidden_fields(page_html), **base,
                    form["date_filter"]: form["filed"],
                    form["from"]: win_from.strftime("%m/%d/%Y"),
                    form["to"]: win_to.strftime("%m/%d/%Y"),
                    mod._LAST: "", **mod._SEARCH}
            r = await _advance(s, mod.CHARLESTON_SEARCH, query)
            if r.status != 200:
                ev.update(reason="fetch_failed", detail=f"http {r.status} on search")
                return _res("unconfirmed", ev)
    except Exception as exc:  # noqa: BLE001 - any transport failure is a fetch failure
        ev.update(reason="fetch_failed", detail=f"{type(exc).__name__}: {str(exc)[:160]}")
        return _res("unconfirmed", ev)

    n_rows = mod._grid_rows(r.text)
    capped = n_rows >= mod.GRID_CAP_ROWS
    rows = mod._dedupe_prefer_defendant(mod._parse_charleston_results(r.text))
    target = next((rr for rr in rows
                  if str(rr.get("case_number") or "").strip().upper() == case_number.upper()), None)
    if target is None:
        ev["grid_rows"] = n_rows
        ev["reason"] = "window_capped" if capped else "case_not_in_window"
        return _res("unconfirmed", ev)

    live_rec = {"status": target.get("status") or "", "date_disposed": target.get("date_disposed") or "",
               "lane": target.get("lane") or blk.get("lane") or ""}
    is_lead, judgment_entered = mod.case_lead(live_rec, today)
    ev.update(lane=live_rec["lane"] or None, status_now=live_rec["status"] or None,
             date_disposed_now=live_rec["date_disposed"] or None)
    if is_lead:
        if judgment_entered:
            ev["foreclosure_judgment_entered"] = True
        return _res("confirmed", ev)
    ev["reason"] = "no_longer_a_lead"
    return _res("stale", ev)
