#!/usr/bin/env python3
"""Backfill: run enrichment_bt_appraisal_card.py's REAL, full eligibility (board parcel_id
present + card_url() resolves + no living_sqft yet -- NOT restricted to rows carrying a cached
alternate id) against ONE named TENANTS county's existing board rows.

GENERIC, replaces one-off per-county scripts going forward (the first of these,
scripts/backfill_yadkin_bt_appraisal_card.py, stays as-is for its own historical record --
this script covers any county named via --county, including Yadkin again if ever needed).

WHY A SEPARATE, SCOPED SCRIPT instead of scripts/backfill_yadkin_person_bt.py's shape: that
script holds board_lock() for its ENTIRE live-fetch duration, not just the final write --
risky under sustained concurrent Mac cron activity. This mirrors scripts/backfill_dare_tax_
search.py's safer pattern: fetch live with NO lock held, then take the lock only around the
final patch_existing_rows() write.

SCOPE WIDENED 2026-11-30 (found via a workflow investigating Anson): the first version of
this script required raw['parcel_from_address']['cache_ids'] to be present, because it was
built specifically to test the alt-id fallback. But enrich_bt_appraisal_card()'s OWN
eligibility filter (source ~line 323) is broader -- `li.parcel_id and card_url(county,
parcel_id) and not li.living_sqft` -- it does NOT require cache_ids; cache_ids are only an
OPPORTUNISTIC fallback the function tries internally after a primary-id fetch already failed.
Measured live: Scotland had 2,531 real-eligible rows under the broad filter vs only 17 under
the old cache_ids-only filter; Moore 1,542 vs 30; Yadkin 1,360 vs 17; McDowell 1,222 vs 34;
Caswell 641 vs 0. The old narrow filter was leaving the overwhelming majority of each county's
real backlog completely untried. This version uses the broad filter; cache_ids-having rows are
still correctly handled, since enrich_bt_appraisal_card() itself tries the cached alt id
whenever the primary id fails -- nothing about the alt-id mechanism is lost, only the
unnecessary pre-filter that kept it from ever running on everything else.

SCOPE: only rows in the named county matching the REAL function's own eligibility, and not
already carrying a usable raw['bt_appraisal_card']. Idempotent: re-running after a partial
apply only re-touches rows still missing real card data. --limit caps how many eligible rows
one run processes (useful for staging a very large county across several runs); omit it to
process everything found.

Usage:
    python scripts/backfill_tenants_bt_appraisal_card.py --county Moore --dry-run
    python scripts/backfill_tenants_bt_appraisal_card.py --county Moore --apply --allow-large
    python scripts/backfill_tenants_bt_appraisal_card.py --county Moore --apply --allow-large --limit 500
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


def _really_eligible(rec: dict, county: str) -> bool:
    """Mirrors enrich_bt_appraisal_card()'s own filter exactly -- no cache_ids requirement."""
    pid = rec.get("parcel_id")
    if not pid or not BT.card_url(county, pid):
        return False
    return not rec.get("living_sqft")


def _already_has_card(rec: dict) -> bool:
    raw = rec.get("raw")
    card = raw.get("bt_appraisal_card") if isinstance(raw, dict) else None
    return isinstance(card, dict) and (
        card.get("heated_sqft") is not None or card.get("appraised_value") is not None)


def _collect_candidates(docs: Path, county: str,
                         limit: int | None = None) -> tuple[list[Listing], dict[str, dict]]:
    """(targets, before) -- before[dedupe_key] is a snapshot of the watched fields taken
    BEFORE any fetch/mutation, so the diff at the end reflects only this run's real change."""
    targets: list[Listing] = []
    before: dict[str, dict] = {}
    for rec in iter_board_rows(docs / "listings.json.gz"):
        if (rec.get("state") or "").upper() != "NC":
            continue
        if canonical_county(rec.get("county")) != county:
            continue
        if not _really_eligible(rec, county):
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
        if limit and len(targets) >= limit:
            break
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
    ap.add_argument("--county", required=True, help="NC county name, e.g. Moore")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--allow-large", action="store_true")
    ap.add_argument("--limit", type=int, default=None,
                     help="Cap how many eligible rows this run processes (stage a huge county "
                          "across several runs). Omit to process everything found.")
    args = ap.parse_args()
    county = canonical_county(args.county) or args.county

    docs = REPO / "docs"
    print(f"collecting {county} candidates (streaming, read-only)...", flush=True)
    targets, before = _collect_candidates(docs, county, limit=args.limit)
    print(f"{county} real-eligible rows (parcel_id + card_url resolves + no living_sqft), "
          f"not already carrying real card data: {len(targets):,}"
          + (f" (capped at --limit {args.limit:,})" if args.limit else ""), flush=True)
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
            with board_lock(REPO, owner=f"backfill_tenants_bt_appraisal_card_{county}",
                             wait=_LOCK_WAIT_SECONDS, poll=10):
                result = patch_existing_rows(
                    patches, {f"{county.lower()}_bt_card_fix": len(patches)}, docs_dir=docs)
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
