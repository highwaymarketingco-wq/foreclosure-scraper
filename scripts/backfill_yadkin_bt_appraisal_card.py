#!/usr/bin/env python3
"""Backfill: apply the 2026-11-29 enrichment_bt_appraisal_card.py fix (commit ac30ea9e --
alternate cached parcel-id fallback + second card template) to NC Yadkin's existing board rows.

WHY A SEPARATE, SCOPED SCRIPT instead of the existing scripts/backfill_yadkin_person_bt.py:
that script ALSO touches Person (which does not benefit from this fix -- 0/6 tested, see
project_yadkin_parcel_id_format_fix_2026-11-29.md) and holds board_lock() for its ENTIRE
live-fetch duration, not just the final write -- risky under sustained concurrent Mac cron
activity (confirmed live 2026-11-29: several other processes hold the lock in turn for
extended periods). This script mirrors scripts/backfill_dare_tax_search.py's/backfill_
watauga_tax_search.py's safer pattern instead: fetch live with NO lock held, then take the
lock only around the final patch_existing_rows() write.

SCOPE: only the ~44 NC Yadkin rows carrying raw['parcel_from_address']['cache_ids'] AND not
already carrying a usable raw['bt_appraisal_card'] (either never fetched, or fetched before
this fix existed and stuck at status=no_card). Idempotent: re-running after a partial apply
only re-touches rows still missing real card data.

Usage:
    python scripts/backfill_yadkin_bt_appraisal_card.py --dry-run
    python scripts/backfill_yadkin_bt_appraisal_card.py --apply
    python scripts/backfill_yadkin_bt_appraisal_card.py --apply --allow-large
"""
from __future__ import annotations

import argparse
import asyncio
import os
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))

import foreclosure_scraper.enrichment_bt_appraisal_card as BT  # noqa: E402
from foreclosure_scraper.board_stream import iter_board_rows  # noqa: E402
from foreclosure_scraper.county_name import canonical_county  # noqa: E402
from foreclosure_scraper.models import Listing  # noqa: E402
from foreclosure_scraper.web_artifact import (  # noqa: E402
    BoardChangedSinceLoad, BoardLockBusy, board_lock, board_patch_size_state,
    patch_existing_rows,
)

_LIGHT_FIELDS = (
    "state", "county", "source", "listing_type", "parcel_id", "owner_name",
    "street_address", "living_sqft", "tax_value", "raw",
)
_RACE_RETRY_LIMIT = 10
_LOCK_WAIT_SECONDS = 120


def _light(rec: dict) -> Listing:
    return Listing.model_construct(**{k: rec.get(k) for k in _LIGHT_FIELDS})


def _has_cache_ids(rec: dict) -> bool:
    raw = rec.get("raw")
    pfa = raw.get("parcel_from_address") if isinstance(raw, dict) else None
    return isinstance(pfa, dict) and bool(pfa.get("cache_ids"))


def _already_has_card(rec: dict) -> bool:
    raw = rec.get("raw")
    card = raw.get("bt_appraisal_card") if isinstance(raw, dict) else None
    return isinstance(card, dict) and card.get("heated_sqft") is not None


def _collect_candidates(docs: Path) -> tuple[list[Listing], dict[str, dict]]:
    """(targets, before) -- before[dedupe_key] is a snapshot of the watched fields taken
    BEFORE any fetch/mutation, so the diff at the end reflects only this run's real change."""
    targets: list[Listing] = []
    before: dict[str, dict] = {}
    for rec in iter_board_rows(docs / "listings.json.gz"):
        if (rec.get("state") or "").upper() != "NC":
            continue
        if canonical_county(rec.get("county")) != "Yadkin":
            continue
        if not _has_cache_ids(rec):
            continue
        if _already_has_card(rec):
            continue
        li = _light(rec)
        try:
            key = li.dedupe_key()
        except Exception:  # noqa: BLE001
            continue
        raw = rec.get("raw") if isinstance(rec.get("raw"), dict) else {}
        before[key] = {
            "bt_appraisal_card": raw.get("bt_appraisal_card"),
            "gis": raw.get("gis"),
            "living_sqft": rec.get("living_sqft"),
            "tax_value": rec.get("tax_value"),
        }
        targets.append(li)
    return targets, before


