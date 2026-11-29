#!/usr/bin/env python3
"""One-shot, no-network restatement: run enrich_dorchester_two_year_delinquent() and
enrich_florence_two_year_delinquent() over every SC Dorchester/Florence row that already
carries its own source block but never got multi_year_delinquent_tax restated from it --
the same "wrote the 2-year flag, never the full block" gap this session already fixed for
qPayBill, Greenwood corebtpay and Johnston crosswalk. Fixed at the source (same commit as
this script) in both enrichment_dorchester_two_year_delinquent.py and
enrichment_florence_two_year_delinquent.py; this is the one-shot catch-up for rows already
on the board before that fix existed.

Confirmed live before building this: Dorchester 1,058/1,058 rows with
raw['billtrax_dorchester_delinquent_tax'] had raw['two_year_delinquent'], zero had
raw['multi_year_delinquent_tax'] (118 genuinely qualify, 2+ matured years). Florence
195/195 rows with raw['florence_tax_inquiry'] had raw['two_year_delinquent'], zero had
raw['multi_year_delinquent_tax'] (2 genuinely qualify).

Pure compute, no network. Idempotent and additive-only.

Usage:
    python scripts/backfill_dorchester_florence_multiyear_restate.py --dry-run
    python scripts/backfill_dorchester_florence_multiyear_restate.py --allow-large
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
from foreclosure_scraper.enrichment_dorchester_two_year_delinquent import (  # noqa: E402
    enrich_dorchester_two_year_delinquent,
)
from foreclosure_scraper.enrichment_florence_two_year_delinquent import (  # noqa: E402
    enrich_florence_two_year_delinquent,
)
from foreclosure_scraper.models import Listing  # noqa: E402
from foreclosure_scraper.web_artifact import (  # noqa: E402
    board_lock, board_patch_size_state, patch_existing_rows,
)

_SIG_FIELDS = ("state", "county", "parcel_id", "street_address", "zip_code",
              "case_number", "source_url", "listing_type")
_WATCH_KEYS = ("multi_year_delinquent_tax", "two_year_delinquent")

TARGETS = [
    ("Dorchester", "billtrax_dorchester_delinquent_tax", enrich_dorchester_two_year_delinquent),
    ("Florence", "florence_tax_inquiry", enrich_florence_two_year_delinquent),
]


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
        REPO, owner="backfill_dorchester_florence_multiyear_restate", wait=600, poll=10)

    with lock:
        key_counts: Counter = Counter()
        all_patches: dict[str, dict] = {}
        total_qualified = 0

        for rec in iter_board_rows(docs / "listings.json.gz"):
            key = _dedupe_key(rec)
            if key is not None:
                key_counts[key] += 1

        for county, src_key, enrich_fn in TARGETS:
            candidates: dict[str, Listing] = {}
            before: dict[str, dict] = {}
            in_scope = no_block = already_done = 0

            for rec in iter_board_rows(docs / "listings.json.gz"):
                if (rec.get("county") or "").replace(" County", "").strip().lower() != county.lower() \
                        or (rec.get("state") or "").upper() != "SC":
                    continue
                in_scope += 1
                raw = rec.get("raw") or {}
                if not isinstance(raw, dict) or not isinstance(raw.get(src_key), dict):
                    no_block += 1
                    continue
                if isinstance(raw.get("multi_year_delinquent_tax"), dict) and \
                        isinstance(raw.get("two_year_delinquent"), dict):
                    already_done += 1
                    continue
                key = _dedupe_key(rec)
                if key is None or key_counts[key] > 1:
                    continue
                before[key] = {k: raw.get(k) for k in _WATCH_KEYS}
                candidates[key] = Listing.model_construct(
                    state=rec.get("state"), county=rec.get("county"),
                    parcel_id=rec.get("parcel_id"), raw=dict(raw))

            print(f"{county}: in_scope={in_scope:,} no_{src_key}={no_block:,} "
                  f"already_done={already_done:,} candidates={len(candidates):,}")

            if candidates:
                stats = enrich_fn(list(candidates.values()))
                print(f"  enrich stats: {stats}")

            qualified = 0
            for key, li in candidates.items():
                raw_patch = {k: li.raw[k] for k in _WATCH_KEYS
                            if li.raw.get(k) and li.raw.get(k) != before[key].get(k)}
                if raw_patch:
                    all_patches[key] = {"raw": raw_patch}
                    if raw_patch.get("multi_year_delinquent_tax"):
                        qualified += 1
            total_qualified += qualified
            print(f"  newly restated: {len([k for k in candidates if k in all_patches]):,} "
                  f"(of which {qualified:,} multi_year_delinquent_tax)")

        print(f"\nTOTAL patches across both counties: {len(all_patches):,} "
              f"(of which {total_qualified:,} carry a real multi_year_delinquent_tax)")

        if args.dry_run:
            print("\nDRY RUN -- nothing written.")
            return 0
        if not all_patches:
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

        result = patch_existing_rows(all_patches, {"qualified": total_qualified}, docs_dir=docs)
        print(f"\nwrote board: patched {result['applied']}/{len(all_patches)} rows "
              f"(existing: {result['existing']:,}, not_found: {result['not_found']})")
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
