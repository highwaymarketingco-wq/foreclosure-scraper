"""Greenwood County SC probate estate leads (Spartan portal, reused via
enrichment_probate_spartan.py). Row shapes below match the real, live-confirmed
grid (fields read 2026-12-02 against scportal.hostedbyspartan.com/
GreenwoodPublicPortal -- see the module's own docstring); every case number and
name is made up.
"""
from __future__ import annotations

import asyncio

from foreclosure_scraper import enrichment_probate_spartan as spartan
from foreclosure_scraper.models import ListingType
from foreclosure_scraper.scrapers.counties_sc import greenwood_probate as mod

NOW = mod.datetime(2026, 12, 2)


# --- build_listing -----------------------------------------------------------

def test_row_becomes_an_estate_lead_for_the_decedent():
    li = mod.build_listing("2026ES2499001", "TESTPERSON, ALEXANDRA Q", now=NOW)
    assert li.listing_type == ListingType.ESTATE_LEAD
    assert (li.state, li.county, li.case_number) == ("SC", "Greenwood", "2026ES2499001")
    assert li.owner_name == "TESTPERSON, ALEXANDRA Q"
    assert li.sale_date is None            # standing condition, not a dated sale
    p = li.raw["probate"]
    assert p == {
        "decedent": "TESTPERSON, ALEXANDRA Q", "case_number": "2026ES2499001",
        "case_year": 2026, "court": "Greenwood County Probate Court",
        "party_type": "DEC", "source": spartan.SOURCE,
    }


def test_build_listing_handles_a_case_number_with_no_parseable_year():
    li = mod.build_listing("PROBATE-UNDATED-1", "SOMEBODY, PAT", now=NOW)
    assert li is not None and li.raw["probate"]["case_year"] is None
    assert "?" in li.description


def test_build_listing_drops_rows_missing_a_required_field():
    assert mod.build_listing("", "SOMEBODY, PAT", now=NOW) is None
    assert mod.build_listing("2026ES2499002", "", now=NOW) is None
    assert mod.build_listing("   ", "SOMEBODY, PAT", now=NOW) is None
    assert mod.build_listing("2026ES2499002", "   ", now=NOW) is None


def test_build_listing_strips_surrounding_whitespace():
    li = mod.build_listing("  2026ES2499003  ", "  SOMEBODY, PAT  ", now=NOW)
    assert li.case_number == "2026ES2499003" and li.owner_name == "SOMEBODY, PAT"


# --- filter_by_lookback --------------------------------------------------------

_ROWS = [
    ["2026ES2499010", "CURRENT, YEAR"],
    ["2025ES2499011", "LAST, YEAR"],
    ["2024ES2499012", "TWO, YEARSAGO"],
    ["1988ES2499013", "VERY, OLD"],
    ["UNDATED-CASE-99", "NO, YEAR"],
]


def test_filter_by_lookback_default_keeps_current_and_prior_year_only():
    kept = mod.filter_by_lookback(_ROWS, lookback_years=2, now=NOW)
    assert [c for c, _ in kept] == ["2026ES2499010", "2025ES2499011"]


def test_filter_by_lookback_widens_with_a_bigger_window():
    kept = mod.filter_by_lookback(_ROWS, lookback_years=3, now=NOW)
    assert [c for c, _ in kept] == ["2026ES2499010", "2025ES2499011", "2024ES2499012"]


def test_filter_by_lookback_always_drops_undated_case_numbers():
    for years in (1, 2, 3, 100):
        kept = mod.filter_by_lookback(_ROWS, lookback_years=years, now=NOW)
        assert "UNDATED-CASE-99" not in [c for c, _ in kept]


def test_filter_by_lookback_zero_or_negative_disables_filtering():
    kept = mod.filter_by_lookback(_ROWS, lookback_years=0, now=NOW)
    assert [c for c, _ in kept] == [c for c, _ in _ROWS]


# --- fetch(): cache reuse vs. fallback live fetch -----------------------------

def _complete_doc(rows):
    return {"fetched_on": "2026-12-01", "complete": True, "total": len(rows),
            "next_start": len(rows), "rows": rows, "requests": 1}


def test_fetch_reuses_a_fresh_complete_cache_without_any_network_call(monkeypatch):
    monkeypatch.delenv(mod.ENV_OFF, raising=False)
    doc = _complete_doc([["2026ES2499020", "ONE, ALPHA"], ["2025ES2499021", "TWO, BETA"]])
    monkeypatch.setattr(mod.spartan, "load_cache", lambda county: doc)

    def _boom(*a, **k):
        raise AssertionError("fetch() must not touch the network when the cache is fresh+complete")

    monkeypatch.setattr(mod, "client", _boom)
    rows = asyncio.run(mod.GreenwoodProbate().fetch())
    assert sorted(li.case_number for li in rows) == ["2025ES2499021", "2026ES2499020"]
    assert all(li.listing_type == ListingType.ESTATE_LEAD for li in rows)


