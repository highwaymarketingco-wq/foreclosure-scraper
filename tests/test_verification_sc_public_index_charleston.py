"""sc_public_index_charleston v1: no network; a ReplayFetcher serves canned
jcmsweb.charlestoncounty.org disclaimer/search-page/grid HTML, keyed by the literal GET url and
by form_key(url, body) for each POST -- the same way the production GET+POST(s) are
captured/replayed (tests/test_verification_tax_lien_watauga.py is the sibling pattern this
mirrors for an ASP.NET WebForms source).

Hand-written fixtures: every case number, name and date below is made up. The grid shape (10
headed columns, one row per party) follows the real Charleston SearchResults grid recorded in
scrapers/national/sc_public_index.py and proven against tests/test_sc_public_index_charleston_lanes.py.
"""
from __future__ import annotations

import asyncio
from datetime import date, timedelta

from foreclosure_scraper.scrapers.national import sc_public_index as mod
from foreclosure_scraper.verification.fetch import ReplayFetcher, form_key
from foreclosure_scraper.verification.registry import discover
from foreclosure_scraper.verification.verifiers import court_walls as cw
from foreclosure_scraper.verification.verifiers import sc_public_index_charleston as sc

TODAY = date(2026, 12, 3)
FILED = date(2026, 11, 20)
WIN_FROM = FILED - timedelta(days=sc.WINDOW_PAD_DAYS)
WIN_TO = min(FILED + timedelta(days=sc.WINDOW_PAD_DAYS), TODAY)

_COURT = "ctl00$ContentPlaceHolder1$DropDownListCourtType"
_CASE = "ctl00$ContentPlaceHolder1$DropDownListCaseTypes"
_DATE = "ctl00$ContentPlaceHolder1$DropDownListDateFilter"
_FROM = "ctl00$ContentPlaceHolder1$TextBoxDateFrom"
_TO = "ctl00$ContentPlaceHolder1$TextBoxDateTo"

_HEAD = ("<tr><th>Name</th><th>Party Type</th><th>Case Number</th><th>Filed Date</th>"
        "<th>Case Status</th><th>Disposition Date</th><th>Type</th><th>Subtype</th>"
        "<th>Judgment #</th><th>Court Agency</th></tr>")

DISCLAIMER_HTML = ('<html><body><input type="hidden" name="__VIEWSTATE" value="d1" />'
                   '<input type="button" id="ContentPlaceHolder1_ButtonAccept" /></body></html>')


def _onchange(field: str, wired: bool) -> str:
    return f" onchange=\"__doPostBack('{field}','')\"" if wired else ""


def _search_page(viewstate: str, court_pb: bool = False, case_pb: bool = False) -> str:
    return (
        "<html><body>"
        f'<input type="hidden" name="__VIEWSTATE" value="{viewstate}" />'
        f'<select name="{_COURT}"{_onchange(_COURT, court_pb)}>'
        '<option value=" ">All</option><option value="G">Circuit Court</option>'
        '<option value="L">Summary Court</option></select>'
        f'<select name="{_CASE}"{_onchange(_CASE, case_pb)}>'
        '<option value=" ">All</option><option value="CP  ">Common Pleas</option>'
        '<option value="GS  ">General Sessions</option></select>'
        f'<select name="{_DATE}"><option value="">Select</option>'
        '<option value="AF">Actions Filed</option><option value="CF">Case Filed</option>'
        '<option value="DI">Disposed</option></select>'
        f'<input name="{_FROM}" /><input name="{_TO}" />'
        "</body></html>"
    )


def _case_row(case_number: str, subtype: str, status: str = "Pending", disposed: str = "",
             judg: str = "") -> str:
    return (f'<tr class="standardRow"><td>Owner X</td><td>Defendant</td>'
            f'<td title="SAMPLE BANK NA VS Owner X, defendant, et al"><a>{case_number}</a></td>'
            f"<td>11/20/2026</td><td>{status}</td><td>{disposed}</td>"
            f"<td>Common Pleas</td><td>{subtype}</td><td>{judg}</td><td>Common Pleas</td></tr>")


def _grid(viewstate: str, *rows: str) -> str:
    return (f'<html><body><input type="hidden" name="__VIEWSTATE" value="{viewstate}" />'
            f'<table id="ContentPlaceHolder1_SearchResults">{_HEAD}{"".join(rows)}</table>'
            "</body></html>")


def _accept_body() -> dict:
    return {"__VIEWSTATE": "d1", "ctl00$ContentPlaceHolder1$ButtonAccept": "Accept"}


