#!/usr/bin/env python3
"""Board-wide run of the REAL enrich_vacant_landuse() (enrichment_vacant_landuse.py), not scoped
to a hand-picked county list like scripts/backfill_vacant_lot_counties.py and its one-off
siblings (backfill_horry_vacant_lot.py, backfill_union_vacant_lot.py, etc.).

WHY THIS SCRIPT. enrich_vacant_landuse() IS called from main.py, scripts/enrich_board.py,
scripts/enrich_board_chunked.py and scripts/merge_today_sources.py -- "wired" in the sense that
real code paths call it. But every one of those paths only runs as part of a full pipeline pass,
and the full pipeline hasn't had a complete run since October (same root cause as the
ROD_ENRICH_ON lien_priority gap this session already fixed via a standalone backfill, see
docs/reports/source_hunt_2026-12-21.md). So in practice no currently-running job calls it against
the live board at all: a direct run against the real board (read-only enrichment, no board write)
found 8,736 genuine, never-stamped matches -- see docs/reports/fleet_lanes_2026-12-21.md.

Every existing scoped script (backfill_vacant_lot_counties.py et al.) calls the real function
against a SMALL, explicitly named set of counties, because each round's own parcel_cache schema
mapping work was scoped to specific newly-cached counties. This script does the opposite: it
calls the exact same real function, unmodified, against EVERY row on the board whose county
already has a populated parcel_cache db -- enrich_vacant_landuse() already no-ops correctly for
an uncached county (its own _has_cache() check), so widening the candidate pool to the whole
board is safe, not a new code path. Pure-local, no network, so there is no pacing/wall concern
and this should run in well under a minute even over the full ~1M-row board.

BOARD I/O: board_stream.iter_board_rows() (streaming, never load_board()) + a single call to
web_artifact.patch_existing_rows() (dedupe_key()-keyed collision guard against the same-property
dupes a bare per-row stamp would double-write), same convention as every other backfill script
this project uses on this board size.

    python scripts/backfill_vacant_landuse_boardwide.py --dry-run
    python scripts/backfill_vacant_landuse_boardwide.py --allow-large
"""
from __future__ import annotations

import argparse
import sys
import time
from collections import Counter
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))

from foreclosure_scraper import parcel_cache  # noqa: E402
from foreclosure_scraper.board_stream import iter_board_rows  # noqa: E402
from foreclosure_scraper.enrichment_vacant_landuse import _has_cache, enrich_vacant_landuse  # noqa: E402
from foreclosure_scraper.models import Listing  # noqa: E402
from foreclosure_scraper.web_artifact import (  # noqa: E402
    board_lock, board_patch_size_state, patch_existing_rows,
)

_SIG_FIELDS = ("state", "county", "parcel_id", "street_address", "zip_code",
               "case_number", "source_url", "listing_type")


def _dedupe_key(rec: dict) -> str | None:
    light = Listing.model_construct(**{k: rec.get(k) for k in _SIG_FIELDS})
    try:
        return light.dedupe_key()
    except Exception:  # noqa: BLE001 - a row too malformed to key is simply skipped
        return None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--allow-large", action="store_true")
    args = ap.parse_args()

    docs = REPO / "docs"
    if not args.dry_run:
        size_state = board_patch_size_state(docs)
        if not size_state["ok"] and not args.allow_large:
            print(f"REFUSING: {size_state['reason']}. Re-run with --allow-large.")
            return 1

    print(f"[{time.strftime('%H:%M:%S')}] scanning board once...", flush=True)
    t0 = time.time()
    key_counts: Counter = Counter()
    listings: list[Listing] = []
    row_meta: dict[int, tuple[str, str, str]] = {}  # id(listing) -> (dedupe_key, county, state)
    memo: dict = {}
    scanned = 0
    already_stamped = 0
    no_cache = 0
    no_parcel_id = 0

    for rec in iter_board_rows(docs / "listings.json.gz"):
        scanned += 1
        key = _dedupe_key(rec)
        if key is not None:
            key_counts[key] += 1
        county = (rec.get("county") or "").strip()
        state = (rec.get("state") or "").strip().upper()
        if not county or key is None:
            continue
        raw = rec.get("raw") or {}
        if raw.get("vacant_lot"):
            already_stamped += 1
            continue
        pid = (rec.get("parcel_id") or "").strip()
        if not pid:
            no_parcel_id += 1
            continue
        cache_county = county
        if state == "NC":
            cache_county = parcel_cache._nc_name_ci(county.replace(" County", "").strip()) or county  # noqa: SLF001
        if not _has_cache(memo, cache_county, state):
            no_cache += 1
            continue
        li = Listing.model_construct(
            parcel_id=pid, county=county, state=state,
            address=rec.get("address") or "",
            source=rec.get("source") or "board", source_url=rec.get("source_url") or "",
            raw=dict(raw), land_use=rec.get("land_use"))
        listings.append(li)
        row_meta[id(li)] = (key, county, state)

    print(f"board scan done in {round(time.time() - t0, 1)}s: scanned={scanned:,} "
          f"already_stamped={already_stamped:,} no_parcel_id={no_parcel_id:,} "
          f"no_cache={no_cache:,} candidates={len(listings):,}")

    print(f"\nrunning the real enrich_vacant_landuse() against {len(listings):,} candidate rows...")
    t1 = time.time()
    stats = enrich_vacant_landuse(listings)
    print(f"enrich_vacant_landuse stats: {dict(stats)} (elapsed {round(time.time() - t1, 1)}s)")

    patches: dict[str, dict] = {}
    by_county: Counter = Counter()
    collisions = 0
    for li in listings:
        if not isinstance(li.raw, dict) or not li.raw.get("vacant_lot"):
            continue  # enrichment looked, found this one genuinely improved (or indeterminate)
        key, county, state = row_meta[id(li)]
        if key_counts[key] > 1:
            collisions += 1
            continue
        patches[key] = {"raw": {"vacant_lot": li.raw["vacant_lot"]}}
        by_county[(state, county)] += 1

    print(f"\nnewly-vacant_lot by county (top 20 of {len(by_county)}):")
    for (state, county), n in by_county.most_common(20):
        print(f"  {state} {county}: {n:,}")
    print(f"\ncollisions dropped (dedupe_key shared with another board row): {collisions:,}")
    print(f"total patches ready: {len(patches):,}")

    if args.dry_run:
        print("\nDRY RUN -- nothing written.")
        return 0

    if not patches:
        print("nothing to write.")
        return 0

    with board_lock(REPO, owner="vacant_landuse_boardwide_backfill", wait=7200, poll=15):
        result = patch_existing_rows(
            patches, {"vacant_landuse_boardwide_backfill": len(patches)}, docs_dir=docs)
        print("\npatch_existing_rows:", result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