def _build_patches(targets: list[Listing], before: dict[str, dict]) -> dict[str, dict]:
    patches: dict[str, dict] = {}
    for li in targets:
        try:
            key = li.dedupe_key()
        except Exception:  # noqa: BLE001
            continue
        b = before.get(key, {})
        raw = li.raw if isinstance(li.raw, dict) else {}
        patch: dict = {}
        if raw.get("bt_appraisal_card") != b.get("bt_appraisal_card"):
            patch.setdefault("raw", {})["bt_appraisal_card"] = raw.get("bt_appraisal_card")
        if raw.get("gis") != b.get("gis"):
            patch.setdefault("raw", {})["gis"] = raw.get("gis")
        if li.living_sqft != b.get("living_sqft"):
            patch["living_sqft"] = li.living_sqft
        if li.tax_value != b.get("tax_value"):
            patch["tax_value"] = li.tax_value
        if patch:
            patches[key] = patch
    return patches


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--allow-large", action="store_true")
    args = ap.parse_args()

    docs = REPO / "docs"
    print("collecting Yadkin candidates (streaming, read-only)...", flush=True)
    targets, before = _collect_candidates(docs)
    print(f"Yadkin rows with cache_ids, not already carrying real card data: {len(targets):,}",
          flush=True)
    if not targets:
        print("nothing to do.")
        return 0
    if not args.dry_run and not args.apply:
        print("pass --apply or --dry-run.")
        return 1

    BT.MAX_CARDS = max(BT.MAX_CARDS, len(targets) + 5)
    print("fetching live (no board lock held)...", flush=True)
    stats = asyncio.run(BT.enrich_bt_appraisal_card(targets))
    print(f"stats: {stats}", flush=True)

    patches = _build_patches(targets, before)
    print(f"\npatches staged: {len(patches):,} "
          f"(of {len(targets):,} candidates fetched)", flush=True)

    if args.dry_run:
        print("\nDRY RUN -- nothing written.")
        return 0
    if not patches:
        print("\nnothing to write.")
        return 0

    size_state = board_patch_size_state(docs)
    _allow_large = args.allow_large or os.environ.get(
        "BOARD_PATCH_ALLOW_LARGE", "").strip().lower() in ("1", "true", "yes")
    if not size_state["ok"] and not _allow_large:
        print(f"\nREFUSING: {size_state['reason']}. Re-run with --allow-large.")
        return 1
    if _allow_large:
        os.environ["BOARD_PATCH_ALLOW_LARGE"] = "1"

    result = None
    for attempt in range(1, _RACE_RETRY_LIMIT + 1):
        try:
            with board_lock(REPO, owner="backfill_yadkin_bt_appraisal_card",
                             wait=_LOCK_WAIT_SECONDS, poll=10):
                result = patch_existing_rows(
                    patches, {"yadkin_bt_card_fix": len(patches)}, docs_dir=docs)
            break
        except (BoardChangedSinceLoad, BoardLockBusy) as exc:
            if attempt == _RACE_RETRY_LIMIT:
                print(f"{type(exc).__name__} {_RACE_RETRY_LIMIT}x in a row, giving up: {exc}",
                      flush=True)
                raise
            print(f"{type(exc).__name__} (attempt {attempt}/{_RACE_RETRY_LIMIT}), "
                  f"retrying...", flush=True)
            time.sleep(5)

    print(f"\nwrote board: patched {result['applied']:,}/{len(patches):,} rows "
          f"(existing: {result['existing']:,}, not_found: {result['not_found']:,}, "
          f"duplicate_key_matches: {result['duplicate_key_matches']:,}, "
          f"unsafe_skipped: {len(result.get('unsafe_identity_skipped') or [])})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