def _final_body(viewstate: str) -> dict:
    return {"__VIEWSTATE": viewstate, _COURT: "G", _CASE: "CP  ", _DATE: "CF",
           _FROM: WIN_FROM.strftime("%m/%d/%Y"), _TO: WIN_TO.strftime("%m/%d/%Y"),
           mod._LAST: "", **mod._SEARCH}


def serve(final_html_by_viewstate: dict, *, search_page: str = "sp1", court_pb: bool = False,
         case_pb: bool = False) -> ReplayFetcher:
    resp: dict = {
        mod.CHARLESTON_BASE: DISCLAIMER_HTML,
        form_key(mod.CHARLESTON_BASE, _accept_body()): _search_page(search_page, court_pb, case_pb),
    }
    for vs, html in final_html_by_viewstate.items():
        resp[form_key(mod.CHARLESTON_SEARCH, _final_body(vs))] = html
    return ReplayFetcher(resp)


def row(case_number: str = "2026CP1000301", lane: str = "foreclosure",
       subtype: str = "Foreclosure 420", status: str = "Pending", date_disposed: str = "",
       source: str | None = None, county: str = "Charleston", listing_type: str = "lis_pendens",
       date_filed: str = "11/20/2026") -> dict:
    d = {"state": "SC", "county": county, "case_number": case_number, "listing_type": listing_type,
        "source": source or (mod.JUDGMENT_LIEN_SOURCE if lane == "judgment"
                              else "national.sc_public_index"),
        "raw": {"sc_public_index": {
            "case_number": case_number, "date_filed": date_filed, "status": status,
            "date_disposed": date_disposed, "lane": lane, "subtype": subtype,
            "case_type": "Common Pleas", "court": "SC Common Pleas",
            "source": "publicindex.sccourts.org"}}}
    return d


def run(r: dict, f, today: date = TODAY):
    return asyncio.run(sc.verify(r, f, today=today))


# --------------------------------------------------------------------------------------------- #
# applies() / registration / scope
# --------------------------------------------------------------------------------------------- #

def test_applies_only_to_open_charleston_sc_public_index_rows_with_a_case_number():
    assert sc.applies(row())
    assert not sc.applies(row(county="Spartanburg"))             # walled: not this verifier's scope
    assert not sc.applies({**row(), "state": "NC"})
    assert not sc.applies({**row(), "source": "counties_sc.sc_public_index"})  # not Charleston's slug
    assert not sc.applies({**row(), "listing_type": "tax_lien"})
    no_case = row()
    no_case["case_number"] = ""
    assert not sc.applies(no_case)


def test_court_wall_still_covers_every_other_county_but_not_charleston():
    """The scope this verifier fills: card_of() excludes charleston (the 2026-12-03 fix this
    verifier closes the remaining gap for) and still covers every other SC county."""
    assert cw.card_of(row(county="Spartanburg", source="national.sc_public_index")) == "sc_publicindex"
    assert cw.card_of(row()) is None


def test_registers_via_auto_discovery_with_a_valid_contract():
    verifiers = discover()
    mine = next((v for v in verifiers if v.name == "sc_public_index_charleston"), None)
    assert mine is not None
    assert mine.signal == "sc_public_index_charleston"
    assert mine.identity == "case"
    assert mine.safe_applies(row())


def test_case_identity_scopes_by_case_never_shared_across_different_cases():
    a = sc.case_identity(row(case_number="2026CP1000301"))
    b = sc.case_identity(row(case_number="2026CP1000302"))
    assert a and b and a != b
    assert sc.case_identity(row(case_number="")) is None


def test_governs_for_reads_claim_kind_from_stored_evidence():
    assert sc.governs_for({"evidence": {"claim_kind": "judgment_lien"}}) == ("judgment_lien",)
    assert sc.governs_for({"evidence": {"claim_kind": "lis_pendens"}}) == ("lis_pendens",)
    assert sc.governs_for({"evidence": {}}) == ("lis_pendens",)


# --------------------------------------------------------------------------------------------- #
# verify() -- the live recheck's decision logic (reuses the scraper's own case_lead() rules)
# --------------------------------------------------------------------------------------------- #

def test_confirmed_when_the_live_case_is_still_an_open_foreclosure():
    f = serve({"sp1": _grid("g1", _case_row("2026CP1000301", "Foreclosure 420"))})
    res = run(row(case_number="2026CP1000301"), f)
    assert res.verdict == "confirmed" and res.verifier == "sc_public_index_charleston"
    assert res.evidence["lane"] == "foreclosure" and res.evidence["status_now"] == "Pending"
    assert res.evidence["claim_kind"] == "lis_pendens"


