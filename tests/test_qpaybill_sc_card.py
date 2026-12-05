"""SC qPayBill bill-detail value adapter: parser pinned to real bills captured 2026-12-04
(Orangeburg, Colleton, Newberry, Lancaster, Edgefield), plus fetch()'s retry coverage."""
import asyncio
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from tenacity import wait_exponential_jitter

from foreclosure_scraper import enrichment_assessor_card as eac
from foreclosure_scraper.assessor_cards import qpaybill_sc as qb
from foreclosure_scraper.models import Listing

FIX = Path(__file__).parent / "fixtures"


def _page(sub):
    return (FIX / f"qpaybill_card_{sub}.html").read_text()


REAL = [  # sub, parcel_id on the board, appraisal, assessed
    ("orangeburgtreasurer", "0150-07-00-004.000", 351300.0, 14050.0),
    ("colleton", "084-00-00-165.004", 24600.0, 1480.0),
    ("newberrytreasurer", "343-8-10-13", 52950.0, 3150.0),
    ("lancastersctax", "0006N-0B-032.00-001", 15400.0, 920.0),   # paid bill: "Receipt #"
    ("edgefieldcountysc", "078-00-01-037-100", 13690.0, 820.0),
]


@pytest.mark.parametrize("sub,pid,appr,assd", REAL)
def test_real_bills(sub, pid, appr, assd):
    r = qb.parse_bill(_page(sub), pid, "u")
    assert r.market_value == appr and r.assessed_value == assd
    assert r.living_sqft is None and r.has_fill()


def test_wrong_parcel_is_dropped_not_applied():
    assert qb.parse_bill(_page("colleton"), "999-99-99-999.000", "u") is None
    assert qb.parse_bill(_page("colleton"), "", "u") is None


def test_error_page_is_none():
    assert qb.parse_bill("<html>ERROR</html>", "084-00-00-165.004", "u") is None
    assert qb.parse_bill("", "x", "u") is None


def test_adapters_registered():
    t = eac._adapters()
    for c in qb.SUBS:
        assert ("SC", c) in t


def test_apply_fills_assessed_value_without_overwriting():
    li = Listing.model_construct(raw={}, market_value=None, assessed_value=None,
                                 living_sqft=None, living_sqft_estimated=False,
                                 year_built=None, bedrooms=None, bathrooms=None)
    res = qb.parse_bill(_page("orangeburgtreasurer"), "0150-07-00-004.000", "u")
    stats = {"filled_sqft": 0, "filled_price": 0}
    eac._apply(li, res, stats)
    assert li.market_value == 351300.0 and li.assessed_value == 14050.0
    li2 = Listing.model_construct(raw={}, market_value=5.0, assessed_value=7.0,
                                  living_sqft=None, living_sqft_estimated=False,
                                  year_built=None, bedrooms=None, bathrooms=None)
    eac._apply(li2, res, stats)
    assert li2.market_value == 5.0 and li2.assessed_value == 7.0


def _li(county="Colleton", pid="084-00-00-165.004", notice="011136233"):
    return SimpleNamespace(county=county, parcel_id=pid,
                           raw={"qpaybill_roll": {"notice_numbers": [notice]}})


class _Resp:
    def __init__(self, status_code=200, text=""):
        self.status_code, self.text = status_code, text


class _Flaky:
    def __init__(self, fail_times, resp):
        self.fail_times, self.resp, self.calls, self.last = fail_times, resp, 0, None

    async def get(self, url, params=None):
        self.calls += 1
        self.last = (url, params)
        if self.calls <= self.fail_times:
            raise httpx.TimeoutException("boom")
        return self.resp


def _patch(monkeypatch, fake):
    @asynccontextmanager
    async def _c(*a, **kw):
        yield fake
    monkeypatch.setattr(qb, "client", _c)
    monkeypatch.setattr(qb, "wait_exponential_jitter",
                        lambda **kw: wait_exponential_jitter(initial=0.001, max=0.002))
    monkeypatch.setattr(qb, "PACE_S", 0)


def test_fetch_retries_transient_timeout(monkeypatch):
    http = _Flaky(1, _Resp(text=_page("colleton")))
    _patch(monkeypatch, http)
    r = asyncio.run(qb.fetch(_li()))
    assert r.market_value == 24600.0 and http.calls == 2
    assert "colleton.qpaybill.com" in http.last[0] and http.last[1] == {"receiptNo": "011136233"}


def test_fetch_gives_up_after_three(monkeypatch):
    http = _Flaky(99, _Resp(text=_page("colleton")))
    _patch(monkeypatch, http)
    assert asyncio.run(qb.fetch(_li())) is None and http.calls == 3


def test_fetch_none_without_key_or_on_bad_status(monkeypatch):
    http = _Flaky(0, _Resp(status_code=500))
    _patch(monkeypatch, http)
    assert asyncio.run(qb.fetch(_li())) is None
    assert asyncio.run(qb.fetch(_li(pid=""))) is None
    assert asyncio.run(qb.fetch(SimpleNamespace(county="Colleton", parcel_id="x", raw={}))) is None
    assert asyncio.run(qb.fetch(_li(county="Horry"))) is None


def test_lancaster_map_number_with_embedded_spaces():
    # Real Lancaster bills print "Map Number: 0120 -00-039.00 Acres: ..." (live 2026-12-04);
    # a whitespace-delimited capture read only "0120" and rejected every such bill.
    page = ("<td>Total Appraisal: 15,400</td><td>Total Assessed: 920</td>"
            "<td>Map Number: 0120 -00-039.00</td><td>Acres: .00</td>")
    r = qb.parse_bill(page, "0120 -00-039.00", "u")
    assert r.market_value == 15400.0 and r.assessed_value == 920.0
    assert qb.parse_bill(page, "0120 -00-040.00", "u") is None
