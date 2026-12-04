"""probate_heir_spartan v1: a Greenwood/Newberry/Calhoun SC row's raw['probate'] case_number
re-checked against a fresh pull of the county's own Spartan decedent index. No network -- mocks
enrichment_probate_spartan.load_cache/read_index/save_cache directly (this verifier opens its
own httpx session via http_client.client(), not the sweep's Fetcher, so ReplayFetcher doesn't
apply here -- same mocking shape as test_newberry_probate.py/test_greenwood_probate.py use for
their own fetch() tests)."""
from __future__ import annotations

import asyncio

from foreclosure_scraper.verification.registry import discover
from foreclosure_scraper.verification.verifiers import probate_heir_spartan as P

SPARTAN_SOURCE = P.SOURCE


class _FakeClient:
    """A bare `object()` cannot be weakly referenced (TypeError) -- the real sweep's own
    client (a Fetcher/ReplayFetcher instance) is an ordinary class instance, which supports
    weakrefs by default, so tests need an equivalent stand-in, not a literal `object()`."""


def row(county="Newberry", case_number="2025ES3600381", **kw):
    r = {"state": "SC", "county": county, "source": "some_other_producer",
         "raw": {"probate": {"decedent": "ABELL, WILLIAM HENRY", "case_number": case_number,
                             "case_year": 2025, "court": f"{county} County Probate Court",
                             "party_type": "DEC", "source": SPARTAN_SOURCE}}}
    r.update(kw)
    return r


def run(r, client):
    return asyncio.run(P.verify(r, client))


# --- applies -------------------------------------------------------------------------------

def test_applies_only_to_sc_spartan_counties_with_a_real_case_number():
    assert P.applies(row())
    assert P.applies(row(county="Greenwood"))
    assert P.applies(row(county="Calhoun"))
    assert not P.applies(row(county="Richland"))     # not a Spartan tenant
    assert not P.applies(row(state="NC"))
    assert not P.applies(row(raw={"probate": {"source": "some_other_module", "case_number": "X"}}))
    assert not P.applies(row(raw={"probate": {"source": SPARTAN_SOURCE, "case_number": ""}}))
    assert not P.applies(row(raw={}))


def test_no_other_discovered_verifier_claims_the_same_spartan_rows():
    others = [v for v in discover() if v.signal == "probate_heir" and v.name != "probate_heir_spartan"]
    assert not any(v.safe_applies(row()) for v in others)


def test_case_identity_is_scoped_by_county_and_case_number():
    assert P.case_identity(row(county="Newberry", case_number="2025ES3600381")) != \
           P.case_identity(row(county="Greenwood", case_number="2025ES3600381"))


# --- verify: confirmed / stale / unconfirmed ------------------------------------------------

def _mock_index(monkeypatch, cases, error=None):
    """`cases` is either a flat set (same index for every county) or a {county: set} dict
    (a distinct per-county index, for cross-county isolation tests)."""
    per_county = cases if isinstance(cases, dict) else None

    async def _fake_fetch(county):
        idx = P._Index()
        if error:
            idx.error = error
        else:
            idx.cases = set(per_county.get(county, ()) if per_county is not None else cases)
        return idx
    monkeypatch.setattr(P, "_fetch_county_index", _fake_fetch)


def test_case_still_in_a_fresh_index_pull_is_confirmed(monkeypatch):
    _mock_index(monkeypatch, {"2025ES3600381", "2026ES3600410"})
    res = run(row(case_number="2025ES3600381"), _FakeClient())
    assert res.verdict == "confirmed" and res.verifier == "probate_heir_spartan"
    assert res.evidence["case_number"] == "2025ES3600381"
    assert res.evidence["county"] == "Newberry"


def test_case_removed_from_a_fresh_index_pull_is_stale_not_refuted(monkeypatch):
    _mock_index(monkeypatch, {"2026ES3600999"})   # the claimed case is no longer present
    res = run(row(case_number="2025ES3600381"), _FakeClient())
    assert res.verdict == "stale"
    assert res.evidence["reason"] == "not_in_current_index"


def test_a_different_countys_case_never_false_positives(monkeypatch):
    # the SAME case number is real in Newberry's index but NOT in Greenwood's
    _mock_index(monkeypatch, {"Newberry": {"2025ES3600381"}, "Greenwood": set()})
    res = run(row(county="Greenwood", case_number="2025ES3600381"), _FakeClient())
    assert res.verdict == "stale"
    res2 = run(row(county="Newberry", case_number="2025ES3600381"), _FakeClient())
    assert res2.verdict == "confirmed"


def test_missing_case_number_is_unconfirmed():
    res = run(row(case_number=""), _FakeClient())
    assert res.verdict == "unconfirmed" and res.evidence["reason"] == "missing_case_or_county"


def test_a_non_spartan_county_is_unconfirmed():
    res = run(row(county="Richland"), _FakeClient())
    assert res.verdict == "unconfirmed" and res.evidence["reason"] == "missing_case_or_county"


def test_an_index_fetch_error_is_unconfirmed_not_a_crash(monkeypatch):
    _mock_index(monkeypatch, set(), error="ConnectError: boom")
    res = run(row(), _FakeClient())
    assert res.verdict == "unconfirmed" and res.evidence["reason"] == "layer_unavailable"
    assert "boom" in res.evidence["error"]


# --- the per-(client, county) index is fetched once per run, shared across rows ------------
#
# The real sweep processes many rows inside ONE event loop per run (one asyncio.run(main())
# for the whole sweep, many sequential/concurrent verify() awaits inside it) -- these tests
# mirror that shape (multiple verify() calls inside one asyncio.run()), not two separate
# asyncio.run() calls, since a Task's own done-callback firing relative to a second, later,
# independently-created event loop is not a timing guarantee worth depending on or testing.

def _counting_fetch_factory(calls):
    async def _counting_fetch(county):
        calls.append(county)
        idx = P._Index()
        idx.cases = {"2025ES3600381"}
        return idx
    return _counting_fetch


def test_the_county_index_is_fetched_once_per_run_shared_across_rows(monkeypatch):
    calls = []
    monkeypatch.setattr(P, "_fetch_county_index", _counting_fetch_factory(calls))
    client = _FakeClient()

    async def _both():
        await P.verify(row(case_number="2025ES3600381"), client)
        await P.verify(row(case_number="2025ES3600381", county="Newberry"), client)

    asyncio.run(_both())
    assert calls == ["Newberry"]   # fetched exactly once, second row reused the cached index


def test_different_counties_get_independent_index_fetches(monkeypatch):
    calls = []
    monkeypatch.setattr(P, "_fetch_county_index", _counting_fetch_factory(calls))
    client = _FakeClient()

    async def _both():
        await P.verify(row(county="Newberry", case_number="2025ES3600381"), client)
        await P.verify(row(county="Greenwood", case_number="2025ES3600381"), client)

    asyncio.run(_both())
    assert sorted(calls) == ["Greenwood", "Newberry"]


def test_a_different_sweep_run_client_gets_a_fresh_fetch(monkeypatch):
    calls = []
    monkeypatch.setattr(P, "_fetch_county_index", _counting_fetch_factory(calls))
    run(row(case_number="2025ES3600381"), _FakeClient())   # run 1: a fresh client object
    run(row(case_number="2025ES3600381"), _FakeClient())   # run 2: a DIFFERENT fresh client object
    assert calls == ["Newberry", "Newberry"]   # not shared across different sweep runs


# --- GOVERNS -------------------------------------------------------------------------------

def test_governs_names_the_probate_heirs_scoring_bucket():
    assert P.GOVERNS == ("probate_heirs",)
