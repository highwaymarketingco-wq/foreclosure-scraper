#!/usr/bin/env python3
"""Landing script for national.jail_bookings, scoped to one or more counties via --county
(generalized 2026-12-01 from the original Horry-only land_jail_bookings_horry.py, the same day
Johnston was added -- two counties needing the identical scoped-landing shape in one cycle was
reason enough not to keep hand-copying a near-duplicate file per county).

WHY A DEDICATED SCRIPT, NOT THE FULL SCRAPER CLASS. JailBookingsScraper.fetch() has no
per-county scoping at all (unlike nc_its_public_tax.py's ITS_TAX_COUNTIES env var) -- it always
asyncio.gathers EVERY county in ROSTERS (60+ now) concurrently under one 120s timeout_s. Running
the whole class just to land one or two new counties risks timing out on some OTHER county's
slower multi-step handshake (Spartanburg's own docstring: ~32s for ~90 rows, sequential detail
hydration; several WebForms vendors need their own session seeding) and says nothing clean about
whether the NEW county itself worked. This script calls `_fetch_roster()` / `_to_listing()`
directly, scoped to just the named (state, county, vendor, target) tuples from ROSTERS -- same
spirit as land_nc_its_public_tax.py's --county scoping, adapted to this module's own shape (no
built-in filter to reuse, and ROSTERS carries no explicit state field to key on, so --county
matches by county name alone -- every county name in ROSTERS is unique).

Same dedupe/append/board_lock discipline as land_nc_its_public_tax.py: one streaming read-only
pass to build the existing-keys set, board_lock() wraps only the final write, never load_board().

    python scripts/land_jail_bookings.py --county Horry --dry-run
    python scripts/land_jail_bookings.py --county Horry --county Johnston --dry-run
    BOARD_PATCH_ALLOW_LARGE=1 BOARD_APPEND_ALLOW_LARGE=1 \
        python scripts/land_jail_bookings.py --county Horry --county Johnston --allow-large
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
    ap.add_argument("--county", action="append", required=True,
                     help="county name, repeatable (e.g. --county Horry --county Johnston)")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--allow-large", action="store_true")
    args = ap.parse_args()

    from foreclosure_scraper.board_stream import iter_board_rows
    from foreclosure_scraper.models import Listing
    from foreclosure_scraper.scrapers.national.jail_bookings import ROSTERS, _fetch_roster, _to_listing
    from foreclosure_scraper.web_artifact import (
        append_new_rows, board_lock, board_patch_size_state,
    )

    wanted = {c.strip().lower() for c in args.county}
    targets = [r for r in ROSTERS if r[1].lower() in wanted]
    found_names = {t[1].lower() for t in targets}
    missing = wanted - found_names
    if missing:
        print(f"REFUSING: not in ROSTERS: {sorted(missing)}. Check spelling / that it was wired.")
        return 1

    docs_dir = REPO / "docs"
    if not args.dry_run:
        size_state = board_patch_size_state(docs_dir)
        if not size_state["ok"] and not args.allow_large:
            print(f"REFUSING: {size_state['reason']}. Re-run with --allow-large.")
            return 1
        if args.allow_large:
            os.environ["BOARD_PATCH_ALLOW_LARGE"] = "1"
            os.environ["BOARD_APPEND_ALLOW_LARGE"] = "1"

    all_listings: list[Listing] = []
    for state, county, vendor, target in targets:
        print(f"fetching {county} {state} ({vendor}) from {target}...")
        recs = asyncio.run(_fetch_roster(state, county, vendor, target))
        print(f"  fetched: {len(recs):,} current in-custody records")
        all_listings.extend(_to_listing(rec, state, county) for rec in recs)

    if not all_listings:
        print("nothing fetched across any requested county -- aborting without touching the board.")
        return 1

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
    for li in all_listings:
        try:
            key = li.dedupe_key()
        except Exception:  # noqa: BLE001
            continue
        if key in existing_keys or key in seen:
            continue
        seen.add(key)
        new_listings.append(li)

    print(f"genuinely new (not already on board): {len(new_listings)} of {len(all_listings)}")
    if args.dry_run:
        print("DRY RUN -- nothing written.")
        for li in new_listings[:5]:
            print(" ", li.county, li.case_number, li.defendant)
        return 0
    if not new_listings:
        print("nothing new to append.")
        return 0

    with board_lock(REPO, owner="land_jail_bookings", wait=900, poll=10):
        stats = append_new_rows(
            new_listings, {"national.jail_bookings": len(new_listings)}, docs_dir=docs_dir)
    print(f"append_new_rows: {stats}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
