#!/usr/bin/env python3
"""⚠️ DO NOT RUN AS-IS, 2026-11-29 INCIDENT ⚠️ -- the first real run of this script (12,727
patches in one patch_existing_rows() call) corrupted 2,362 UNRELATED board rows across BOTH
NC and SC (including rows this script never touched -- different state, different
listing_type, rows with no qpaybill_roll at all) with 5 wrong, highly-repeated round-number
assessed_value values. Confirmed NOT a dedupe_key-collision in THIS script's own candidate
selection (spot-checked several contaminated rows: distinct real parcel_ids, non-colliding
computed dedupe_key()s) -- the corruption appeared at patch_existing_rows()'s OWN write step,
at a scale (12,727) 12x any prior operation this session, under confirmed real memory
pressure (swap_used_mb=5880>3072 logged during the write). Root cause NOT yet found.
Contained via scripts/revert_qpaybill_detail_value_corruption.py (reverted all 2,362 -- see
project_qpaybill_detail_value_corruption_incident_2026-11-29.md for the full incident
writeup). Before re-running this script: either (a) find and fix patch_existing_rows()'s
actual bug at this scale, or (b) modify this script to apply patches in SMALL BATCHES (e.g.
500-1000 rows per patch_existing_rows() call) rather than one 12,727-row call, and verify a
sample of EACH batch's results (compare board.assessed_value against the row's own
raw['qpaybill_roll']['detail']['assessed_value']) before trusting it. Do not simply re-run
this unchanged and hope it was a fluke.

One-time catch-up: run enrichment_qpaybill_detail_value.py's pure restatement across
every SC qpaybill county's existing board rows, the same board-wide-but-scoped-by-source-key
shape as scripts/backfill_qpaybill_multiyear_sweep.py.

WHY THIS EXISTS. qpaybill_delinquent_roll.py's detail pass already fetched a real
assessed_value for 14,769/39,355 qpaybill_roll rows (live-checked 2026-11-29), but nothing
ever restated it onto the shared Listing.assessed_value field. 2,225 of those rows have NO
value in market_value/tax_value/assessed_value at all -- assessed_value sits unused in the
raw sub-key. Wired enrichment_qpaybill_detail_value.py into main.py for new rows going
forward; this script catches up the existing backlog.

Usage:
    python scripts/backfill_qpaybill_detail_value.py --dry-run
    python scripts/backfill_qpaybill_detail_value.py --allow-large
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))

from foreclosure_scraper.board_stream import iter_board_rows  # noqa: E402
from foreclosure_scraper.enrichment_qpaybill_detail_value import (  # noqa: E402
    enrich_qpaybill_detail_value, SOURCE_KEY,
)
from foreclosure_scraper.models import Listing  # noqa: E402
from foreclosure_scraper.web_artifact import (  # noqa: E402
    _APPEND_SIG_FIELDS, board_lock, board_patch_size_state, patch_existing_rows,
)

_LIGHT_FIELDS = _APPEND_SIG_FIELDS + ("raw", "state", "county", "assessed_value")


def _light(rec: dict) -> Listing:
    return Listing.model_construct(**{k: rec.get(k) for k in _LIGHT_FIELDS})


def _collect_candidates(docs: Path) -> tuple[dict[str, Listing], dict[str, dict]]:
    cands: dict[str, Listing] = {}
    before: dict[str, dict] = {}
    for rec in iter_board_rows(docs / "listings.json.gz"):
        if (rec.get("state") or "").strip().upper() != "SC":
            continue
        if rec.get("assessed_value"):
            continue  # already filled -- never a candidate at all
        raw_before = rec.get("raw")
        if not isinstance(raw_before, dict) or not isinstance(raw_before.get(SOURCE_KEY), dict):
            continue
        qr = raw_before[SOURCE_KEY]
        detail = qr.get("detail")
        if not isinstance(detail, dict) or not isinstance(detail.get("assessed_value"), (int, float)):
            continue
        li = _light(rec)
        try:
            key = li.dedupe_key()
        except Exception:  # noqa: BLE001
            continue
        before[key] = {"assessed_value": rec.get("assessed_value")}
        cands[key] = li
    return cands, before


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--allow-large", action="store_true")
    args = ap.parse_args()

    docs = REPO / "docs"
    candidates, before = _collect_candidates(docs)
    print(f"SC qpaybill-detail candidates with a real assessed_value, not yet filled: "
          f"{len(candidates):,}")
    if not candidates:
        print("\nnothing to do.")
        return 0

    listings = list(candidates.values())
    stats = enrich_qpaybill_detail_value(listings)
    print(f"\nstats: {stats}")

    patches: dict[str, dict] = {}
    by_county: dict[str, int] = {}
    for key, li in candidates.items():
        if li.assessed_value and not before[key].get("assessed_value"):
            patches[key] = {"assessed_value": li.assessed_value}
            by_county[li.county or "?"] = by_county.get(li.county or "?", 0) + 1
    print(f"\npatches staged: {len(patches):,}")
    print("by county:", dict(sorted(by_county.items(), key=lambda kv: -kv[1])[:20]))

    if args.dry_run:
        print("\nDRY RUN -- nothing written.")
        return 0
    if not patches:
        print("\nnothing to do.")
        return 0

    size_state = board_patch_size_state(docs)
    _allow_large = args.allow_large or os.environ.get(
        "BOARD_PATCH_ALLOW_LARGE", "").strip().lower() in ("1", "true", "yes")
    if not size_state["ok"] and not _allow_large:
        print(f"\nREFUSING: {size_state['reason']}. Re-run with --allow-large.")
        return 1
    if _allow_large:
        os.environ["BOARD_PATCH_ALLOW_LARGE"] = "1"

    with board_lock(REPO, owner="backfill_qpaybill_detail_value", wait=900, poll=10):
        result = patch_existing_rows(patches, {"counties": len(by_county)}, docs_dir=docs)
    print(f"\nwrote board: patched {result['applied']:,}/{len(patches):,} rows "
          f"(existing: {result['existing']:,}, not_found: {result['not_found']:,})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
