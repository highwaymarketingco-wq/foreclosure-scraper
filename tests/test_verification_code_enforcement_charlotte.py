"""code_enforcement_charlotte: contract, applies() scope, and every verdict against the real
ArcGIS query shape (recorded bodies via ReplayFetcher)."""
from __future__ import annotations

import asyncio
import json

from foreclosure_scraper.verification import core
from foreclosure_scraper.verification.fetch import ReplayFetcher
from foreclosure_scraper.verification.registry import discover
from foreclosure_scraper.verification.verifiers import code_enforcement_charlotte as cv

CN = "20260043402"


def run(c):
    return asyncio.run(c)


def row(**kw):
    r = {"source": cv.ROW_SOURCE, "case_number": CN, "state": "NC", "county": "Mecklenburg",
         "street_address": "1 TEST ST",
         "raw": {"code_enforcement": {"city": "Charlotte", "has_open": False}}}
    r.update(kw)
    return r


def feat(status, closed=None, cn=CN):
    return json.dumps({"features": [{"attributes": {
        "CaseNumber": cn, "CaseStatus": status, "DateClosed": closed}}]})


def ask(body, cn=CN):
    return run(cv.verify(row(case_number=cn), ReplayFetcher({cv.query_url(cn): body})))


def test_registered_and_contract():
    vs = [v for v in discover() if v.name == "code_enforcement_charlotte"]
    assert len(vs) == 1
    v = vs[0]
    assert v.signal == "code_enforcement" and v.identity == "case" and v.ttl_days > 0


def test_applies_scope():
    assert cv.applies(row())
    assert not cv.applies(row(source="counties_nc.other"))
    assert not cv.applies(row(raw={"condemned": True}))          # condemned_charlotte's rows
    open_blk = {"code_enforcement": {"city": "Charlotte", "has_open": True}}
    from foreclosure_scraper.verification.verifiers import code_enforcement_city_open_data as co
    assert cv.applies(row(raw=open_blk)) == (not co.applies(row(raw=open_blk)))


def test_case_identity_per_case():
    a, b = cv.case_identity(row()), cv.case_identity(row(case_number="20260043647"))
    assert a and b and a != b and cv.case_identity(row(case_number=None)) is None
    assert cv.case_identity(row()) == cv.case_identity(row(street_address="2 OTHER ST"))


def test_confirmed_open_case():
    r = ask(feat("Open"))
    assert r.verdict == "confirmed" and r.evidence["case_number"] == CN


def test_stale_closed_case_with_date():
    r = ask(feat("Closed", 1791349200000))
    assert r.verdict == "stale" and r.evidence["date_closed"] == "2026-10-07"


def test_refuted_empty_and_wrong_case_returned():
    assert ask('{"features": []}').verdict == "refuted"
    assert ask(feat("Open", cn="99999999")).verdict == "refuted"   # a different case is no proof


def test_unconfirmed_lanes_never_from_status_alone():
    assert ask('{"error": {"code": 400}}').verdict == "unconfirmed"
    assert ask('{"unexpected": 1}').verdict == "unconfirmed"
    assert ask("<html>ok</html>").verdict == "unconfirmed"
    assert run(cv.verify(row(), ReplayFetcher({}))).evidence["reason"] == "endpoint_unreachable"
    assert run(cv.verify(row(case_number=None), ReplayFetcher({}))).evidence["reason"] == "no_case_number"
    assert run(cv.verify(row(case_number="x' OR '1'='1"), ReplayFetcher({}))).verdict == "unconfirmed"


def test_evidence_carries_no_address_or_person():
    ev = json.dumps(ask(feat("Open")).evidence)
    assert "TEST ST" not in ev
    assert core.case_id("charlottece", CN) == cv.case_identity(row())
