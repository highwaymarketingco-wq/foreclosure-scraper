#!/usr/bin/env python3
"""Scrape a named set of sources into a new hand-off directory. Nothing else.

No board read or write, no enrichment, no git. NO_BROWSER_NO_SOLVER is always on, and sources
whose module drives a browser or solver are skipped before they start. Sources run one at a
time. The full run ingests the result with national.stealth_handoff and HANDOFF_FILE.

    python scripts/scrape_batch.py --slugs-file batch_a.txt --out data/batches/a
    HANDOFF_FILE=data/batches/a/stealth_leads:data/batches/b/stealth_leads ...

The manifest's by_source records, per source, what was read in full (run_coverage.py).
A source that refused (BLOCKED) goes on the rest list: do not run it again from any machine.
"""
from __future__ import annotations

import argparse
import asyncio
import inspect
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

os.environ["NO_BROWSER_NO_SOLVER"] = "1"   # before any foreclosure_scraper import
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from foreclosure_scraper import no_browser_guard as guard  # noqa: E402
from foreclosure_scraper import stealth_handoff_store as store  # noqa: E402
from foreclosure_scraper.http_client import take_refusal_signal  # noqa: E402
from foreclosure_scraper.scrapers._registry import all_scrapers  # noqa: E402
from foreclosure_scraper.source_split import needs_mac  # noqa: E402

_SOLVER_IMPORT = re.compile(
    r"^\s*(from|import)\s.*(2captcha|capsolver|recaptcha|waf_oss|waf_token|math_captcha|awswaf|"
    r"playwright|patchright|nodriver)", re.M)


def skip_reason(scraper) -> str:
    """Why this source must not run here, or ""."""
    if scraper.slug == "national.stealth_handoff":
        return "reads a hand-off, scrapes nothing"
    if needs_mac(scraper):
        return "needs a browser or the Mac"
    try:
        src = inspect.getsource(inspect.getmodule(type(scraper)))
    except (OSError, TypeError):
        return "module source unreadable"
    return "imports a browser or CAPTCHA solver" if _SOLVER_IMPORT.search(src) else ""


async def run_batch(scrapers: list, out: Path) -> dict:
    lines_by_slug: dict[str, list[str]] = {}
    run_log: list[dict] = []
    for s in scrapers:
        reason = skip_reason(s)
        if reason:
            run_log.append({"slug": s.slug, "count": 0, "outcome": "SKIPPED", "reason": reason})
            print(f"  {s.slug}: skipped ({reason})", flush=True)
            continue
        rows = list(await s.safe_run())
        # Refused after some rows: safe_run says OK then, so it is read off the block signal.
        refused = take_refusal_signal()
        outcome = "PARTIAL" if refused and s.last_outcome == "OK" else s.last_outcome
        for li in rows:
            li.source = li.source or s.slug
        lines_by_slug[s.slug] = [li.model_dump_json() for li in rows]
        entry = {"slug": s.slug, "count": len(rows), "outcome": outcome,
                 "reason": s.last_reason or (f"refused after some rows: {refused}" if refused else ""),
                 "refused": bool(refused), "expected_min": s.expected_min_count,
                 "row_sources": sorted({li.source for li in rows}),
                 "blocked": s.slug in guard.blocked_sources}
        run_log.append(entry)
        print(f"  {s.slug}: {len(rows)} ({outcome}, expected >= {s.expected_min_count})"
              + (" browser/solver step refused" if entry["blocked"] else ""), flush=True)
    meta = {"generated_at": datetime.now(timezone.utc).isoformat(), "host": os.uname().nodename,
            "sources_run": len(run_log), "by_source": run_log}
    return store.write_sharded(out, meta, lines_by_slug, remove_legacy=False)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--slugs", default="", help="comma-separated exact slugs")
    ap.add_argument("--slugs-file", help="one exact slug per line, # comments")
    ap.add_argument("--out", required=True, type=Path, help="new batch directory")
    args = ap.parse_args(argv)
    want = [s.strip() for s in args.slugs.split(",") if s.strip()]
    if args.slugs_file:
        want += [ln.split("#")[0].strip() for ln in Path(args.slugs_file).read_text().splitlines()
                 if ln.split("#")[0].strip()]
    if not want:
        ap.error("name the sources: --slugs or --slugs-file")
    out = args.out.resolve()
    if out == ROOT / "docs" or ROOT / "docs" in out.parents:
        ap.error("--out must not be inside docs/")
    if store.shard_dir(out).exists():
        ap.error(f"{out} already holds a batch: use a new directory")
    by_slug = {s.slug: s for s in all_scrapers()}
    unknown = sorted(set(want) - set(by_slug))
    if unknown:
        ap.error(f"unknown or unloadable slugs: {unknown}")
    # payer names (private, payment_history.py) stay beside the batch, so they travel with it
    os.environ.setdefault("PAYMENT_HISTORY_DIR", str(out / "payment_history"))
    manifest = asyncio.run(run_batch([by_slug[s] for s in dict.fromkeys(want)], out))
    refused = [e["slug"] for e in manifest["by_source"] if e["outcome"] == "BLOCKED" or e.get("refused")]
    print(f"wrote {manifest['lead_count']} leads to {store.shard_dir(out)}")
    print(f"rest list (refused, do not retry anywhere): {refused or 'none'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
