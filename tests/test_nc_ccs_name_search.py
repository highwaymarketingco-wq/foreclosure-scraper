"""nc_ccs_name_search.py's search_by_name() adapter (2026-12-16): the Gates-only,
plain-httpx per-lead ROD lookup wired into rod/enrich.py's VENDORS dict. On a hand-built
DevExpress grid reply (made-up names/dates/book/page; no fetched content) -- covers the
row parse into RodDoc, the county scope guard (Gates only, Caldwell/Franklin/Hertford
excluded without ever touching the network since those need the Cloudflare-solve path
this fix deliberately does not build), and the rod/enrich.py VENDORS wiring itself."""
from __future__ import annotations

import asyncio

import httpx
import pytest

from foreclosure_scraper.scrapers.counties_nc import nc_ccs_name_search as ncs


def _row(grantor, grantee, kind, date, book, page, docno, description=""):
    def cell(name, text):
        return f'<td class="dxgvDataRow_Cell_{name} dxgv">{text}</td>'
    return (
        '<tr id="gridTrad_DXDataRow0" class="dxgvDataRow">'
        + cell("grantor", grantor) + cell("grantee", grantee) + cell("kind", kind)
        + cell("date", date) + cell("book", book) + cell("page", page)
        + cell("docno", docno) + cell("description", description)
        + "</tr>"
    )


GRID_TWO_ROWS = (
    "<html><body><table>"
    + _row("SMITH, JOHN", "EXAMPLE BANK", "D/T", "03/01/2020", "640", "88", "2020000100",
           "LOT 7 EXAMPLE ACRES")
    + _row("EXAMPLE BANK", "SMITH, JOHN", "SATIS", "01/15/2024", "700", "40", "2024000300")
    + "</table></body></html>"
)


def _install_mock(monkeypatch, handler):
    """Make nc_ccs_name_search's internal httpx.AsyncClient(...) construction return a
    MockTransport-backed client instead of hitting the network -- same pattern already
    used in test_liensnc_incremental.py, adapted since search_by_name() builds its own
    client inline rather than taking one as a parameter."""
    real_async_client = httpx.AsyncClient

    def fake_async_client(*args, **kwargs):
        kwargs.pop("timeout", None)
        return real_async_client(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(ncs.httpx, "AsyncClient", fake_async_client)


def test_gates_name_search_counties_is_scoped_to_gates_only():
    assert ncs.GATES_NAME_SEARCH_COUNTIES == {("NC", "Gates")}
    for blocked in ("Caldwell", "Franklin", "Hertford"):
        assert ("NC", blocked) not in ncs.GATES_NAME_SEARCH_COUNTIES


def test_search_by_name_returns_parsed_rod_docs_for_gates(monkeypatch):
    seen_paths = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen_paths.append(req.url.path)
        if req.method == "POST":
            return httpx.Response(200, text=GRID_TWO_ROWS)
        return httpx.Response(200, text="<html>ok</html>")

    _install_mock(monkeypatch, handler)

    docs = asyncio.run(ncs.search_by_name("NC", "Gates", "SMITH", max_docs=10))

    assert len(docs) == 2
    dt, satis = docs
    assert dt.doc_type and dt.grantor == "SMITH, JOHN" and dt.grantee == "EXAMPLE BANK"
    assert dt.book == "640" and dt.page == "88" and dt.instrument_no == "2020000100"
    assert dt.recorded_date is not None and dt.recorded_date.year == 2020
    assert dt.notes == "LOT 7 EXAMPLE ACRES"
    assert satis.grantor == "EXAMPLE BANK" and satis.grantee == "SMITH, JOHN"
    # Unfiltered: a SATIS row has no distress keyword and would be dropped by the
    # sweep scraper's own distress_only=True default -- search_by_name() must not
    # drop it, since a per-lead lien-priority lookup needs every recorded document.
    assert any(d.instrument_no == "2024000300" for d in docs)
    # 3-step seed+search against the Gates (unblocked) host, same as the sweep path.
    assert seen_paths[0] == "/"
    assert seen_paths[1] == "/LRSearch/LRIndex"
    assert seen_paths[2] == "/LRSearch/ExecuteSearch"


def test_search_by_name_caps_at_max_docs(monkeypatch):
    many_rows = "<html><body><table>" + "".join(
        _row(f"PERSON {i}", "BANK", "DEED", "01/01/2020", "1", str(i), f"D{i}")
        for i in range(5)
    ) + "</table></body></html>"

    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=many_rows if req.method == "POST" else "<html/>")

    _install_mock(monkeypatch, handler)
    docs = asyncio.run(ncs.search_by_name("NC", "Gates", "PERSON", max_docs=3))
    assert len(docs) == 3


@pytest.mark.parametrize("county", ["Caldwell", "Franklin", "Hertford"])
def test_search_by_name_excludes_blocked_counties_without_touching_the_network(monkeypatch, county):
    """The 3 counties that need scrapling's StealthyFetcher Cloudflare-solve are
    deliberately out of scope for this fix (see GATES_NAME_SEARCH_COUNTIES's own
    comment) -- search_by_name() must short-circuit on the scope guard before ever
    constructing an httpx client, not merely return an empty result after trying."""
    def handler(req: httpx.Request) -> httpx.Response:
        raise AssertionError(f"search_by_name({county!r}) must not touch the network at all")

    _install_mock(monkeypatch, handler)
    assert asyncio.run(ncs.search_by_name("NC", county, "SMITH")) == []


def test_search_by_name_empty_or_missing_name_is_a_noop(monkeypatch):
    def handler(req: httpx.Request) -> httpx.Response:
        raise AssertionError("must not touch the network for an empty name")

    _install_mock(monkeypatch, handler)
    assert asyncio.run(ncs.search_by_name("NC", "Gates", "")) == []
    assert asyncio.run(ncs.search_by_name("NC", "Gates", "   ")) == []


def test_rod_enrich_vendors_includes_gates_only():
    """rod/enrich.py's VENDORS dict is the actual dispatch behind the gap-matrix's
    lien_priority/liens columns (see test_gap_matrix.py's own
    test_rod_enrich_lien_priority_credit_reads_vendors_not_text) -- confirm the wiring
    landed scoped exactly as intended."""
    from foreclosure_scraper.rod.enrich import VENDORS

    assert VENDORS[("NC", "Gates")] is ncs
    for blocked in ("Caldwell", "Franklin", "Hertford"):
        assert ("NC", blocked) not in VENDORS or VENDORS[("NC", blocked)] is not ncs
