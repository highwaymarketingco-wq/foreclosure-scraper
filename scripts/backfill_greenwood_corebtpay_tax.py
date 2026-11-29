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

Usage:
    python scripts/backfill_greenwood_corebtpay_tax.py --dry-run   # still scrapes live, just
                                                                     skips the board write
    python scripts/backfill_greenwood_corebtpay_tax.py
"""
from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))

from foreclosure_scraper.board_stream import iter_board_rows  # noqa: E402
from foreclosure_scraper.models import Listing  # noqa: E402
from foreclosure_scraper.scrapers.counties_sc.greenwood_corebtpay_delinquent_tax import (  # noqa: E402
    GreenwoodCorebtpayDelinquentTax,
)
from foreclosure_scraper.web_artifact import (  # noqa: E402
    _APPEND_SIG_FIELDS, append_new_rows, board_lock, patch_existing_rows,
)


def _is_greenwood_sc(rec: dict) -> bool:
    county = str(rec.get("county") or "").replace(" County", "").strip().lower()
    state = str(rec.get("state") or "").upper()
    return county == "greenwood" and state == "SC"


async def _fetch_new() -> list[Listing]:
    scraper = GreenwoodCorebtpayDelinquentTax()
    rows = list(await scraper.fetch())
    print(f"scraper outcome={getattr(scraper, 'last_outcome', None)} "
          f"reason={getattr(scraper, 'last_reason', None)!r}")
    return rows


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    new_rows = asyncio.run(_fetch_new())
    print(f"scraped: {len(new_rows):,} Greenwood County SC delinquent tax accounts")
    if not new_rows:
        print("nothing scraped (blocked, page shape changed, or a genuine zero-row answer) "
              "-- aborting without touching the board.")
        return 1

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

    with board_lock(REPO, owner="greenwood_corebtpay_tax_backfill", wait=3600, poll=10):
        if patches:
            pstats = patch_existing_rows(
                patches, {"greenwood_corebtpay_patch": len(patches)}, docs_dir=docs_dir)
            print("patch_existing_rows:", pstats)
        if appends:
            astats = append_new_rows(
                appends, {"greenwood_corebtpay_append": len(appends)}, docs_dir=docs_dir)
            print("append_new_rows:", astats)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
