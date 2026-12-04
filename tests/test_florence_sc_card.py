"""Florence SC assessor-card adapter: parser pinned to real cards captured 2026-12-04.

fetch()'s own retry coverage (added 2026-12-04, same bug class as
richland_tax_sale_sealed_bid.py's own fix that night -- http_client.client()'s docstring says
plainly "callers already wrap their own AsyncRetrying", so the bare try/except this shipped
with silently turned one transient httpx error into "no card for this parcel") is tested
below, not assumed -- a real exception type (httpx.TimeoutException), not a generic one, same
discipline sc_probate_net.py's own retry already uses.
"""
import asyncio
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from tenacity import wait_exponential_jitter

from foreclosure_scraper.assessor_cards import florence_sc as fl
from foreclosure_scraper import enrichment_assessor_card as eac

FIX = Path(__file__).parent / "fixtures"


def test_residential_card():
    r = fl.parse_card((FIX / "florence_card_residential.txt").read_text())
    assert r.living_sqft == 2424 and r.year_built == 1958
    assert r.bedrooms == 3 and r.bathrooms == 2
    assert r.market_value == 115971.54
    assert r.sales[0].price == 80000 and r.sales[0].book == "0864" and r.sales[0].page == "0990"
    assert r.sales[0].sale_date == "2020-07"


def test_commercial_card_sums_buildings_and_orders_sales():
    r = fl.parse_card((FIX / "florence_card_commercial.txt").read_text())
    assert r.living_sqft == 2400 + 4600 + 4600 + 2400
    assert r.year_built == 1993 and r.market_value == 398937.35
    assert r.sales[0].price == 150000 and r.sales[0].sale_date == "2003-04"


def test_missing_parcel_is_none_not_zero():
    assert fl.parse_card("<html>Property Card Record for MBP: 99999-99-999</html>") is None
    assert fl.parse_card("") is None


def test_mbp_key_forms():
    mk = lambda p: fl.mbp(SimpleNamespace(parcel_id=p))
    assert mk("1012-01-215") == ("01012", "01", "215")
    assert mk("90046-09-013") == ("90046", "09", "013")
    assert mk("9004609013") == ("90046", "09", "013")
    assert mk("") is None and mk("abc") is None


def test_adapter_registered():
    assert ("SC", "Florence") in eac._adapters()


# --- fetch(): the retry fix ------------------------------------------------------------

RESIDENTIAL_TEXT = (FIX / "florence_card_residential.txt").read_text()


class _FakeResp:
    def __init__(self, status_code=200, text=""):
        self.status_code, self.text = status_code, text


class _FlakyHttpClient:
    """Stands in for the httpx.AsyncClient http_client.client() yields -- the first
    `fail_times` .get() calls raise, then a real response is served. Mirrors the
    _FlakySession shape test_richland_tax_sale_sealed_bid.py uses for its own curl_cffi
    client, adapted to httpx's exception type."""

    def __init__(self, fail_times: int, resp: _FakeResp):
        self.fail_times, self.resp, self.calls = fail_times, resp, 0

    async def get(self, url, params=None):
        self.calls += 1
        if self.calls <= self.fail_times:
            raise httpx.TimeoutException("boom")
        return self.resp


def _patch_client(monkeypatch, fake_http_client):
    @asynccontextmanager
    async def _fake_client(*a, **kw):
        yield fake_http_client
    monkeypatch.setattr(fl, "client", _fake_client)
    monkeypatch.setattr(fl, "wait_exponential_jitter",
                        lambda **kw: wait_exponential_jitter(initial=0.001, max=0.002))


def test_fetch_retries_a_transient_timeout_then_returns_the_real_card(monkeypatch):
    http = _FlakyHttpClient(fail_times=1, resp=_FakeResp(text=RESIDENTIAL_TEXT))
    _patch_client(monkeypatch, http)

    r = asyncio.run(fl.fetch(SimpleNamespace(parcel_id="1012-01-215")))
    assert r is not None and r.market_value == 115971.54
    assert http.calls == 2   # 1 failed attempt + 1 real one


def test_fetch_degrades_to_none_after_persistent_timeouts_not_a_hang(monkeypatch):
    http = _FlakyHttpClient(fail_times=99, resp=_FakeResp(text=RESIDENTIAL_TEXT))
    _patch_client(monkeypatch, http)

    assert asyncio.run(fl.fetch(SimpleNamespace(parcel_id="1012-01-215"))) is None
    assert http.calls == 3   # stop_after_attempt(3), never an infinite retry


def test_fetch_is_none_without_a_usable_mbp_key():
    assert asyncio.run(fl.fetch(SimpleNamespace(parcel_id=""))) is None


def test_fetch_is_none_on_a_non_200_status(monkeypatch):
    http = _FlakyHttpClient(fail_times=0, resp=_FakeResp(status_code=404, text=""))
    _patch_client(monkeypatch, http)
    assert asyncio.run(fl.fetch(SimpleNamespace(parcel_id="1012-01-215"))) is None
