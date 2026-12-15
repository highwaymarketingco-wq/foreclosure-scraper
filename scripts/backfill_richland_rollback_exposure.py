#!/usr/bin/env python3
"""Backfill: run enrichment_richland_rollback_exposure.py (market_value - tax_value gap from
parcel_cache's already-cached Fairfield/Kershaw/Richland AGOL layer, 2026-12-09) over Richland
SC's already-published board rows, so the bulk join actually lands real raw['rollback_exposure']
data, not just exist in code. Same shape as backfill_watauga_rollback_exposure.py, parcel_id as
the eligibility gate -- except this module is PURE/NO NETWORK (a local parcel_cache.lookup()
per row against the already weekly-refreshed cache, never a new live fetch), so --dry-run here
is fully side-effect-free, unlike Watauga's own dry-run (which still hits the live vendor).

BOARD I/O: streams via board_stream.iter_board_rows() (NEVER load_board()); lands the result
with ONE patch_existing_rows() call under board_lock(REPO) (the real absolute repo path).

Usage:
    python scripts/backfill_richland_rollback_exposure.py --dry-run
    python scripts/backfill_richland_rollback_exposure.py --allow-large
"""
from __future__ import annotations

import argparse
import contextlib
import os
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))

from foreclosure_scraper.board_stream import iter_board_rows  # noqa: E402
from foreclosure_scraper.enrichment_richland_rollback_exposure import (  # noqa: E402
    SRC_KEY, enrich_richland_rollback_exposure,
)
from foreclosure_scraper.models import Listing  # noqa: E402
from foreclosure_scraper.web_artifact import (  # noqa: E402
    _APPEND_SIG_FIELDS, board_lock, board_patch_size_state, patch_existing_rows,
)

COUNTY = "Richland"
_LIGHT_FIELDS = _APPEND_SIG_FIELDS + ("raw", "parcel_id")
_WATCH_KEYS = ("rollback_exposure", "richland_rollback_checked")


def _is_richland_sc(rec: dict) -> bool:
    return (str(rec.get("county") or "").replace(" County", "").strip().lower() == COUNTY.lower()
            and str(rec.get("state") or "").upper() == "SC")


def _already_done(raw) -> bool:
    """Any row with a resolved SRC_KEY marker is done, positive or negative."""
    return isinstance(raw, dict) and isinstance(raw.get(SRC_KEY), dict)


def _light(rec: dict) -> Listing:
    li = Listing.model_construct(**{k: rec.get(k) for k in _LIGHT_FIELDS if k in rec})
    if not isinstance(li.raw, dict):
        li.raw = {}
    return li


def _collect_candidates(docs_path: str) -> tuple[dict[str, Listing], int, int]:
    """{dedupe_key: light_listing} for every Richland SC row with a parcel_id (the module's own
    eligibility gate) not already carrying raw['rollback_exposure']. Streamed via
    board_stream.iter_board_rows() -- never load_board()."""
    cands: dict[str, Listing] = {}
    seen: dict[str, int] = {}
    total = 0
    for rec in iter_board_rows(docs_path):
        total += 1
        if not _is_richland_sc(rec):
            continue
        if not (rec.get("parcel_id") or "").strip():
            continue
        if _already_done(rec.get("raw")):
            continue
        li = _light(rec)
        try:
            key = li.dedupe_key()
        except Exception:  # noqa: BLE001
            continue
        seen[key] = seen.get(key, 0) + 1
        cands[key] = li
    ambiguous = 0
    for key, n in seen.items():
        if n > 1:
            cands.pop(key, None)
            ambiguous += 1
    return cands, total, ambiguous


def _build_patches(candidates: dict[str, Listing], before: dict[str, dict]) -> dict[str, dict]:
    patches: dict[str, dict] = {}
    for key, li in candidates.items():
        after_raw = li.raw if isinstance(li.raw, dict) else {}
        b_raw = before[key]
        raw_patch = {k: after_raw.get(k) for k in _WATCH_KEYS if after_raw.get(k) != b_raw.get(k)}
        if raw_patch:
            patches[key] = {"raw": raw_patch}
    return patches


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--allow-large", action="store_true")
    args = ap.parse_args()

    docs = REPO / "docs"
    docs_path = str(docs / "listings.json.gz")

    lock = contextlib.nullcontext() if args.dry_run else board_lock(REPO, owner="richland_rollback_backfill")
    with lock:
        candidates, total_rows, ambiguous = _collect_candidates(docs_path)
        print(f"board rows streamed: {total_rows:,}")
        print(f"{COUNTY} SC eligible candidates (parcel_id, not yet checked): {len(candidates):,}")
        if ambiguous:
            print(f"excluded as ambiguous-identity (shared dedupe_key with another candidate, "
                  f"never guessed at): {ambiguous:,}")

        before = {key: (dict(li.raw) if isinstance(li.raw, dict) else {})
                 for key, li in candidates.items()}

        listings = list(candidates.values())
        stats = {}
        if listings:
            print(f"\n=== {COUNTY} SC: running enrich_richland_rollback_exposure "
                  f"({len(listings):,} eligible rows) ===")
            stats = enrich_richland_rollback_exposure(listings)
            print(f"  {stats}")

        patches = _build_patches(candidates, before)
        print(f"\npatches staged: {len(patches):,}")

        if args.dry_run:
            print("\nDRY RUN -- nothing written. (This module is pure/no-network -- a local "
                  "parcel_cache.lookup() per row -- so this dry run made no live calls at all.)")
            return 0
        if not patches:
            print("\nnothing to do.")
            return 0

        size_state = board_patch_size_state(docs)
        if not size_state["ok"] and not args.allow_large:
            print(f"\nREFUSING: {size_state['reason']}. Re-run with --allow-large under "
                  f"supervision.")
            return 1
        if args.allow_large:
            os.environ["BOARD_PATCH_ALLOW_LARGE"] = "1"

        stats_patch = patch_existing_rows(
            patches, {"richland_rollback_backfill": len(patches), "ambiguous": ambiguous},
            docs_dir=docs)
        print(f"\nwrote board: patched {stats_patch['applied']:,}/{len(patches):,} rows "
              f"(existing board: {stats_patch['existing']:,}, not_found: "
              f"{stats_patch['not_found']:,}, duplicate_key_matches: "
              f"{stats_patch['duplicate_key_matches']:,})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