def test_stale_when_the_live_case_was_dismissed():
    f = serve({"sp1": _grid("g1", _case_row("2026CP1000301", "Foreclosure 420",
                                            status="Dismissed", disposed="11/25/2026"))})
    res = run(row(case_number="2026CP1000301"), f)
    assert res.verdict == "stale" and res.evidence["reason"] == "no_longer_a_lead"


def test_foreclosure_judgment_entered_recently_is_still_confirmed_as_a_lead():
    disposed = (TODAY - timedelta(days=60)).strftime("%m/%d/%Y")
    f = serve({"sp1": _grid("g1", _case_row("2026CP1000301", "Foreclosure 420",
                                            status="Disposed", disposed=disposed))})
    res = run(row(case_number="2026CP1000301"), f)
    assert res.verdict == "confirmed" and res.evidence.get("foreclosure_judgment_entered") is True


def test_judgment_lane_confirmed_and_governs_judgment_lien():
    f = serve({"sp1": _grid("g1", _case_row("2026CP1000303", "Transcript Judgment 540",
                                            status="Judgment Entered", judg="2026JG1000099"))})
    r = row(case_number="2026CP1000303", lane="judgment", subtype="Transcript Judgment 540",
           listing_type="distressed")
    res = run(r, f)
    assert res.verdict == "confirmed" and res.evidence["claim_kind"] == "judgment_lien"
    assert sc.governs_for(res.to_dict()) == ("judgment_lien",)


def test_judgment_lane_stale_when_satisfied():
    f = serve({"sp1": _grid("g1", _case_row("2026CP1000304", "Confession of Judgment 570",
                                            status="Satisfied", disposed="11/26/2026"))})
    r = row(case_number="2026CP1000304", lane="judgment", listing_type="distressed")
    res = run(r, f)
    assert res.verdict == "stale" and res.evidence["claim_kind"] == "judgment_lien"


def test_case_not_found_in_window_is_unconfirmed_not_refuted():
    f = serve({"sp1": _grid("g1")})   # empty grid: no matching case
    res = run(row(case_number="2026CP1000301"), f)
    assert res.verdict == "unconfirmed" and res.evidence["reason"] == "case_not_in_window"


def test_a_capped_window_with_no_match_is_unconfirmed_never_guessed():
    rows_html = "".join(_case_row(f"2026CP1000{900 + i}", "Auto 210") for i in range(250))
    f = serve({"sp1": _grid("g1", rows_html)})
    res = run(row(case_number="2026CP1000301"), f)
    assert res.verdict == "unconfirmed" and res.evidence["reason"] == "window_capped"
    assert res.evidence["grid_rows"] == 250


def test_no_case_number_is_unconfirmed():
    r = row()
    r["case_number"] = ""
    res = run(r, ReplayFetcher({}))
    assert res.verdict == "unconfirmed" and res.evidence["reason"] == "no_case_number"


def test_no_filed_date_is_unconfirmed():
    res = run(row(date_filed=""), ReplayFetcher({}))
    assert res.verdict == "unconfirmed" and res.evidence["reason"] == "no_filed_date"


def test_a_fetch_error_on_the_disclaimer_get_is_unconfirmed_not_a_crash():
    res = run(row(), ReplayFetcher({}))   # no recorded GET -> LookupError inside form_session
    assert res.verdict == "unconfirmed" and res.evidence["reason"] == "fetch_failed"


def test_a_non_200_on_the_disclaimer_get_is_unconfirmed():
    f = ReplayFetcher({mod.CHARLESTON_BASE: {"status": 503, "url": mod.CHARLESTON_BASE,
                                             "text": "busy"}})
    res = run(row(), f)
    assert res.verdict == "unconfirmed" and res.evidence["reason"] == "fetch_failed"
    assert "503" in res.evidence["detail"]


def test_the_postback_cascade_is_followed_when_the_live_page_wires_one():
    """Court Type's select wires a postback; the court-postback response carries a FRESH
    VIEWSTATE that the final search must post back (not the original page's stale one) --
    proves the cascade in sc.verify() actually re-reads tokens from each hop, not just the
    first page, mirroring the scraper's own _date_window_search() cascade."""
    f = serve({"sp2": _grid("g1", _case_row("2026CP1000301", "Foreclosure 420"))},
              search_page="sp1", court_pb=True, case_pb=False)
    f.responses[form_key(mod.CHARLESTON_SEARCH,
                         {"__VIEWSTATE": "sp1", _COURT: "G",
                          "__EVENTTARGET": _COURT, "__EVENTARGUMENT": ""})] = _search_page("sp2")
    res = run(row(case_number="2026CP1000301"), f)
    assert res.verdict == "confirmed"
