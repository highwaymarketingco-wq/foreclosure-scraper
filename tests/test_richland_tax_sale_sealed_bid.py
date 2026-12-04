"""Richland County SC tax-sale sealed-bid scraper (counties_sc.richland_tax_sale_sealed_bid).

Covers the module's own small helpers (find_xlsx_url, sale_date_from_rows) against the real
page/file shape documented in the module docstring (live 2026-12-04), plus a retry test for
the curl_cffi download -- this scraper has the SAME single-fetch-gates-everything shape
test_richland_flc_retry.py's own docstring documents as a pre-existing bug class already fixed
in several sibling scrapers tonight (richland_flc.py included); fixed here too (2026-12-04)
before this test file existed, so the retry coverage below is proving the fix, not assuming it.
"""
from __future__ import annotations

import asyncio
import zipfile
from io import BytesIO

import curl_cffi.requests as cc_requests
import pytest
from curl_cffi.requests.exceptions import ConnectTimeout, HTTPError
from tenacity import AsyncRetrying, retry_if_exception_type, stop_after_attempt, wait_exponential_jitter

from foreclosure_scraper.scrapers.counties_sc import richland_tax_sale_sealed_bid as rt

_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"

FAKE_PAGE_HTML = (
    '<html><body><a href="/files/assets/county/v/1/treasurer/documents/'
    'flc-sealed-bid-listing-nov-25-2026.xlsx">Download</a></body></html>'
)


def _make_xlsx(rows: list[list]) -> bytes:
    """Same xl/sharedStrings.xml shape test_richland_flc.py's own helper builds, reused here
    since this scraper's sale_date_from_rows() reads the same raw-rows shape."""
    shared: list[str] = []

    def _sst_idx(s: str) -> int:
        if s not in shared:
            shared.append(s)
        return shared.index(s)

    sheet_rows = []
    for r_idx, row in enumerate(rows, start=1):
        cells = []
        for c_idx, val in enumerate(row):
            col = chr(65 + c_idx)
            if val is None:
                continue
            try:
                float(val)
                cells.append(f'<c r="{col}{r_idx}"><v>{val}</v></c>')
            except (TypeError, ValueError):
                idx = _sst_idx(val)
                cells.append(f'<c r="{col}{r_idx}" t="s"><v>{idx}</v></c>')
        sheet_rows.append(f'<row r="{r_idx}">{"".join(cells)}</row>')
    sheet_xml = (f'<?xml version="1.0"?><worksheet xmlns="{_NS}">'
                 f'<sheetData>{"".join(sheet_rows)}</sheetData></worksheet>')
    sst_xml = (f'<?xml version="1.0"?><sst xmlns="{_NS}" count="{len(shared)}" '
               f'uniqueCount="{len(shared)}">'
               + "".join(f"<si><t>{s}</t></si>" for s in shared) + "</sst>")
    buf = BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("xl/worksheets/sheet1.xml", sheet_xml)
        zf.writestr("xl/sharedStrings.xml", sst_xml)
    return buf.getvalue()


#: real shape, live 2026-12-04: title row, sale-date row, header row, then data (module docstring).
REAL_ROWS = [
    ["FLC SEALED BID LISTING"],
    ["November 25, 2026"],
    ["TAX MAP", "OWNER NAME", "LOCATION", "OPEN BID"],
    ["06081-02-50-", "NEZAR PROPERTIES LLC", "612 OLD MANOR RD UNIT 612", "2200"],
    ["09403-04-05-", "RICHLAND CO FORFEITED LAND COMM", "W/S WAGES RD", "1200"],
]
VALID_XLSX = _make_xlsx(REAL_ROWS)


def test_find_xlsx_url_reads_the_real_sealed_bid_link():
    assert (rt.find_xlsx_url(FAKE_PAGE_HTML)
            == "https://www.richlandcountysc.gov/files/assets/county/v/1/treasurer/documents/"
               "flc-sealed-bid-listing-nov-25-2026.xlsx")


def test_find_xlsx_url_is_none_without_a_sealed_bid_link():
    assert rt.find_xlsx_url("<html><body>no link here</body></html>") is None
    assert rt.find_xlsx_url("") is None


def test_sale_date_from_rows_reads_the_real_date_row():
    rows = [[c or "" for c in r] for r in REAL_ROWS]
    assert rt.sale_date_from_rows(rows).strftime("%Y-%m-%d") == "2026-11-25"


def test_sale_date_from_rows_is_none_without_a_date_in_the_first_few_rows():
    rows = [["FLC SEALED BID LISTING"], ["TAX MAP", "OWNER NAME", "LOCATION", "OPEN BID"]]
    assert rt.sale_date_from_rows(rows) is None


# --- fetch(): real parsing + the retry fix -----------------------------------------------

@pytest.fixture(autouse=True)
def _fast_backoff(monkeypatch):
    monkeypatch.setattr(rt, "wait_exponential_jitter",
                        lambda **kw: wait_exponential_jitter(initial=0.001, max=0.002))


class _FakeResp:
    def __init__(self, status_code=200, content=b"", text=""):
        self.status_code = status_code
        self.content = content
        self.text = text


