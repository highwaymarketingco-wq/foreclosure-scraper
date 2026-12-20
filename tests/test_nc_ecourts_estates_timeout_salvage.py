"""counties_nc.nc_ecourts_estates — timeout-salvage for the HTTP Smart Search path.

See HANDOFF item 143: `_http_collect()` used to accumulate every county's rows in
a purely local list and only touch `self.partial` once the whole multi-county
loop returned. Because it runs on a worker thread via `asyncio.to_thread()` in
`fetch()`, `base_scraper.safe_run()`'s own `timeout_s` can only cancel *waiting*
on that thread, not the thread itself -- Python has no way to force-kill a
running thread -- so a timeout mid-sweep discarded every county already
collected, not just the one in flight. This was found live on 2026-12-20 running
the real ~100-county NC eCourts estates footprint (lost 66 counties' worth of
real rows to exactly this).

Fixed by merging each county's rows into `self.partial` as soon as that county
finishes, mirroring `scrapers/national/sc_public_index.py`'s own fix for the
identical failure shape (that module hit the same `asyncio.wait_for`/thread
cancellation interaction on 2026-09-25).

These tests exercise the real `safe_run()` + `asyncio.to_thread()` +
`asyncio.wait_for()` machinery end to end (not just `_http_collect()` in
isolation), because that interaction -- not the per-county row parsing -- is
exactly what broke in the live run. `tyler_nc_smartsearch.open_session()` /
`enumerate_county()` are monkeypatched so no network or 2Captcha calls happen;
each fake county takes a few hundredths of a second, real wall-clock time, so a
genuine `asyncio` timeout fires mid-loop without making the test slow.
"""
from __future__ import annotations

import asyncio
import time

from foreclosure_scraper.base_scraper import OUTCOME_OK, OUTCOME_PARTIAL
from foreclosure_scraper.scrapers.counties_nc.nc_ecourts_estates import NCECourtsEstates
import foreclosure_scraper.tyler_nc_smartsearch as tss


class _FakeSession:
    pass


def _hit(case_number: str, county: str) -> dict:
    return {
        "caseNumber": case_number,
        "caseType": "Decedents' Estate - Full Administration",
        "location": f"{county} Clerk of Superior Court",
        "status": "Pending",
        "filed": "12/18/2026",
        "style": f"IN THE MATTER OF THE ESTATE OF Test Decedent {case_number}",
    }


def _patch_tyler(monkeypatch, county_delay_s: float):
    """Fake WAF-clear (instant) + fake per-county search that takes
    `county_delay_s` real wall-clock seconds and returns one real hit."""

    def _fake_open_session(*a, **kw):
        return _FakeSession()

    def _fake_enumerate_county(sess, county, start, end, **kw):
        time.sleep(county_delay_s)
        return [_hit(f"26E{abs(hash(county)) % 1000000:06d}-000", county)], []

    monkeypatch.setattr(tss, "open_session", _fake_open_session)
    monkeypatch.setattr(tss, "enumerate_county", _fake_enumerate_county)


def _run_scoped(monkeypatch, scraper: NCECourtsEstates, counties: list[str]):
    monkeypatch.delenv("NC_ECOURTS_SKIP", raising=False)
    monkeypatch.delenv("NC_ESTATES_NO_HTTP", raising=False)
    monkeypatch.setenv("NC_ESTATES_COUNTIES", ",".join(counties))
    monkeypatch.setenv("NC_ESTATES_LOOKBACK_DAYS", "30")
    return asyncio.run(scraper.safe_run())


def test_timeout_mid_sweep_salvages_already_completed_counties(monkeypatch):
    """Reproduces the real incident: a sweep long enough to hit timeout_s
    partway through must still ship the counties already collected, not
    come back empty. Before the fix this returned 0 rows."""
    counties = ["Mecklenburg", "Wake", "Guilford", "NewHanover", "Yancey"]
    _patch_tyler(monkeypatch, county_delay_s=0.4)

    scraper = NCECourtsEstates()
    # Room for ~1 county plus a generous margin for thread/executor startup
    # jitter, nowhere near all 5 -- forces a genuine mid-sweep
    # asyncio.TimeoutError inside safe_run(), exactly like tonight's run.
    scraper.timeout_s = 0.7

    results = _run_scoped(monkeypatch, scraper, counties)

    assert len(results) >= 1, (
        "timeout discarded everything collected before the cutoff -- "
        "this is the bug HANDOFF item 143 documents and this fix closes"
    )
    assert len(results) < len(counties), "test is supposed to time out before every county finishes"
    assert scraper.last_outcome == OUTCOME_PARTIAL
    assert "timeout" in scraper.last_reason.lower()
    for li in results:
        assert li.case_number
        assert li.county


def test_full_sweep_without_timeout_returns_every_county_deduped(monkeypatch):
    """Control: with enough timeout_s for every county, the fix must not
    change the happy-path result -- no double-counting from merging into
    self.partial both incrementally (per county) and again at the end."""
    counties = ["Mecklenburg", "Wake", "Guilford"]
    _patch_tyler(monkeypatch, county_delay_s=0.01)

    scraper = NCECourtsEstates()
    scraper.timeout_s = 30.0

    results = _run_scoped(monkeypatch, scraper, counties)

    assert len(results) == len(counties)
    assert scraper.last_outcome == OUTCOME_OK
    case_numbers = {li.case_number for li in results}
    assert len(case_numbers) == len(counties), (
        "duplicate rows -- incremental per-county salvage double-counted on the happy path"
    )
    counties_seen = {li.county for li in results}
    assert counties_seen == set(counties)
