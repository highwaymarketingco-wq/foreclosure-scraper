#!/usr/bin/env python3
"""Landing script for NCECourtsLisPendens -- a direct fetch + board-append run,
for landing a fix's results without waiting on the next full-pipeline run.

WHY THIS EXISTS. 2026-12-17: the scraper's own pagination had a stale internal
time budget (see nc_ecourts_lis_pendens.py's `_budget` comment and the commit
that fixed it) that was silently discarding ~60% of its available corpus every
run. The fix is a correctness change to an existing, already-scheduled scraper
-- not a new source and not a concurrency change -- so the normal path is for
the next full-pipeline run to pick it up automatically. This script exists only
to land that corrected output onto the board now, without waiting for that.

Unlike land_nc_its_public_tax.py, there is no per-county scoping env var here:
NCECourtsLisPendens already covers all 100 NC counties in one combined,
paginated query, so one call to fetch() is the whole run.

BOARD I/O: one streaming read-only pass (board_stream.iter_board_rows()) to
build the existing-keys set; board_lock() wraps ONLY the final append_new_rows()
write, real absolute repo path. Never load_board().

    python scripts/land_nc_ecourts_lis_pendens.py --dry-run
    BOARD_APPEND_ALLOW_LARGE=1 python scripts/land_nc_ecourts_lis_pendens.py --allow-large
"""
from __future__ import annotations

import argparse
import asyncio
import os
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--allow-large", action="store_true")
    args = ap.parse_args()

    from foreclosure_scraper.board_stream import iter_board_rows
    from foreclosure_scraper.models import Listing
    from foreclosure_scraper.scrapers.counties_nc.nc_ecourts_lis_pendens import (
        NCECourtsLisPendens,
    )
    from foreclosure_scraper.web_artifact import (
        append_new_rows, board_lock, board_patch_size_state,
    )

    docs_dir = REPO / "docs"
    if not args.dry_run:
        size_state = board_patch_size_state(docs_dir)
        if not size_state["ok"] and not args.allow_large:
            print(f"REFUSING: {size_state['reason']}. Re-run with --allow-large.")
            return 1
        if args.allow_large:
            os.environ["BOARD_PATCH_ALLOW_LARGE"] = "1"
            os.environ["BOARD_APPEND_ALLOW_LARGE"] = "1"

    print("fetching NCECourtsLisPendens (full 100-county corpus)...")
    s = NCECourtsLisPendens()
    listings = asyncio.run(s.safe_run())
    print(f"outcome={s.last_outcome} reason={s.last_reason!r} classified={len(listings)}")
    if not listings:
        print("nothing to land.")
        return 0

    print("checking against existing board for already-known keys...")
    existing_keys: set[str] = set()
    for rec in iter_board_rows(docs_dir / "listings.json.gz"):
        light = Listing.model_construct(**{
            k: rec.get(k) for k in
            ("state", "county", "parcel_id", "street_address", "zip_code",
             "case_number", "source_url", "listing_type")
        })
        try:
            existing_keys.add(light.dedupe_key())
        except Exception:  # noqa: BLE001
            continue

    new_listings = []
    seen: set[str] = set()
    for li in listings:
        try:
            key = li.dedupe_key()
        except Exception:  # noqa: BLE001
            continue
        if key in existing_keys or key in seen:
            continue
        seen.add(key)
        new_listings.append(li)

    print(f"genuinely new (not already on board): {len(new_listings)} of {len(listings)}")
    if args.dry_run:
        print("DRY RUN -- nothing written.")
        for li in new_listings[:5]:
            print(" ", li.county, li.parcel_id, li.owner_name)
        return 0
    if not new_listings:
        print("nothing new to append.")
        return 0

    with board_lock(REPO, owner="land_nc_ecourts_lis_pendens", wait=900, poll=10):
        stats = append_new_rows(
            new_listings, {"counties_nc.nc_ecourts_lis_pendens": len(new_listings)},
            docs_dir=docs_dir)
    print(f"append_new_rows: {stats}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
