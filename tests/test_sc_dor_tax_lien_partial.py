"""counties_sc.sc_dor_tax_lien.ScDorTaxLienScraper.fetch(): confirms rows are
banked into self.partial as each (first, last) name-pair completes, not only
collected into a local list and converted/deduped at the very end.

Found 2026-12-17 (full-log error/timeout sweep): the real production log
showed a bare `scraper.timeout` (no salvage) hitting the full 1200s
timeout_s on the 150-pair sweep (15 last names x 10 first names, see the
module's own comment), discarding every row the sweep had already collected.
base_scraper.safe_run() only ever salvages `self.partial` on a timeout -- this
scraper never touched that attribute, building a local `all_rows` list
instead and only converting/deduping it into Listings after the whole
double loop finished. Same "built but unwired" shape as the fix already
landed tonight for wnc_rod_foreclosure_starts.py.

The fix moves the per-row dedup + `_row_to_listing` conversion inside the
loop, appending straight to `self.partial`, so a mid-sweep timeout now
salvages whatever pairs already completed instead of shipping 0.

Minimal fake Playwright chain (modeled on tests/test_nc_unclaimed_retry.py's
_install_fake_playwright, adapted for plain `playwright.async_api` instead of
`patchright.async_api` -- this module's own import is the plain one) -- just
enough to reach the double-loop; `_scrape_one_pair` itself is monkeypatched
directly, since faking its internal page interactions would test nothing
about this fix.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from foreclosure_scraper.scrapers.counties_sc import sc_dor_tax_lien as mod


class _FakePage:
    async def goto(self, *a, **kw):
        pass

    async def click(self, *a, **kw):
        pass

    async def wait_for_selector(self, *a, **kw):
        pass

    async def wait_for_timeout(self, *a, **kw):
        pass


class _FakeBrowser:
    def __init__(self, page):
        self._page = page

    async def new_page(self):
        return self._page

    async def close(self):
        pass


class _FakeChromium:
    def __init__(self, browser):
        self._browser = browser

    async def launch(self, **kw):
        return self._browser


class _FakePlaywrightCM:
    def __init__(self, pw):
        self._pw = pw

    async def __aenter__(self):
        return self._pw

    async def __aexit__(self, *exc):
        return False


def _install_fake_playwright(monkeypatch):
    page = _FakePage()
    browser = _FakeBrowser(page)
    chromium = _FakeChromium(browser)
    pw = SimpleNamespace(chromium=chromium)
    # `from playwright.async_api import async_playwright` is a LOCAL import
    # inside fetch(), resolved at call time -- patching the real module
    # attribute before that call is what redirects it here.
    monkeypatch.setattr("playwright.async_api.async_playwright", lambda: _FakePlaywrightCM(pw))


def _row(lien_id: str) -> dict:
    return {
        "lien_id": lien_id,
        "name1": f"TEST TAXPAYER {lien_id}",
        "county": "Richland",
        "address": "1 Main St, Columbia, SC 29201",
        "balance": "100.00",
        "date_filed": "01-Jan-2026",
    }


@pytest.mark.asyncio
async def test_rows_are_banked_into_self_partial_as_pairs_complete(monkeypatch):
    monkeypatch.setattr(mod, "_FIRST_NAMES", ("James", "Mary"))
    monkeypatch.setattr(mod, "_LAST_NAMES", ("Smith", "Jones"))
    _install_fake_playwright(monkeypatch)

    calls: list[tuple[str, str]] = []

    async def _fake_scrape_one_pair(page, first, last):
        calls.append((first, last))
        # One distinct lien per pair so each pair's contribution is visible.
        return [_row(f"L-{first}-{last}")]

    monkeypatch.setattr(mod, "_scrape_one_pair", _fake_scrape_one_pair)

    scraper = mod.ScDorTaxLienScraper()
    scraper.partial = []  # same default base_scraper.safe_run() sets before fetch()

    result = await scraper.fetch()

    assert len(calls) == 4  # 2 last x 2 first
    assert result is scraper.partial
    assert len(scraper.partial) == 4
    assert all(li.description for li in scraper.partial)


@pytest.mark.asyncio
async def test_a_mid_sweep_exception_still_leaves_earlier_pairs_banked(monkeypatch):
    monkeypatch.setattr(mod, "_FIRST_NAMES", ("James", "Mary"))
    monkeypatch.setattr(mod, "_LAST_NAMES", ("Smith", "Jones"))
    _install_fake_playwright(monkeypatch)

    calls: list[tuple[str, str]] = []

    async def _fake_scrape_one_pair(page, first, last):
        calls.append((first, last))
        if len(calls) == 3:
            raise RuntimeError("simulated transient failure on the 3rd pair")
        return [_row(f"L-{first}-{last}")]

    monkeypatch.setattr(mod, "_scrape_one_pair", _fake_scrape_one_pair)

    scraper = mod.ScDorTaxLienScraper()
    scraper.partial = []

    result = await scraper.fetch()

    # fetch()'s own outer try/except logs and swallows the failure (matching
    # the pre-existing sc_dor_lien.fetch_failed handling) rather than losing
    # everything banked before it -- this is exactly what lets base_scraper
    # salvage a real mid-sweep asyncio.TimeoutError the same way.
    assert len(calls) == 3
    assert result is scraper.partial
    assert len(scraper.partial) == 2  # the 2 pairs that completed before the 3rd raised


@pytest.mark.asyncio
async def test_duplicate_lien_ids_across_pairs_are_still_deduped(monkeypatch):
    monkeypatch.setattr(mod, "_FIRST_NAMES", ("James", "Mary"))
    monkeypatch.setattr(mod, "_LAST_NAMES", ("Smith",))
    _install_fake_playwright(monkeypatch)

    async def _fake_scrape_one_pair(page, first, last):
        # Same lien_id surfaces under both first-name searches (a real DOR
        # search can return the same person for more than one query) --
        # confirms the per-row seen_ids dedup still works now that it runs
        # inside the loop instead of after it.
        return [_row("SHARED-LIEN")]

    monkeypatch.setattr(mod, "_scrape_one_pair", _fake_scrape_one_pair)

    scraper = mod.ScDorTaxLienScraper()
    scraper.partial = []

    result = await scraper.fetch()

    assert result is scraper.partial
    assert len(scraper.partial) == 1
