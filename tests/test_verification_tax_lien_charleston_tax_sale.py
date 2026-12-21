"""tax_lien_charleston_tax_sale: one shared verifier for counties_sc.charleston_tax_sale_xlsx and
counties_sc.charleston_delinquent_tax, confirmed the same underlying weekly county list keyed by
the same PIN (see the verifier module's own docstring).

The real XLSX byte format is NOT exercised here -- charleston_tax_sale_xlsx.parse_workbook is
existing, already-in-production code with no test of its own yet (a pre-existing gap, not this
verifier's to fix). What this test covers is this verifier's OWN logic: one fetch of each file
shared across every row a sweep run checks (the weakref cache), PIN lookup, and verdict mapping
-- so `parse_workbook` is monkeypatched to return synthetic Listing objects directly, and
`client.get_bytes` is stubbed to a fake Fetcher that never touches a real network.
"""
from __future__ import annotations

import asyncio

import pytest

from foreclosure_scraper.models import Listing, ListingType
from foreclosure_scraper.verification.verifiers import tax_lien_charleston_tax_sale as V


def run(coro):
    return asyncio.run(coro)


def _listing(pin: str, total_due):
    return Listing(source="counties_sc.charleston_tax_sale_xlsx",
                   source_url="https://example.test/x.xlsx",
                   listing_type=ListingType.TAX_LIEN, state="SC", county="Charleston",
                   parcel_id=pin, opening_bid=total_due)


class _FakeClient:
    """Serves one fixed byte string for every get_bytes call; parse_workbook is monkeypatched
    so the bytes content never matters."""

    def __init__(self, fail: bool = False):
        self.fail = fail
        self.calls = 0

    async def get_bytes(self, url: str, **_):
        self.calls += 1
        if self.fail:
            raise RuntimeError("boom")
        return b"placeholder"


def _patch_parse(monkeypatch, rows_by_url: dict):
    m = V._xlsx_module()
    monkeypatch.setattr(m, "parse_workbook",
                        lambda data, url: rows_by_url.get(url, []))


def test_applies_to_both_source_slugs_and_nothing_else():
    row_xlsx = {"state": "SC", "county": "Charleston",
                "source": "counties_sc.charleston_tax_sale_xlsx", "parcel_id": "1234567890"}
    row_pdf = {"state": "SC", "county": "Charleston",
               "source": "counties_sc.charleston_delinquent_tax", "parcel_id": "1234567890"}
    assert V.applies(row_xlsx) and V.applies(row_pdf)
    assert not V.applies(dict(row_xlsx, parcel_id=""))
    assert not V.applies(dict(row_xlsx, source="counties_sc.other"))
    assert not V.applies(dict(row_xlsx, state="NC"))
    assert not V.applies(dict(row_xlsx, county="Berkeley"))


def test_confirmed_still_listed_with_a_balance(monkeypatch):
    rp_url, mh_url = V._XLSX_URLS
    _patch_parse(monkeypatch, {rp_url: [_listing("1234567890", 640.11)]})
    client = _FakeClient()
    row = {"parcel_id": "1234567890"}
    res = run(V.verify(row, client))
    assert res.verdict == "confirmed"
    assert res.evidence["total_due"] == 640.11
    assert res.evidence["pin"] == "1234567890"


def test_stale_when_balance_reads_zero_today(monkeypatch):
    rp_url, mh_url = V._XLSX_URLS
    _patch_parse(monkeypatch, {rp_url: [_listing("1234567890", 0.0)]})
    res = run(V.verify({"parcel_id": "1234567890"}, _FakeClient()))
    assert res.verdict == "stale" and res.evidence["reason"] == "paid_since_snapshot"


def test_stale_when_pin_no_longer_on_either_list(monkeypatch):
    rp_url, mh_url = V._XLSX_URLS
    _patch_parse(monkeypatch, {rp_url: [_listing("9999999999", 50.0)]})
    res = run(V.verify({"parcel_id": "1234567890"}, _FakeClient()))
    assert res.verdict == "stale" and res.evidence["reason"] == "no_longer_listed"


def test_no_pin_is_unconfirmed_without_any_fetch(monkeypatch):
    client = _FakeClient()
    res = run(V.verify({"parcel_id": ""}, client))
    assert res.verdict == "unconfirmed" and res.evidence["reason"] == "no_pin"
    assert client.calls == 0


def test_fetch_failure_on_both_files_is_unconfirmed(monkeypatch):
    client = _FakeClient(fail=True)
    res = run(V.verify({"parcel_id": "1234567890"}, client))
    assert res.verdict == "unconfirmed" and res.evidence["reason"] == "fetch_failed"


def test_one_fetch_of_each_file_shared_across_many_rows(monkeypatch):
    rp_url, mh_url = V._XLSX_URLS
    _patch_parse(monkeypatch, {
        rp_url: [_listing("1111111111", 10.0)],
        mh_url: [_listing("2222222222", 20.0)],
    })
    client = _FakeClient()
    rows = [{"parcel_id": "1111111111"}, {"parcel_id": "2222222222"},
            {"parcel_id": "3333333333"}]

    async def _run_all():
        return await asyncio.gather(*(V.verify(r, client) for r in rows))

    results = run(_run_all())
    assert [r.verdict for r in results] == ["confirmed", "confirmed", "stale"]
    # two files, regardless of how many rows were checked against the cached result
    assert client.calls == 2


def test_amount_missing_on_a_still_listed_pin_is_unconfirmed(monkeypatch):
    rp_url, mh_url = V._XLSX_URLS
    _patch_parse(monkeypatch, {rp_url: [_listing("1234567890", None)]})
    res = run(V.verify({"parcel_id": "1234567890"}, _FakeClient()))
    assert res.verdict == "unconfirmed" and res.evidence["reason"] == "no_amount_on_record"
