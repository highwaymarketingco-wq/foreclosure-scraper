"""Tests for rod/sc_charleston.py.

Fixtures below are built from real values captured live from charlestoncounty.gov /
docviewer.charlestoncounty.gov on 2026-12-02 (see that module's docstring for the full traced
flow). _REAL_DEED_ROW is byte-for-byte one row of a real LoadData reply (a SMITH deed, book 1287
page 175). The MECH/LN, NOTICE/LN and MTG/MOD rows use the same real field-name schema and the
same real "Instrument 1" vocabulary confirmed live in that sample (a Counter over 2,000 real rows
included MECH/LN: 4, NOTICE/LN: 15, MTG/MOD: 17) with synthetic book/page/date values, since the
live sample's own values for those weren't individually recorded -- no live network call runs
inside this test suite.
"""
from __future__ import annotations

import json

import pytest

from foreclosure_scraper import http_client as HC
from foreclosure_scraper.rod.classify import classify_rod_docs
from foreclosure_scraper.rod.sc_charleston import (
    _extract_postdata,
    _parse_mdy,
    _row_to_docs,
    search_by_name_status,
)

_REAL_DEED_ROW = {
    "Description 1 (Area, Sub, Phs, Sec, Lot, Blk, Tct)": "",
    "Book Number": "1287", "Page Number": "175", "Sat Book-Page": "",
    "Last Name / Firm Name": "SMITH", "First Name / Firm Name": "ANNA C",
    "D & M": "D", "Record Date": "01/02/2025", "Instrument 1": "DEED",
    "KEY_DOCID": "54781296", "KEY_ENCRYPT_DOCID": "x", "KEY_ENCRYPT_DOCNAME": "x",
    "KEY_ENCRYPT_HASH": "x",
}
_MECH_LIEN_ROW = {**_REAL_DEED_ROW, "Instrument 1": "MECH/LN", "Book Number": "2000",
                  "Page Number": "1", "KEY_DOCID": "99990001"}
_NOTICE_LIEN_ROW = {**_REAL_DEED_ROW, "Instrument 1": "NOTICE/LN", "Book Number": "2000",
                    "Page Number": "2", "KEY_DOCID": "99990002"}
_MTG_ROW = {**_REAL_DEED_ROW, "Instrument 1": "MTG", "Book Number": "2000",
            "Page Number": "3", "KEY_DOCID": "99990003"}
_MTG_MOD_ROW = {**_REAL_DEED_ROW, "Instrument 1": "MTG/MOD", "Book Number": "2000",
                "Page Number": "4", "KEY_DOCID": "99990004"}
# the real shape of a window.open(...) reply, truncated -- the live token is far longer
_REAL_POSTDATA_SNIPPET = (
    "<script>window.open('https://docviewer.charlestoncounty.gov/ROD/Index"
    "?postData=7BQa0btstnHdh16zsgXytsAwdvJiLB4HXXXBBBXXXufnqMugUNEq9ip', '_self')</script>"
)


def test_extract_postdata_real_shape():
    assert _extract_postdata(_REAL_POSTDATA_SNIPPET) == (
        "7BQa0btstnHdh16zsgXytsAwdvJiLB4HXXXBBBXXXufnqMugUNEq9ip"
    )


def test_extract_postdata_missing_token_is_none():
    """The real failure mode found live 2026-12-02: a bad Referer/nav chain makes the search
    POST land on a page with no postData token at all (redirected to /Home/Index at the next
    step) rather than an HTTP error -- must come back None, not raise or match garbage."""
    assert _extract_postdata("<html><body>Object moved</body></html>") is None


def test_parse_mdy():
    assert _parse_mdy("01/02/2025") == __import__("datetime").datetime(2025, 1, 2)
    assert _parse_mdy("") is None
    assert _parse_mdy("not a date") is None
    assert _parse_mdy("13/40/2025") is None  # month/day out of range


def test_row_to_doc_real_deed_row():
    doc = _row_to_docs(_REAL_DEED_ROW, "SC", "Charleston")
    assert doc.doc_type == "DEED"
    assert doc.book == "1287" and doc.page == "175"
    assert doc.grantor == "SMITH ANNA C"
    assert doc.instrument_no == "54781296"
    assert doc.recorded_date.isoformat()[:10] == "2025-01-02"
    assert doc.raw["ki"] == "DEED"


@pytest.mark.parametrize("row,expected_type", [
    (_MECH_LIEN_ROW, "MECHANIC LIEN"),
    (_NOTICE_LIEN_ROW, "NOTICE OF LIEN"),
    (_MTG_MOD_ROW, "MORTGAGE MODIFICATION"),
    (_MTG_ROW, "MTG"),  # plain MTG already matches classify.py's \bMTG\b -- no mapping needed
])
def test_doc_type_normalization(row, expected_type):
    assert _row_to_docs(row, "SC", "Charleston").doc_type == expected_type


def test_mech_lien_classifies_as_adverse_after_normalization():
    """The real gap this build fixes: Charleston's raw 'MECH/LN' code contains neither
    'MECHANIC' nor an exact 'ML'/'M&L' token, so classify.py's _MECHANIC_LIEN/_ADVERSE/_KEEP
    regexes miss it verbatim -- confirmed by the negative control below. Normalizing to the
    singular 'MECHANIC LIEN' (what _row_to_docs actually does -- the plural trips up
    _MECHANIC_LIEN's own \\bMECHANIC\\b word boundary, caught by this very test during the
    first draft of this fix) makes the existing shared classifier catch it correctly, with
    no change to classify.py itself."""
    doc = _row_to_docs(_MECH_LIEN_ROW, "SC", "Charleston")
    summ = classify_rod_docs([doc], "sc_charleston")
    assert summ["has_mechanic_lien"] is True
    assert summ["has_adverse_lien"] is True
    assert summ["instrument_count"] == 1
    assert len(summ["instruments"]) == 1  # _KEEP now matches -> kept in the detail list


