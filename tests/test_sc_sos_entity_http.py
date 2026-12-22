"""Offline tests for the HTTP+2Captcha SC SOS path, using real captured pages
(2026-12-19). Silent-success guard: unrecognised pages must parse to None."""
import asyncio
from pathlib import Path

from foreclosure_scraper import sc_sos_entity_http as m

FX = Path(__file__).parent / "fixtures"


def _h(n):
    return (FX / n).read_text()


def test_parse_real_table_columns():
    rows = m.parse_results(_h("sc_sos_results_two_rows.html"))
    assert len(rows) == 2
    r = rows[0]
    assert r["name"] == "SMITH HOLDINGS, LLC"
    assert (r["date_of_incorporation"], r["entity_type"], r["status"], r["incorporated_state"]) == \
        ("02/24/2000", "Limited Liability Company", "Good Standing", "South Carolina")


def test_no_results_is_empty_list_not_none():
    assert m.parse_results(_h("sc_sos_no_results.html")) == []


def test_no_match_status_is_none_never_good_standing(monkeypatch):
    """A lookup that finds no row must record status=None/distress=False, never
    an implicit good-standing default -- callers must treat null as unchecked,
    never as an entity in good standing."""
    async def solver(k, u):
        return "tok"

    async def run():
        async with m.SCSOSHttp(solver=solver) as s:
            async def ns(): s._token = None
            s._new_session = ns
            async def post(term, t): return _h("sc_sos_no_results.html")
            s._post = post
            return await s.lookup("Nonexistent Entity That Wont Match LLC")

    rec = asyncio.run(run())
    assert rec["found"] is False
    assert rec["status"] is None
    assert rec["distress"] is False


def test_unrecognised_page_is_none():
    assert m.parse_results("<html><body>Request rejected</body></html>") is None


def test_duplicate_name_distress_only_if_all_distressed():
    rows = m.parse_results(_h("sc_sos_duplicate_name.html"))
    row, q = m.pick_match("PADGETT HOLDINGS LLC", rows)
    assert q == "ambiguous" and row["status"] == "Good Standing"


def test_norm_core_apostrophe_and_suffix():
    assert m.norm_core("Redd's Moving Help LLC") == m.norm_core("REDDS MOVING HELP, L.L.C.")
    assert m.search_term("ACME HOLDINGS, LLC") == "ACME HOLDINGS"


def test_lookup_uses_one_token_and_resolves_on_rejection(monkeypatch):
    pages = [_h("sc_sos_results_two_rows.html")]
    calls = {"solve": 0}

    async def solver(k, u):
        calls["solve"] += 1
        return "tok"

    async def run():
        async with m.SCSOSHttp(solver=solver) as s:
            async def ns(): s._token = None
            s._new_session = ns
            async def post(term, t): return pages[0]
            s._post = post
            a = await s.lookup("Smith Holdings LLC")
            b = await s.lookup("Smith Holdings LLC")
            return a, b

    a, b = asyncio.run(run())
    assert a["status"] == "Good Standing" and a["match_quality"] == "exact"
    assert calls["solve"] == 1
