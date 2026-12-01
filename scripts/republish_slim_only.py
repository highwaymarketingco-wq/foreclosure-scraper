#!/usr/bin/env python3
"""Republish the board exactly as it stands, to regenerate listings_slim.json(.gz)
and run_meta.json's board block -- the only two things write_artifact() touches
that board_selfcheck.py's own comment says ARE regenerated ONLY by a full
write_artifact() call, never by patch_existing_rows()/append_new_rows() (which
deliberately leave them stale).

No row is added, removed, or modified. This exists because listings_slim.json(.gz)
-- the actual mobile/dashboard payload -- had gone stale (VM: 10 days, Mac: 46
days; see docs/gap_matrix's own history and the memory note this script's commit
references) with no automatic job regenerating it, and the one function that can
(write_artifact()) requires a materialized list[Listing] that load_board() builds
by ALSO merging the full lazy-detail sidecar (comps/vision/cama) into every row's
raw -- the single biggest cost in load_board()'s own memory profile. The slim
projector (_SLIM_RAW in web_artifact.py) does not read comps/vision/cama at all
(confirmed: grep for those three keys inside _SLIM_RAW returns nothing), so this
script skips that merge entirely via board_stream.iter_board_rows() (no detail
keys requested) -- the same lean streaming reader every recent backfill in this
repo uses instead of load_board() for exactly this reason. write_artifact() itself
has been memory-safe since its own 2026-10-05 rewrite (see its docstring): the
only cost proportional to board size left is holding list[Listing] itself, and a
plain per-row dict (no detail merge) costs ~15-20 KB/row per board_selfcheck.py's
own measurement -- comfortably survivable even at this board's current ~700-900K
rows, unlike load_board()'s full-detail hydration, which OOM-killed a 6GB-source
load_board() call on this exact VM while testing the fix this script replaces
(dmesg: anon-rss 22GB on a 22GB box).

write_artifact() internally re-merges each row's comps/vision/cama from the
EXISTING listings_detail.json sidecar by identity key (the "prior detail" join
described in its own docstring) -- nothing in no_prior_detail_rows/keys here, so
every row gets that backfill. Detail content is not dropped by this script.

    python scripts/republish_slim_only.py --dry-run
    python scripts/republish_slim_only.py
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))
DOCS = REPO / "docs"


def _hydrate(d: dict, Listing, ListingType, PropertyKind):
    fields = {k: v for k, v in d.items() if k in Listing.model_fields}
    for ef, enum in (("listing_type", ListingType), ("property_kind", PropertyKind)):
        if isinstance(fields.get(ef), str):
            try:
                fields[ef] = enum(fields[ef])
            except ValueError:
                fields.pop(ef, None)
    try:
        li = Listing.model_validate(fields)
    except Exception:
        return None
    li.raw = d.get("raw") or {}
    return li


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true",
                     help="hydrate and count only; no lock, no write")
    ap.add_argument("--wait-seconds", type=float, default=0.0,
                     help="poll for the board lock up to this long instead of "
                          "failing immediately on BoardLockBusy (board_lock()'s "
                          "own wait param, 5s poll interval)")
    args = ap.parse_args()

    from foreclosure_scraper.board_stream import iter_board_rows
    from foreclosure_scraper.models import Listing, ListingType, PropertyKind

    def _load_lean() -> tuple[list, int]:
        listings = []
        dropped = 0
        for d in iter_board_rows(DOCS / "listings.json.gz"):
            li = _hydrate(d, Listing, ListingType, PropertyKind)
            if li is None:
                dropped += 1
                continue
            listings.append(li)
        return listings, dropped

    if args.dry_run:
        listings, dropped = _load_lean()
        print(f"[dry-run] hydrated {len(listings):,} rows, dropped {dropped:,} malformed")
        return 0

    from foreclosure_scraper.web_artifact import write_artifact, board_lock

    with board_lock(REPO, owner="republish_slim_only", wait=args.wait_seconds):
        listings, dropped = _load_lean()
        print(f"hydrated {len(listings):,} rows, dropped {dropped:,} malformed")
        lp, mp = write_artifact(
            listings,
            {"notes": "slim-only republish (scripts/republish_slim_only.py) -- "
                      "no row added/removed/modified, regenerates listings_slim.json(.gz) "
                      "and run_meta.json's board block only"},
            docs_dir=DOCS,
        )
        print(f"wrote {lp} and {mp}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
