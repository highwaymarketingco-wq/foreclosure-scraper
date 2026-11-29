#!/usr/bin/env python3
"""One-shot, no-network restatement: run enrichment_johnston_two_year_delinquent.
enrich_johnston_two_year_delinquent() over every Johnston NC row that already carries
raw['johnston_delinquent_tax_crosswalk'] but never got multi_year_delinquent_tax restated
from it (the two_year_delinquent half was already correctly landed by this same module's
original 2026-10-20 build; multi_year_delinquent_tax was added 2026-11-29, same commit as
this script).

Pure compute, no network: reads raw['johnston_delinquent_tax_crosswalk']['delinquent_by_year']
(already on every one of these 185 rows) and is status/year-based, not a new fetch.
Idempotent and additive-only: a row that already carries multi_year_delinquent_tax is skipped
(the function's own _already_done() check).

Usage:
    python scripts/backfill_johnston_multiyear_restate.py --dry-run
    python scripts/backfill_johnston_multiyear_restate.py --allow-large
"""
from __future__ import annotations

import argparse
import contextlib
import os
import sys
from collections import Counter
from pathlib import Path
from typing import Optional

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))

from foreclosure_scraper.board_stream import iter_board_rows  # noqa: E402
from foreclosure_scraper.enrichment_johnston_two_year_delinquent import (  # noqa: E402
    enrich_johnston_two_year_delinquent,
)
from foreclosure_scraper.models import Listing  # noqa: E402
from foreclosure_scraper.web_artifact import (  # noqa: E402
    board_lock, board_patch_size_state, patch_existing_rows,
)

_SIG_FIELDS = ("state", "county", "parcel_id", "street_address", "zip_code",
              "case_number", "source_url", "listing_type")
_SRC_KEY = "johnston_delinquent_tax_crosswalk"
_WATCH_KEYS = ("multi_year_delinquent_tax", "two_year_delinquent")
COUNTY = "Johnston"


def _dedupe_key(rec: dict) -> Optional[str]:
    light = Listing.model_construct(**{k: rec.get(k) for k in _SIG_FIELDS})
    try:
        return light.dedupe_key()
    except Exception:  # noqa: BLE001
        return None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--allow-large", action="store_true")
    args = ap.parse_args()

    docs = REPO / "docs"
    lock = contextlib.nullcontext() if args.dry_run else board_lock(
        REPO, owner="backfill_johnston_multiyear_restate", wait=600, poll=10)

    with lock:
        key_counts: Counter = Counter()
        candidates: dict[str, Listing] = {}
        before: dict[str, dict] = {}
        scanned = in_scope = no_block = already_done = 0

        for rec in iter_board_rows(docs / "listings.json.gz"):
            scanned += 1
            key = _dedupe_key(rec)
            if key is not None:
                key_counts[key] += 1

            if (rec.get("county") or "").replace(" County", "").strip().lower() != COUNTY.lower() \
                    or (rec.get("state") or "").upper() != "NC":
                continue
            in_scope += 1
            raw = rec.get("raw") or {}
            if not isinstance(raw, dict) or not isinstance(raw.get(_SRC_KEY), dict):
                no_block += 1
                continue
            if isinstance(raw.get("multi_year_delinquent_tax"), dict) and \
                    isinstance(raw.get("two_year_delinquent"), dict):
                already_done += 1
                continue
            if key is None:
                continue
            before[key] = {k: raw.get(k) for k in _WATCH_KEYS}
            candidates[key] = Listing.model_construct(
                state=rec.get("state"), county=rec.get("county"), parcel_id=rec.get("parcel_id"),
                raw=dict(raw))

        print(f"scanned {scanned:,} board rows | {COUNTY} NC rows: {in_scope:,} | "
              f"no {_SRC_KEY} block: {no_block:,} | already restated: {already_done:,} | "
              f"candidates: {len(candidates):,}")

        qualified = 0
        if candidates:
            stats = enrich_johnston_two_year_delinquent(list(candidates.values()))
            print(f"enrich stats: {stats}")

        patches: dict[str, dict] = {}
        for key, li in candidates.items():
            raw_patch = {k: li.raw[k] for k in _WATCH_KEYS
                        if li.raw.get(k) and li.raw.get(k) != before[key].get(k)}
            if raw_patch:
                patches[key] = {"raw": raw_patch}
                if raw_patch.get("multi_year_delinquent_tax"):
                    qualified += 1

        collisions = {k for k in patches if key_counts[k] > 1}
        for k in collisions:
            del patches[k]

        print(f"\nnewly restated this run (dedupe-safe): {len(patches):,} "
              f"(of which {qualified:,} carry a real multi_year_delinquent_tax) "
              f"| dropped as dedupe_key collisions: {len(collisions):,}")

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

        result = patch_existing_rows(patches, {"qualified": qualified}, docs_dir=docs)
        print(f"\nwrote board: patched {result['applied']}/{len(patches)} rows "
              f"(existing: {result['existing']:,}, not_found: {result['not_found']})")
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
