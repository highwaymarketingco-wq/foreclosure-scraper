#!/usr/bin/env python3
"""One-shot, no-network restatement: read raw['greenwood_corebtpay_delinquent_tax']
(already on every Greenwood SC row that scraper lands) and restate its own
years_delinquent/is_two_year_plus onto raw['two_year_delinquent']/raw['multi_year_
delinquent_tax'], the two shared contract keys gap_matrix.checked_columns() actually
reads.

WHY THIS EXISTS (2026-11-29). greenwood_corebtpay_delinquent_tax.py's fetch() already
computed years_delinquent/is_two_year_plus (needed for its OWN raw['tax_owed'] block)
but never wrote them under the shared keys -- the exact same "data already here, just
under a vendor-specific key" gap enrichment_qpaybill_multiyear_tax.py's own docstring
documents for the qPayBill family. Fixed going forward in the scraper itself (same
commit as this script); this is the one-shot catch-up for rows a backfill run started
with the OLD code lands with (scripts/backfill_greenwood_corebtpay_tax.py, launched
before the fix, still running as a multi-hour background sweep as of this commit --
run this AFTER that backfill's own board write finishes, not before: before it
finishes there is nothing yet to restate, so an early dry-run correctly reports zero
eligible rows, which is not a bug).

Idempotent and additive-only: a row that already carries both keys is left untouched,
so re-running this after greenwood_corebtpay_delinquent_tax.py's OWN now-fixed code
lands fresh data (which already writes both keys itself) is always a safe no-op.

Usage:
    python scripts/backfill_greenwood_corebtpay_multiyear_restate.py --dry-run
    python scripts/backfill_greenwood_corebtpay_multiyear_restate.py --allow-large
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
from foreclosure_scraper.models import Listing  # noqa: E402
from foreclosure_scraper.web_artifact import (  # noqa: E402
    board_lock, board_patch_size_state, patch_existing_rows,
)

_SIG_FIELDS = ("state", "county", "parcel_id", "street_address", "zip_code",
              "case_number", "source_url", "listing_type")
_SOURCE_KEY = "greenwood_corebtpay_delinquent_tax"
_SLUG = "counties_sc.greenwood_corebtpay_delinquent_tax"
_WATCH_KEYS = ("multi_year_delinquent_tax", "two_year_delinquent")
COUNTY = "Greenwood"


def _dedupe_key(rec: dict) -> Optional[str]:
    light = Listing.model_construct(**{k: rec.get(k) for k in _SIG_FIELDS})
    try:
        return light.dedupe_key()
    except Exception:  # noqa: BLE001
        return None


def _restate(raw_block: dict, total_due: Optional[float]) -> dict:
    years = sorted(raw_block.get("years") or [])
    years_delinquent = int(raw_block.get("years_delinquent") or 0)
    patch = {
        "two_year_delinquent": {
            "is_two_year_plus": bool(raw_block.get("is_two_year_plus")),
            "years": years_delinquent,
            "oldest_year": years[0] if years else None,
            "source": _SLUG,
        }
    }
    if years_delinquent >= 2 and years:
        patch["multi_year_delinquent_tax"] = {
            "years": years,
            "years_delinquent": years_delinquent,
            "unpaid_bill_years": int(raw_block.get("unpaid_bill_years") or len(years)),
            "first_year": years[0], "latest_year": years[-1], "year": years[-1],
            "total_due": total_due, "total_owed": total_due,
            "amount_basis": "aggregate_across_years",
            "layers": [_SLUG], "source": _SLUG,
            "parcel_key": raw_block.get("parcel_id"),
        }
    return patch


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--allow-large", action="store_true")
    args = ap.parse_args()

    docs = REPO / "docs"
    lock = contextlib.nullcontext() if args.dry_run else board_lock(
        REPO, owner="backfill_greenwood_corebtpay_multiyear_restate", wait=600, poll=10)

    with lock:
        key_counts: Counter = Counter()
        patches: dict[str, dict] = {}
        scanned = in_scope = already_had_it = no_block = qualified = 0

        for rec in iter_board_rows(docs / "listings.json.gz"):
            scanned += 1
            key = _dedupe_key(rec)
            if key is not None:
                key_counts[key] += 1

            if (rec.get("county") or "").replace(" County", "").strip().lower() != COUNTY.lower() \
                    or (rec.get("state") or "").upper() != "SC":
                continue
            in_scope += 1
            raw = rec.get("raw") or {}
            block = raw.get(_SOURCE_KEY) if isinstance(raw, dict) else None
            if not isinstance(block, dict):
                no_block += 1
                continue
            if isinstance(raw.get("multi_year_delinquent_tax"), dict) and \
                    isinstance(raw.get("two_year_delinquent"), dict):
                already_had_it += 1
                continue
            if key is None:
                continue
            total_due = (raw.get("tax_owed") or {}).get("balance") if isinstance(raw.get("tax_owed"), dict) else None
            raw_patch = _restate(block, total_due)
            patches[key] = {"raw": raw_patch}
            if "multi_year_delinquent_tax" in raw_patch:
                qualified += 1

        collisions = {k for k in patches if key_counts[k] > 1}
        for k in collisions:
            del patches[k]

        print(f"scanned {scanned:,} board rows | {COUNTY} SC rows: {in_scope:,} | "
              f"no {_SOURCE_KEY} block: {no_block:,} | already restated: {already_had_it:,}")
        print(f"newly restated this run (dedupe-safe): {len(patches):,} "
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
