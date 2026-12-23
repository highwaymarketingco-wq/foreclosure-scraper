#!/usr/bin/env python3
"""One-time, bounded catch-up for the incarceration signal (enrichment_incarceration.py --
owner-vs-state-prison-roster match, NC DAC + SC SCDC). Not dormant -- it runs every day,
deliberately capped to INCARCERATION_MAX_QUERIES=150/run and paced at 1 req/sec (concurrency 1)
to stay polite to the state's live lookup servers. At that rate, the real eligible backlog
(203,233 unique owner names across NC/SC as measured 2026-10-23) would take 50+ days to clear
even once. This runs the SAME enrich_incarceration() function (not a reimplementation), with
a much larger max_queries for one supervised run tonight, at the SAME pacing (never raised --
the 1 req/sec delay is the actual politeness mechanism, the query count is not).

Streams the whole board (NC/SC rows only), runs one large batch, patches every row that
changed (a new state-prison match, a negative recheck stamp, or a stale match cleared).

    python scripts/backfill_incarceration.py --dry-run --max-queries 2000
    BOARD_PATCH_ALLOW_LARGE=1 python scripts/backfill_incarceration.py --max-queries 20000
"""
from __future__ import annotations

import argparse
import asyncio
import os
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))

from foreclosure_scraper.board_stream import iter_board_rows  # noqa: E402
from foreclosure_scraper.enrichment_incarceration import enrich_incarceration  # noqa: E402
from foreclosure_scraper.models import Listing  # noqa: E402,F401
from foreclosure_scraper import board_db  # noqa: E402
from foreclosure_scraper.patch_identity import (  # noqa: E402
    changed_patches_by_id, mark_idle, owner_unconfirmed_for_person_lookup, resting,
    select_patchable, select_rows_by_id,
)
from foreclosure_scraper.web_artifact import (  # noqa: E402
    _APPEND_SIG_FIELDS, board_lock, board_patch_size_state, patch_existing_rows,
    patch_rows_by_id,
)