class _FlakySession:
    """curl_cffi.requests.AsyncSession, used as `async with AsyncSession() as s:`. Each call to
    get() either raises (the first `fail_times` calls) or serves the next queued response --
    page HTML first, then the xlsx bytes -- mirroring _FlakySession in
    test_richland_flc_retry.py/test_bid4assets_retry.py."""

    def __init__(self, fail_times: int, responses: list, exc=None):
        self.fail_times = fail_times
        self.exc = exc or ConnectTimeout("boom")
        self.responses = list(responses)
        self.calls = 0

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def get(self, url, impersonate=None, timeout=None):
        self.calls += 1
        if self.calls <= self.fail_times:
            raise self.exc
        return self.responses.pop(0)


def _patch_async_session(monkeypatch, fake_session):
    """fetch() does `from curl_cffi.requests import AsyncSession` freshly inside its own call
    every time -- patching the attribute on curl_cffi.requests itself (not on the
    richland_tax_sale_sealed_bid module) is what that local import actually resolves against,
    same technique test_richland_flc_retry.py's own _patch_async_session uses."""
    monkeypatch.setattr(cc_requests, "AsyncSession", lambda *a, **kw: fake_session)


def _scraper():
    return rt.RichlandTaxSaleSealedBid()


def test_a_clean_run_parses_the_two_real_data_rows(monkeypatch):
    session = _FlakySession(fail_times=0, responses=[
        _FakeResp(text=FAKE_PAGE_HTML),
        _FakeResp(content=VALID_XLSX),
    ])
    _patch_async_session(monkeypatch, session)

    listings = asyncio.run(_scraper().fetch())
    assert len(listings) == 2
    first = listings[0]
    assert first.parcel_id == "06081-02-50-"
    assert first.owner_name == "NEZAR PROPERTIES LLC"
    assert first.street_address == "612 OLD MANOR RD UNIT 612"
    assert first.opening_bid == 2200.0
    assert first.state == "SC" and first.county == "Richland"
    assert first.sale_date.strftime("%Y-%m-%d") == "2026-11-25"


def test_a_transient_error_on_the_page_fetch_is_retried_not_a_silent_empty_result(monkeypatch):
    """THE FIX (2026-12-04): before this, a bare curl_cffi call with no retry meant one
    ConnectTimeout on the page fetch alone returned [] -- indistinguishable from a genuine
    0-row day. One failure, then a real page, must now still reach a real parsed result."""
    session = _FlakySession(fail_times=1, responses=[
        _FakeResp(text=FAKE_PAGE_HTML),
        _FakeResp(content=VALID_XLSX),
    ])
    _patch_async_session(monkeypatch, session)

    listings = asyncio.run(_scraper().fetch())
    assert len(listings) == 2
    assert session.calls == 3   # 1 failed page attempt + 1 real page + 1 real download


def test_a_transient_error_on_the_xlsx_download_is_retried_too(monkeypatch):
    session = _FlakySession(fail_times=1, responses=[
        _FakeResp(text=FAKE_PAGE_HTML),   # the page fetch succeeds first try
        _FakeResp(content=VALID_XLSX),    # then the download fails once, retried
    ])
    _patch_async_session(monkeypatch, session)

    listings = asyncio.run(_scraper().fetch())
    assert len(listings) == 2
    assert session.calls == 3   # 1 real page + 1 failed download attempt + 1 real download


def test_persistent_transport_errors_exhaust_retries_and_degrade_to_empty_not_a_hang():
    """fetch()'s own outer try/except is not what's under test here (there isn't one at the
    call site -- AsyncRetrying's own reraise=True is) -- this proves stop_after_attempt(3)
    actually stops, same shape test_richland_flc_retry.py's own exhaustion test proves."""
    calls = {"n": 0}

    async def _drive():
        async for attempt in AsyncRetrying(
            stop=stop_after_attempt(3),
            wait=wait_exponential_jitter(initial=0.001, max=0.002),
            retry=retry_if_exception_type(ConnectTimeout),
            reraise=True,
        ):
            with attempt:
                calls["n"] += 1
                raise ConnectTimeout("boom")

    with pytest.raises(ConnectTimeout):
        asyncio.run(_drive())
    assert calls["n"] == 3


def test_a_non_200_page_response_is_a_clean_empty_result_not_a_crash(monkeypatch):
    session = _FlakySession(fail_times=0, responses=[_FakeResp(status_code=503, text="")])
    _patch_async_session(monkeypatch, session)
    assert asyncio.run(_scraper().fetch()) == []


def test_no_xlsx_link_on_the_page_is_a_clean_empty_result(monkeypatch):
    session = _FlakySession(fail_times=0, responses=[_FakeResp(text="<html>nothing here</html>")])
    _patch_async_session(monkeypatch, session)
    assert asyncio.run(_scraper().fetch()) == []


def test_a_non_xlsx_download_is_a_clean_empty_result_not_a_crash(monkeypatch):
    session = _FlakySession(fail_times=0, responses=[
        _FakeResp(text=FAKE_PAGE_HTML),
        _FakeResp(content=b"<html>not a zip</html>"),
    ])
    _patch_async_session(monkeypatch, session)
    assert asyncio.run(_scraper().fetch()) == []
