"""Staged full run: no browser or solver, scrape-only batches, age only what ran."""
import asyncio
import json
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path

from foreclosure_scraper.board_persist import merge_prior_board
from foreclosure_scraper.run_coverage import ran_ok_sources

ROOT = Path(__file__).resolve().parents[1]


def _py(code: str, guard: str) -> subprocess.CompletedProcess:
    env = {**os.environ, "NO_BROWSER_NO_SOLVER": guard, "PYTHONPATH": str(ROOT / "src")}
    return subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True,
                          timeout=240)


GUARDED = """
import asyncio, importlib, socket, subprocess
import foreclosure_scraper
from foreclosure_scraper.no_browser_guard import BrowserOrSolverBlocked as B
from foreclosure_scraper.render import fetch_rendered
def refused(f):
    try:
        f()
    except B:
        return True
    return False
for name in ("playwright.async_api", "patchright", "nodriver", "scrapling.fetchers",
             "foreclosure_scraper.enrichment_2captcha", "foreclosure_scraper.tyler_waf_token",
             "foreclosure_scraper.enrichment_waf_oss", "foreclosure_scraper._vendor.awswaf"):
    assert refused(lambda: importlib.import_module(name)), name
assert refused(lambda: asyncio.run(fetch_rendered("http://127.0.0.1:9/")))
assert refused(lambda: subprocess.run(["chromium", "--version"]))
assert refused(lambda: socket.getaddrinfo("2captcha.com", 443))
import foreclosure_scraper.main          # the full run still imports
print("OK")
"""


def test_guard_raises_and_main_still_imports():
    p = _py(GUARDED, "1")
    assert p.returncode == 0, p.stderr[-3000:]


def test_guard_off_leaves_imports_alone():
    p = _py("import foreclosure_scraper, sys; "
            "assert not any(type(f).__module__ == 'foreclosure_scraper.no_browser_guard' for f in sys.meta_path)", "")
    assert p.returncode == 0, p.stderr[-2000:]


def test_only_complete_reads_count_as_ran():
    def e(slug, count=10, outcome="OK", **kw):
        return {"slug": slug, "count": count, "outcome": outcome, **kw}
    got = ran_ok_sources([
        e("good"), e("zero", 0), e("part", outcome="PARTIAL"), e("short", 3, expected_min=50),
        e("refused", blocked=True), e("two", row_sources=["shared", "two"]),
        e("broke", 0, "ERROR", row_sources=[]), e("shared", 0, "BLOCKED")])
    assert got == {"good", "two"}


def _row(source, n):
    return {"source": source, "state": "NC", "county": "Burke", "address": f"{n} Elm St",
            "parcel_id": f"12345678{n}", "source_url": f"https://x/{source}/{n}", "raw": {}}


def test_partial_run_does_not_age_other_sources(tmp_path):
    (tmp_path / "listings.json").write_text(json.dumps([_row("ran", 1), _row("skipped", 2)]))
    kept, stats = merge_prior_board([], tmp_path, now=datetime(2026, 12, 24),
                                    ran_ok_sources={"ran"})
    by = {li.source: li for li in kept}
    assert by["ran"].auction_status == "presumed_withdrawn"
    assert by["skipped"].auction_status is None and "pulled_sale" not in by["skipped"].raw
    assert stats["prior_only_kept_source_not_run"] == 1


def test_scrape_batch_writes_only_its_handoff(tmp_path, monkeypatch):
    sys.path.insert(0, str(ROOT / "scripts"))
    before = os.environ.get("NO_BROWSER_NO_SOLVER")
    try:
        import scrape_batch
    finally:
        if before is None:
            os.environ.pop("NO_BROWSER_NO_SOLVER", None)
    from foreclosure_scraper.models import Listing

    class Fake:
        slug, expected_min_count = "test.fake", 1
        last_outcome, last_reason = "OK", ""

        async def safe_run(self):
            return [Listing.model_validate({**_row("", 3), "source": "test.fake"})]

    monkeypatch.setattr(scrape_batch, "skip_reason", lambda s: "")  # Fake lives in this file
    m = asyncio.run(scrape_batch.run_batch([Fake()], tmp_path))
    assert m["lead_count"] == 1 and ran_ok_sources(m["by_source"]) == {"test.fake"}
    assert sorted(p.name for p in tmp_path.iterdir()) == ["stealth_leads"]
