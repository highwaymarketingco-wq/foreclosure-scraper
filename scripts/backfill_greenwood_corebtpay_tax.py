#!/usr/bin/env python3
"""One-time/repeatable backfill: run the REAL, unmodified GreenwoodCorebtpayDelinquentTax
scraper and land its Greenwood County SC delinquent real-property tax roll onto the
already-published board.

WHY THIS EXISTS (2026-11-29). `src/foreclosure_scraper/scrapers/counties_sc/greenwood_
corebtpay_delinquent_tax.py` was built and verified live 2026-09-30 (a full 676-prefix
A-Z x A-Z sweep of greenwoodco.corebtpay.com, with real anti-truncation/page-cap-deepening
logic -- see that module's own docstring) but has never landed meaningfully on the board:
confirmed live, only 3 of 1,303 Greenwood SC board rows carry any `tax_owed` data. Traced
this to a broader finding (see project memory standing-scraper-orchestration-gap): the full
233-scraper registry run that would normally invoke this scraper is gated behind an
interactive Mac popup (scripts/prompt_run.sh) a human has declined 18 consecutive times
since 2026-09-22 -- not a vendor wall, not a code bug, just an orphaned-by-choice scraper.
Same fix pattern as every other backfill in this project: run the real scraper directly,
dedupe against the existing board, patch matches / append genuinely new rows.

THIS IS A SLOW, MULTI-HOUR RUN BY DESIGN. The module's own pacing (_PACE_S=3.0s on top of
an observed ~10s server response time) across up to 676 base prefixes (more if any prefix
hits the 5,000-row page cap and needs deepening into 26 three-letter children) means a full
sweep is on the order of 2+ hours, plus a second bill-detail pass. Run this in the
background; do not block a loop cycle waiting on it.

Mirrors scripts/backfill_union_delinquent_tax.py's pattern exactly: lock held ONLY around
the final board write, never around the scrape itself (the scrape is pure network I/O
against a vendor that has nothing to do with this project's own board file, so holding the
lock across it would starve every sibling backfill for the whole multi-hour duration).

CRITICAL FIX 2026-11-30: a ~27-HOUR real run scraped 41,496 accounts successfully, then
crashed with an UNHANDLED BoardLoadTooLarge exception at the write step (this script never
had --allow-large support, unlike every sibling backfill script) -- losing the entire
in-memory scrape (this module caches nothing to disk; `new_rows` existed only in the dead
process's memory). Fixed two ways: (1) --allow-large / BOARD_PATCH_ALLOW_LARGE=1 support,
checked gracefully via board_patch_size_state() BEFORE calling patch_existing_rows(), so a
too-large board now prints a clear message and exits 1 instead of crashing; (2) the scraped
rows are now ALWAYS dumped to --cache-file (default docs/handoff/greenwood_corebtpay_scrape_
cache.json) immediately after scraping, before any board interaction at all -- and --from-
cache <path> re-runs the classify+write step against a previously-saved dump, skipping the
expensive live scrape entirely, so a future write-step failure (board lock timeout, size
ceiling, anything) can be recovered from without repeating a 27-hour scrape.

SECOND CRITICAL FIX 2026-11-30 (same day, after the ABOVE fix still wasn't enough): an 8+ hour
run accumulated 239,897 real rows in the scraper's own `self.partial` (updated incrementally
after every prefix via the scraper's own `on_progress` callback -- see
GreenwoodCorebtpayDelinquentTax.fetch()'s `_tracking_progress` closure), then the VM's root
disk filled completely (unrelated incident, see project_vm_disk_full_incident_2026-11-30.md)
and the process died silently with NO cache file ever written -- because the fix above only
saves AFTER `await scraper.fetch()` fully returns, and `fetch()` itself never returns until
BOTH the prefix sweep AND a second, separate, sequential bill-detail GET pass (one request per
unique account -- for 239,897+ accounts, this pass alone is almost certainly the majority of
the multi-hour wall-clock time) have both finished. All 239,897 rows were lost with nothing to
resume from, a second time. Fixed by polling the scraper's OWN `self.partial` attribute on a
timer WHILE the scrape runs (not by changing the scraper class itself, which stays untouched
and "real, unmodified" per this script's own design intent) -- `_fetch_new()` now launches
`scraper.fetch()` as a background asyncio task and a sibling checkpoint loop saves
`scraper.partial` to --cache-file every CHECKPOINT_S seconds (default 300) until the fetch task
finishes, so a kill or crash at ANY point loses at most one checkpoint interval's worth of
progress, not the entire run. The bill-detail pass's per-account progress is NOT separately
checkpointed (the scraper class has no hook for it), so rows mid-detail-pass checkpoint without
their situs/legal-description fields until the NEXT checkpoint or the final save picks them up
-- a real but minor gap, not worth modifying the scraper class to close.

Usage:
    python scripts/backfill_greenwood_corebtpay_tax.py --dry-run   # still scrapes live, just
                                                                     skips the board write
    python scripts/backfill_greenwood_corebtpay_tax.py --allow-large
    python scripts/backfill_greenwood_corebtpay_tax.py --from-cache docs/handoff/greenwood_corebtpay_scrape_cache.json --allow-large
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import os
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))

from foreclosure_scraper.board_stream import iter_board_rows  # noqa: E402
from foreclosure_scraper.models import Listing  # noqa: E402
from foreclosure_scraper.scrapers.counties_sc.greenwood_corebtpay_delinquent_tax import (  # noqa: E402
    GreenwoodCorebtpayDelinquentTax,
)
from foreclosure_scraper.web_artifact import (  # noqa: E402
    _APPEND_SIG_FIELDS, BoardChangedSinceLoad, BoardLockBusy, append_new_rows, board_lock,
    board_patch_size_state, patch_existing_rows,
)

_DEFAULT_CACHE = REPO / "docs" / "handoff" / "greenwood_corebtpay_scrape_cache.json"
_RACE_RETRY_LIMIT = 10
#: how often the checkpoint loop snapshots scraper.partial to --cache-file while fetch() is
#: still running (see the module docstring's "SECOND CRITICAL FIX" note).
CHECKPOINT_S = float(os.getenv("GREENWOOD_CHECKPOINT_S", "300"))


def _is_greenwood_sc(rec: dict) -> bool:
    county = str(rec.get("county") or "").replace(" County", "").strip().lower()
    state = str(rec.get("state") or "").upper()
    return county == "greenwood" and state == "SC"


async def _checkpoint_loop(scraper: GreenwoodCorebtpayDelinquentTax, cache_file: Path) -> None:
    """Saves scraper.partial to cache_file every CHECKPOINT_S seconds until cancelled (the
    caller cancels this once scraper.fetch() itself returns). A crash/kill at any point loses
    at most one interval's progress instead of the whole run -- see the module docstring's
    "SECOND CRITICAL FIX" note. Never raises: a failed checkpoint is logged and retried next
    tick, it must not take down the real scrape task alongside it."""
    while True:
        await asyncio.sleep(CHECKPOINT_S)
        partial = getattr(scraper, "partial", None)
        if not partial:
            continue
        try:
            _save_cache(list(partial), cache_file)
        except Exception as exc:  # noqa: BLE001 - a checkpoint failure must not kill the scrape
            print(f"checkpoint save FAILED (will retry in {CHECKPOINT_S:.0f}s): {exc}",
                  flush=True)


async def _fetch_new(cache_file: Path) -> list[Listing]:
    scraper = GreenwoodCorebtpayDelinquentTax()
    checkpoint = asyncio.create_task(_checkpoint_loop(scraper, cache_file))
    try:
        rows = list(await scraper.fetch())
    finally:
        checkpoint.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await checkpoint
    print(f"scraper outcome={getattr(scraper, 'last_outcome', None)} "
          f"reason={getattr(scraper, 'last_reason', None)!r}")
    return rows


def _save_cache(rows: list[Listing], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps([r.model_dump(mode="json") for r in rows]))
    tmp.replace(path)
    print(f"cached {len(rows):,} scraped rows -> {path} "
          f"({path.stat().st_size / 1e6:.1f} MB) -- safe to re-run the write step from this "
          f"file via --from-cache if anything below fails.", flush=True)


def _load_cache(path: Path) -> list[Listing]:
    rows = [Listing.model_validate(d) for d in json.loads(path.read_text())]
    print(f"loaded {len(rows):,} rows from cache {path}", flush=True)
    return rows


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--allow-large", action="store_true")
    ap.add_argument("--cache-file", type=Path, default=_DEFAULT_CACHE,
                     help="Where the live scrape's rows are dumped before any board write "
                          "(default docs/handoff/greenwood_corebtpay_scrape_cache.json).")
    ap.add_argument("--from-cache", type=Path, default=None,
                     help="Skip the live scrape entirely and classify+write from a "
                          "previously-saved --cache-file dump instead (recovery path).")
    args = ap.parse_args()

    if args.from_cache:
        new_rows = _load_cache(args.from_cache)
    else:
        new_rows = asyncio.run(_fetch_new(args.cache_file))
        print(f"scraped: {len(new_rows):,} Greenwood County SC delinquent tax accounts")
        if not new_rows:
            print("nothing scraped (blocked, page shape changed, or a genuine zero-row answer) "
                  "-- aborting without touching the board.")
            return 1
        # Final save always overwrites whatever the checkpoint loop last wrote, with the
        # complete, fully-aggregated (bill-detail-enriched) result.
        _save_cache(new_rows, args.cache_file)

    tax_owed = sum(1 for r in new_rows if isinstance(r.raw, dict) and r.raw.get("tax_owed"))
    total_owed = sum((r.raw or {}).get("tax_owed", {}).get("balance", 0.0) or 0.0
                      for r in new_rows if isinstance(r.raw, dict))
    print(f"with raw['tax_owed']: {tax_owed:,}")
    print(f"combined balance across all scraped accounts: ${total_owed:,.2f}")

    docs_dir = REPO / "docs"
    existing_keys: dict[str, dict] = {}
    for rec in iter_board_rows(docs_dir / "listings.json.gz"):
        if not _is_greenwood_sc(rec):
            continue
        li = Listing.model_construct(**{k: rec.get(k) for k in _APPEND_SIG_FIELDS if k in rec})
        try:
            existing_keys[li.dedupe_key()] = rec
        except Exception:  # noqa: BLE001 - a malformed existing row is simply not a merge target
            continue
    print(f"\nexisting Greenwood County SC dedupe_keys already on board: {len(existing_keys):,}")

    patches: dict[str, dict] = {}
    appends: list[Listing] = []
    seen_this_run: set[str] = set()
    for li in new_rows:
        try:
            key = li.dedupe_key()
        except Exception:  # noqa: BLE001
            continue
        if key in seen_this_run:
            continue
        seen_this_run.add(key)
        if key in existing_keys:
            patches[key] = {"raw": li.raw}
        else:
            appends.append(li)

    print(f"\nclassified {len(new_rows):,} fresh Greenwood County SC tax-roll accounts:")
    print(f"  merge into an EXISTING board row (patch): {len(patches):,}")
    print(f"  genuinely NEW board rows (append):        {len(appends):,}")

    if args.dry_run:
        print("\nDRY RUN -- nothing written.")
        return 0

    patch_size = board_patch_size_state(docs_dir)
    if not patch_size["ok"] and not args.allow_large:
        print(f"\nREFUSING (patch): {patch_size['reason']}. Re-run with --allow-large.")
        return 1
    if args.allow_large:
        os.environ["BOARD_PATCH_ALLOW_LARGE"] = "1"
        os.environ["BOARD_APPEND_ALLOW_LARGE"] = "1"

    for attempt in range(1, _RACE_RETRY_LIMIT + 1):
        try:
            with board_lock(REPO, owner="greenwood_corebtpay_tax_backfill", wait=3600, poll=10):
                if patches:
                    pstats = patch_existing_rows(
                        patches, {"greenwood_corebtpay_patch": len(patches)}, docs_dir=docs_dir)
                    print("patch_existing_rows:", pstats, flush=True)
                if appends:
                    astats = append_new_rows(
                        appends, {"greenwood_corebtpay_append": len(appends)}, docs_dir=docs_dir)
                    print("append_new_rows:", astats, flush=True)
            break
        except (BoardChangedSinceLoad, BoardLockBusy) as exc:
            if attempt == _RACE_RETRY_LIMIT:
                print(f"{type(exc).__name__} {_RACE_RETRY_LIMIT}x in a row, giving up: {exc}. "
                      f"Re-run with --from-cache {args.cache_file} once contention clears.",
                      flush=True)
                raise
            print(f"{type(exc).__name__} (attempt {attempt}/{_RACE_RETRY_LIMIT}), "
                  f"retrying...", flush=True)
            time.sleep(5)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