def test_raw_mech_ln_code_would_have_been_missed_without_normalization():
    """Negative control proving the gap is real: classify_rod_docs on the UNNORMALIZED raw
    code never flags it adverse and drops it from the detail list entirely."""
    from foreclosure_scraper.rod.models import RodDoc
    from datetime import datetime
    raw_doc = RodDoc(county="Charleston", state="SC", doc_type="MECH/LN",
                      recorded_date=datetime(2025, 1, 2), book="2000", page="1")
    summ = classify_rod_docs([raw_doc], "sc_charleston")
    assert summ["has_mechanic_lien"] is False
    assert summ["has_adverse_lien"] is False
    assert summ["instruments"] == []


def test_notice_of_lien_classifies_as_adverse_after_normalization():
    doc = _row_to_docs(_NOTICE_LIEN_ROW, "SC", "Charleston")
    summ = classify_rod_docs([doc], "sc_charleston")
    assert summ["has_adverse_lien"] is True
    assert "NOTICE OF LIEN" in summ["adverse_types"]


def test_mortgage_modification_does_not_inflate_the_new_mortgage_count():
    """Without normalization, 'MTG/MOD' matches _MORTGAGE (\\bMTG\\b) but NOT
    _NOT_NEW_MORTGAGE ('MODIF' isn't a substring of 'MOD'), so it would be wrongly counted
    as a brand-new mortgage recording alongside a real MTG row. After normalization to
    'MORTGAGE MODIFICATION' it correctly falls under _NOT_NEW_MORTGAGE and is excluded."""
    mtg_doc = _row_to_docs(_MTG_ROW, "SC", "Charleston")
    mod_doc = _row_to_docs(_MTG_MOD_ROW, "SC", "Charleston")
    summ = classify_rod_docs([mtg_doc, mod_doc], "sc_charleston")
    assert summ["mortgage_count"] == 1  # only the real MTG row, not the modification
    assert summ["has_mortgage"] is True


@pytest.mark.asyncio
async def test_search_by_name_status_end_to_end(monkeypatch):
    """Drives the full 5-step flow through canned replies shaped like the real site's
    (confirmed live 2026-12-02), asserting the right URLs/headers are hit in order and the
    final RodDoc list is built correctly -- no network call."""
    calls: list[tuple[str, dict]] = []

    async def fake_get_text(url, **kw):
        calls.append(("GET", url, kw))
        if "ROD/Index" in url:
            assert kw.get("headers", {}).get("Referer") == (
                "https://www.charlestoncounty.gov/departments/rod/ds-DMNameandDateSearch.php")
            return "<html><title>Charleston County, SC Government</title></html>"
        return "<html>ok</html>"

    async def fake_post_text(url, **kw):
        calls.append(("POST", url, kw))
        if url.endswith("ds-DMNameandDateSearch.php"):
            data = kw.get("data", {})
            assert data["lastname"] == "SMITH"
            assert data["recordtype"] == "DM4"
            assert kw.get("headers", {}).get("Origin") == "https://www.charlestoncounty.gov"
            return _REAL_POSTDATA_SNIPPET
        if url.endswith("/ROD/LoadData"):
            assert kw.get("data") == "{}"
            return json.dumps([_REAL_DEED_ROW, _MECH_LIEN_ROW])
        raise AssertionError(f"unexpected POST {url}")

    monkeypatch.setattr(HC, "get_text", fake_get_text)
    monkeypatch.setattr(HC, "post_text", fake_post_text)

    docs, status, truncated = await search_by_name_status("SC", "Charleston", "SMITH ANNA", max_docs=80)
    assert status == "ok"
    assert truncated is False
    assert len(docs) == 2
    assert {d.doc_type for d in docs} == {"DEED", "MECHANIC LIEN"}


@pytest.mark.asyncio
async def test_search_by_name_status_wrong_county_is_a_safe_noop():
    docs, status, truncated = await search_by_name_status("SC", "Berkeley", "SMITH ANNA")
    assert docs == [] and status == "error" and truncated is False


@pytest.mark.asyncio
async def test_search_by_name_status_missing_postdata_token_degrades_to_error(monkeypatch):
    """Reproduces the real failure mode found live 2026-12-02 (a dropped Referer/nav-chain
    step makes the search POST land on a page with no token) and confirms it degrades to a
    safe, non-raising 'error' status rather than propagating an exception or returning a
    bogus token."""
    async def fake_get_text(url, **kw):
        return "<html>ok</html>"

    async def fake_post_text(url, **kw):
        if url.endswith("ds-DMNameandDateSearch.php"):
            return "<html><body>Object moved</body></html>"
        raise AssertionError("LoadData should never be reached without a token")

    monkeypatch.setattr(HC, "get_text", fake_get_text)
    monkeypatch.setattr(HC, "post_text", fake_post_text)

    docs, status, truncated = await search_by_name_status("SC", "Charleston", "SMITH ANNA")
    assert docs == [] and status == "error" and truncated is False
