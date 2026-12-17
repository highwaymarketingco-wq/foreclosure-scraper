#!/usr/bin/env python3
"""Landing script for ScDorTaxLienScraper -- a direct fetch + board-append
run, for landing a fix's results without waiting on the next full-pipeline
run.

WHY THIS EXISTS. 2026-12-17: the 150-pair (15 last x 10 first) name sweep
was hitting its own 1200s timeout_s with every row held only in a local
all_rows list -- base_scraper.safe_run() only salvages self.partial on a
timeout, so the run shipped 0 rows every time instead of whatever prefix of
the sweep had already completed. Fixed by banking into self.partial inside
the loop (see sc_dor_tax_lien.py's own comment and the fix commit). This
script lands the now-unblocked output now rather than waiting for the next
full-pipeline run to pick it up.

BOARD I/O: one streaming read-only pass (board_stream.iter_board_rows()) to
build the existing-keys set; board_lock() wraps ONLY the final append_new_rows()
write, real absolute repo path. Never load_board().

    python scripts/land_sc_dor_tax_lien.py --dry-run
    BOARD_APPEND_ALLOW_LARGE=1 python scripts/land_sc_dor_tax_lien.py --allow-large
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
    from foreclosure_scraper.scrapers.counties_sc.sc_dor_tax_lien import ScDorTaxLienScraper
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

    # 2026-12-17: cache the fetch to disk before touching the lock. The
    # 150-pair sweep takes ~15 min of real scraping -- under heavy
    # multi-session lock contention a long board_lock() wait can still
    # expire (BoardLockBusy), and without a cache that discards the whole
    # fetch for no reason, forcing a full re-scrape just to retry a write.
    cache_path = REPO / "logs" / "sc_dor_tax_lien_fetch_cache.json"
    if cache_path.exists() and not args.dry_run:
        import json
        print(f"found cached fetch at {cache_path}, reusing instead of re-scraping...")
        listings = [Listing.model_validate(r) for r in json.loads(cache_path.read_text())]
    else:
        print("fetching ScDorTaxLienScraper (150 name-pairs, up to 1200s)...")
        s = ScDorTaxLienScraper()
        listings = asyncio.run(s.safe_run())
        print(f"outcome={s.last_outcome} reason={s.last_reason!r} classified={len(listings)}")
        if listings:
            import json
            cache_path.write_text(json.dumps([li.model_dump(mode="json") for li in listings]))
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
            print(" ", li.county, li.street_address, li.owner_name)
        return 0
    if not new_listings:
        print("nothing new to append.")
        return 0

    from foreclosure_scraper.web_artifact import BoardLockBusy
    try:
        # 2026-12-17: raised to 1800s -- this Mac is under heavy multi-session
        # lock contention tonight (confirmed live: three different sessions'
        # writers traded the lock within one 15-minute window), and the
        # on-disk cache above means a longer wait here costs nothing extra
        # if it does expire.
        with board_lock(REPO, owner="land_sc_dor_tax_lien", wait=1800, poll=10):
            stats = append_new_rows(
                new_listings, {"counties_sc.sc_dor_tax_lien": len(new_listings)},
                docs_dir=docs_dir)
    except BoardLockBusy as exc:
        print(f"lock still busy after waiting: {exc}")
        print(f"fetch stays cached at {cache_path} -- re-run to retry the write only.")
        return 1
    print(f"append_new_rows: {stats}")
    cache_path.unlink(missing_ok=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