_LIGHT_FIELDS = _APPEND_SIG_FIELDS
_WATCH_KEYS = ("incarceration", "incarceration_check")
# enrich_incarceration() (and the _owner_of/_stamp_of/_clear_stale_matches helpers it calls)
# only ever reads these 4 raw sub-keys -- never the rest of a row's raw dict, which by now
# carries many other unrelated enrichment blocks (rollback_exposure, deed_chain, heir_estate,
# jail_booking_screen, ...) per row. Copying only these keeps per-row memory to a small
# fraction of a full raw clone across all ~280K NC/SC rows -- the first attempt at this
# backfill (2026-10-23) held full raw dicts for all of them simultaneously and pushed this
# 8GB Mac's swap to 92% full while another scheduled job (daily vision) was also running.
_NEEDED_RAW_KEYS = ("owner_mailing", "incarceration", "jail_booking", "incarceration_check")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--allow-large", action="store_true")
    ap.add_argument("--max-queries", type=int, default=20000)
    ap.add_argument("--rest-hours", type=float, default=6.0,
                    help="after a pass that found nothing left to look up, later runs exit "
                         "at once for this many hours (0 = never rest)")
    ap.add_argument("--per-county-cap", type=int, default=0, help="0 = no cap")
    ap.add_argument("--state", choices=["NC", "SC"], default=None,
                     help="scope this run to one state only (default: both, unchanged from "
                          "before this flag existed). Lets two SEPARATE processes -- one --state "
                          "NC, one --state SC -- run concurrently without doubling up on the same "
                          "names: enrich_incarceration()'s own 1 req/sec pacing is per-process, "
                          "and NC/SC hit different lookup hosts (webapps6.doc.state.nc.us vs the "
                          "SC SCDC site), so two scoped processes are two independent 1 req/sec "
                          "streams against two different servers -- not one host asked twice as "
                          "fast. See scripts/supervise_incarceration_backfill.sh, which runs it "
                          "this way (2026-11-12).")
    args = ap.parse_args()

    idle_marker = REPO / "logs" / f"backfill_incarceration_{args.state or 'ALL'}.idle"
    if not args.dry_run and args.rest_hours > 0 and resting(idle_marker, args.rest_hours):
        print(f"resting: the last pass found nothing left to look up ({idle_marker.name})")
        return 0

    docs_dir = REPO / "docs"
    if not args.dry_run:
        size_state = board_patch_size_state(docs_dir)
        if not size_state["ok"] and not args.allow_large:
            print(f"REFUSING: {size_state['reason']}. Re-run with --allow-large.")
            return 1
        if args.allow_large:
            os.environ["BOARD_PATCH_ALLOW_LARGE"] = "1"

    wanted_states = (args.state,) if args.state else ("NC", "SC")
    print(f"streaming board for {'/'.join(wanted_states)} rows...")
    # Rows whose key is weak and shared are left out before any lookup: their save is
    # always refused, so looking them up repeats on every pass.
    # Database board: every row is looked up for ITS OWN owner and saved under its own row
    # id, so a person's match never lands on another owner's row sharing the key. File
    # board (no row ids): the old one-row-per-key path.
    by_row_id = board_db.routes(docs_dir)
    key_of: dict = {}
    if by_row_id:
        keyed, before, key_of = select_rows_by_id(
            board_db.iter_records_with_ids(), wanted_states, _NEEDED_RAW_KEYS, _WATCH_KEYS,
            skip=owner_unconfirmed_for_person_lookup)
    else:
        keyed, before, dropped = select_patchable(
        iter_board_rows(docs_dir / "listings.json.gz"), wanted_states,
            _NEEDED_RAW_KEYS, _WATCH_KEYS,
            skip=owner_unconfirmed_for_person_lookup)
        if dropped:
            print(f"left out {dropped:,} rows whose key is shared (their save would be refused)")

    print(f"NC/SC rows: {len(keyed):,}")
    print(f"running enrich_incarceration(max_queries={args.max_queries}, "
          f"per_county_cap={args.per_county_cap}) -- this paces at 1 req/sec, "
          f"so expect roughly {args.max_queries} seconds of wall-clock time...")

    async def run():
        return await enrich_incarceration(
            list(keyed.values()), max_queries=args.max_queries,
            per_county_cap=args.per_county_cap)

    stats = asyncio.run(run())
    print(f"enrich stats: {stats}")
    if not args.dry_run:
        mark_idle(idle_marker, idle=not stats.get("selected"))

    patches: dict = {}
    if by_row_id:
        patches = changed_patches_by_id(keyed, before, key_of, _WATCH_KEYS)
    else:
        for key, li in keyed.items():
            raw = li.raw if isinstance(li.raw, dict) else {}
            changed = {k: raw.get(k) for k in _WATCH_KEYS}
            if changed != before[key]:
                patches[key] = {"raw": changed}

    print(f"rows changed (new match, check stamp, or stale-match clear): {len(patches):,}")
    new_matches = sum(1 for p in patches.values() if p["raw"].get("incarceration"))
    print(f"  of those, a new/refreshed incarceration match: {new_matches:,}")
    if args.dry_run:
        print("DRY RUN -- nothing written.")
        for key, p in list(patches.items())[:5]:
            print(" ", key, p)
        return 0
    if not patches:
        print("nothing to patch.")
        return 0

    with board_lock(REPO, owner="backfill_incarceration", wait=1800, poll=10):
        if by_row_id:
            pstats = patch_rows_by_id(patches, {"backfill_incarceration": len(patches)}, docs_dir=docs_dir)
        else:
            pstats = patch_existing_rows(
                patches, {"backfill_incarceration": len(patches)}, docs_dir=docs_dir)
    print(f"{'patch_rows_by_id' if by_row_id else 'patch_existing_rows'}: {pstats}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
