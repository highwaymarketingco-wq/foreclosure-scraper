"""Gaston County NC Spatialest card adapter -- resolver, pure/offline.

Locks in the 2026-12-22 fix: the live property.spatialest.com/nc/gaston search API
ignores the `filters[query]` key the adapter used to send (it silently falls back to an
unfiltered "more than 300 records" page every time, `term` stays blank) -- the real key
is `filters[term]`. A query matching exactly one record returns `{"id": PID}` directly,
with no `results` list at all; the adapter used to only look at `results`, so even a
correct query would have missed this shape. Both found live against the real site on
2026-12-22 (board row "1232 ANDERSON ST" -> `{"id": 321395}`, confirmed against the real
recordcard endpoint), the reason this county yielded zero cards while the site answered
200 on every call.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

from foreclosure_scraper.assessor_cards import gaston_nc as gn


class _FakeResp:
    def __init__(self, payload=None):
        self._payload = payload or {}

    def json(self):
        return self._payload


class _FakeClient:
    """Minimal async stand-in for the httpx client, scripted per test."""

    def __init__(self, by_term=None):
        self.by_term = by_term or {}
        self.sent_params: list[dict] = []

    async def get(self, url, params=None, headers=None):
        self.sent_params.append(params or {})
        term = (params or {}).get("filters[term]")
        return _FakeResp(self.by_term.get(term, {}))


def _lead(parcel_id=None, street_address=None):
    return SimpleNamespace(parcel_id=parcel_id, street_address=street_address)


def test_resolve_pid_sends_filters_term_not_filters_query():
    c = _FakeClient(by_term={"1232 ANDERSON ST": {"id": 321395}})
    asyncio.run(gn._resolve_pid(c, _lead(street_address="1232 ANDERSON ST")))
    assert c.sent_params
    assert all("filters[term]" in p for p in c.sent_params)
    assert all("filters[query]" not in p for p in c.sent_params)


def test_resolve_pid_trusts_a_single_id_hit_with_no_results_list():
    c = _FakeClient(by_term={"1232 ANDERSON ST": {"id": 321395}})
    pid = asyncio.run(gn._resolve_pid(c, _lead(street_address="1232 ANDERSON ST")))
    assert pid == "321395"


def test_resolve_pid_matches_exact_address_in_a_results_list():
    c = _FakeClient(by_term={
        "107 THOMAS ST": {"results": [
            {"ParcelIdentifier": 105447,
             "display": [{"id": "PHYSSTRADD", "value": "107 THOMAS ST"}]},
            {"ParcelIdentifier": 183769,
             "display": [{"id": "PHYSSTRADD", "value": "107 THOMAS FITE ST"}]},
        ]},
    })
    pid = asyncio.run(gn._resolve_pid(c, _lead(street_address="107 THOMAS ST")))
    assert pid == "105447"


def test_resolve_pid_falls_back_to_pin_digits_when_address_has_no_exact_match():
    c = _FakeClient(by_term={
        "3555577764": {"results": [
            {"ParcelIdentifier": "3555577764",
             "display": [{"id": "PHYSSTRADD", "value": "SOMEWHERE ELSE"}]},
        ]},
    })
    pid = asyncio.run(gn._resolve_pid(c, _lead(parcel_id="3555-57-7764")))
    assert pid == "3555577764"


def test_resolve_pid_returns_none_with_no_pin_or_address_match():
    c = _FakeClient(by_term={"OXFORD AVE": {"results": [
        {"ParcelIdentifier": 1, "display": [{"id": "PHYSSTRADD", "value": "999 OTHER RD"}]},
    ]}})
    pid = asyncio.run(gn._resolve_pid(c, _lead(street_address="OXFORD AVE")))
    assert pid is None
