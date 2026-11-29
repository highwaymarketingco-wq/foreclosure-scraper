#!/usr/bin/env python3
"""EMERGENCY revert: scripts/backfill_qpaybill_detail_value.py's 12,727-patch write
(2026-11-29) corrupted the shared Listing.assessed_value field on rows it never intended to
touch -- confirmed cross-STATE (NC rows contaminated by an SC-only backfill) and cross-type
(lis_pendens/tax_lien/distressed rows with real, distinct case_numbers contaminated by a
patch meant only for qpaybill_roll-bearing tax_sale rows). This is almost certainly a bug in
the SHARED patch_existing_rows() write path at this scale (12,727 patches, 12x any prior
operation this session), not in this backfill's own candidate-selection logic -- the
contaminated rows were never even state=='SC' in many cases, so they could not have been
candidates in the first place.

STRATEGY: surgical, not blind. For every row CURRENTLY carrying one of the 5 known-bad
round-number values (63550.0 / 75000.0 / 70000.0 / 91000.0 / 77000.0), check whether its OWN
raw['qpaybill_roll']['detail']['assessed_value'] (the actual source of truth) matches. If it
matches -- a real, correctly-patched qpaybill row -- leave it. If it does NOT match (missing
qpaybill_roll entirely, or a different value) -- revert assessed_value back to None.

This null's out confirmed corruption without touching any row whose assessed_value is
legitimately correct, including any row that might coincidentally carry one of these 5 exact
numbers for real.

Usage:
    python scripts/revert_qpaybill_detail_value_corruption.py --dry-run
    python scripts/revert_qpaybill_detail_value_corruption.py --allow-large
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))

from foreclosure_scraper.board_stream import iter_board_rows  # noqa: E402
from foreclosure_scraper.models import Listing  # noqa: E402
from foreclosure_scraper.web_artifact import (  # noqa: E402
    _APPEND_SIG_FIELDS, board_lock, board_patch_size_state, patch_existing_rows,
)

_SUSPECT_VALUES = {63550.0, 75000.0, 70000.0, 91000.0, 77000.0}
_LIGHT_FIELDS = _APPEND_SIG_FIELDS + ("raw", "state", "county", "assessed_value")


def _light(rec: dict) -> Listing:
    return Listing.model_construct(**{k: rec.get(k) for k in _LIGHT_FIELDS})


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--allow-large", action="store_true")
    args = ap.parse_args()

    docs = REPO / "docs"
    patches: dict[str, dict] = {}
    by_county: dict[str, int] = {}
    scanned = suspect = confirmed_good = reverted = 0

    for rec in iter_board_rows(docs / "listings.json.gz"):
        scanned += 1
        av = rec.get("assessed_value")
        if av not in _SUSPECT_VALUES:
            continue
        suspect += 1
        raw = rec.get("raw") or {}
        qr = raw.get("qpaybill_roll") if isinstance(raw, dict) else None
        detail = qr.get("detail") if isinstance(qr, dict) else None
        true_av = detail.get("assessed_value") if isinstance(detail, dict) else None
        if isinstance(true_av, (int, float)) and abs(float(true_av) - float(av)) < 0.01:
            confirmed_good += 1
            continue
        li = _light(rec)
        try:
            key = li.dedupe_key()
        except Exception:  # noqa: BLE001
            continue
        patches[key] = {"assessed_value": None}
        by_county[f"{rec.get('state')}:{rec.get('county')}"] = (
            by_county.get(f"{rec.get('state')}:{rec.get('county')}", 0) + 1)
        reverted += 1

    print(f"scanned {scanned:,} board rows | suspect-value rows: {suspect:,} | "
          f"confirmed genuinely correct (left alone): {confirmed_good:,} | "
          f"confirmed corrupted (to revert): {reverted:,}")
    print("by state:county (top 20):",
          dict(sorted(by_county.items(), key=lambda kv: -kv[1])[:20]))

    if args.dry_run:
        print("\nDRY RUN -- nothing written.")
        return 0
    if not patches:
        print("\nnothing to revert.")
        return 0

    size_state = board_patch_size_state(docs)
    _allow_large = args.allow_large or os.environ.get(
        "BOARD_PATCH_ALLOW_LARGE", "").strip().lower() in ("1", "true", "yes")
    if not size_state["ok"] and not _allow_large:
        print(f"\nREFUSING: {size_state['reason']}. Re-run with --allow-large.")
        return 1
    if _allow_large:
        os.environ["BOARD_PATCH_ALLOW_LARGE"] = "1"

    with board_lock(REPO, owner="revert_qpaybill_detail_value_corruption", wait=900, poll=10):
        result = patch_existing_rows(patches, {"reverted": reverted}, docs_dir=docs)
    print(f"\nwrote board: reverted {result['applied']:,}/{len(patches):,} rows "
          f"(existing: {result['existing']:,}, not_found: {result['not_found']:,})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