class _Ctx:
    def __init__(self, http):
        self.http = http

    async def __aenter__(self):
        return self.http

    async def __aexit__(self, *a):
        return False


def test_fetch_falls_back_to_a_live_fetch_when_the_cache_is_missing(monkeypatch):
    monkeypatch.delenv(mod.ENV_OFF, raising=False)
    monkeypatch.setattr(mod.spartan, "load_cache", lambda county: None)
    fresh = _complete_doc([["2026ES2499030", "THREE, GAMMA"]])
    read_index_calls = []
    save_cache_calls = []

    async def _fake_read_index(http, base, cache, deadline):
        read_index_calls.append((base, cache))
        return fresh

    monkeypatch.setattr(mod.spartan, "read_index", _fake_read_index)
    monkeypatch.setattr(mod.spartan, "save_cache", lambda county, doc: save_cache_calls.append((county, doc)))
    monkeypatch.setattr(mod, "client", lambda *a, **kw: _Ctx(object()))

    rows = asyncio.run(mod.GreenwoodProbate().fetch())
    assert [li.case_number for li in rows] == ["2026ES2499030"]
    assert read_index_calls == [(spartan.PORTALS["Greenwood"], None)]
    assert save_cache_calls == [("Greenwood", fresh)]


def test_fetch_resumes_from_an_incomplete_cache_instead_of_discarding_it(monkeypatch):
    monkeypatch.delenv(mod.ENV_OFF, raising=False)
    half_built = {"fetched_on": "2026-12-01", "complete": False, "total": 500,
                  "next_start": 100, "rows": [["2026ES2499040", "FOUR, DELTA"]], "requests": 1}
    monkeypatch.setattr(mod.spartan, "load_cache", lambda county: half_built)
    passed_cache = []

    async def _fake_read_index(http, base, cache, deadline):
        passed_cache.append(cache)
        return _complete_doc([["2026ES2499040", "FOUR, DELTA"], ["2026ES2499041", "FIVE, EPSILON"]])

    monkeypatch.setattr(mod.spartan, "read_index", _fake_read_index)
    monkeypatch.setattr(mod.spartan, "save_cache", lambda county, doc: None)
    monkeypatch.setattr(mod, "client", lambda *a, **kw: _Ctx(object()))

    rows = asyncio.run(mod.GreenwoodProbate().fetch())
    assert passed_cache == [half_built]          # the half-built cache was handed in to resume, not dropped
    assert sorted(li.case_number for li in rows) == ["2026ES2499040", "2026ES2499041"]


def test_fetch_returns_empty_on_a_spartan_error_without_raising(monkeypatch):
    monkeypatch.delenv(mod.ENV_OFF, raising=False)
    monkeypatch.setattr(mod.spartan, "load_cache", lambda county: None)

    async def _boom(http, base, cache, deadline):
        raise spartan.SpartanError("portal error: simulated")

    monkeypatch.setattr(mod.spartan, "read_index", _boom)
    monkeypatch.setattr(mod, "client", lambda *a, **kw: _Ctx(object()))
    rows = asyncio.run(mod.GreenwoodProbate().fetch())
    assert rows == []


def test_fetch_dedupes_by_case_number(monkeypatch):
    monkeypatch.delenv(mod.ENV_OFF, raising=False)
    doc = _complete_doc([["2026ES2499050", "SIX, ZETA"], ["2026ES2499050", "SIX, ZETA"]])
    monkeypatch.setattr(mod.spartan, "load_cache", lambda county: doc)
    rows = asyncio.run(mod.GreenwoodProbate().fetch())
    assert len(rows) == 1


def test_fetch_honours_the_kill_switch(monkeypatch):
    monkeypatch.setenv(mod.ENV_OFF, "0")

    def _boom(*a, **k):
        raise AssertionError("a disabled scraper must never read the cache or the network")

    monkeypatch.setattr(mod.spartan, "load_cache", _boom)
    rows = asyncio.run(mod.GreenwoodProbate().fetch())
    assert rows == []


def test_fetch_defaults_to_a_two_year_lookback(monkeypatch):
    monkeypatch.delenv(mod.ENV_OFF, raising=False)
    monkeypatch.delenv(mod.LOOKBACK_YEARS_ENV, raising=False)
    # No datetime monkeypatch: like test_horry_probate's own lookback test, this
    # lets fetch() use the real wall clock and simply checks the filter stays
    # correct relative to whatever "now" really is.
    this_year = mod.datetime.utcnow().year
    doc = _complete_doc([
        [f"{this_year}ES2499060", "RECENT, ONE"],
        [f"{this_year - 5}ES2499061", "STALE, ONE"],
    ])
    monkeypatch.setattr(mod.spartan, "load_cache", lambda county: doc)
    rows = asyncio.run(mod.GreenwoodProbate().fetch())
    assert [li.case_number for li in rows] == [f"{this_year}ES2499060"]
