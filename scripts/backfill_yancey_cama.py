#!/usr/bin/env python3
"""One-time backfill: run enrichment_yancey_cama.py's live direct-parcel_id search against
every eligible Yancey NC board row and land the result. Wired into main.py's regular enrich
tail going forward (FORECLOSURE_YANCEY_CAMA=0 to disable) -- this backfill just catches up
the board's EXISTING ~389 rows in one pass, same reasoning as backfill_alamance_tax.py.

Patches both the raw['yancey_cama'] provenance block AND the top-level bedrooms/bathrooms/
living_sqft/year_built fields the module actually fills -- same combined-patch shape as
backfill_gaston_sqft_valtot.py (top-level value keys + a nested "raw" provenance key in one
patch dict), not just the raw key alone.

`before` is captured from the raw board row BEFORE any Listing construction/mutation -- see
scripts/backfill_pender_multiyear_tax.py's own docstring for why this ordering matters.

Usage:
    python scripts/backfill_yancey_cama.py --dry-run
    python scripts/backfill_yancey_cama.py --allow-large
"""
from __future__ import annotations

import argparse
import asyncio
import os
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))

from foreclosure_scraper.board_stream import iter_board_rows  # noqa: E402
from foreclosure_scraper.enrichment_yancey_cama import (  # noqa: E402
    enrich_yancey_cama, RAW_KEY,
)
from foreclosure_scraper.models import Listing  # noqa: E402
from foreclosure_scraper.web_artifact import (  # noqa: E402
    _APPEND_SIG_FIELDS, board_lock, board_patch_size_state, patch_existing_rows,
)

_LIGHT_FIELDS = _APPEND_SIG_FIELDS + ("raw", "state", "county", "parcel_id",
                                      "bedrooms", "bathrooms", "living_sqft", "year_built")
_TOP_FIELDS = ("bedrooms", "bathrooms", "living_sqft", "year_built")
COUNTY = "Yancey"
STATE = "NC"


def _light(rec: dict) -> Listing:
    return Listing.model_construct(**{k: rec.get(k) for k in _LIGHT_FIELDS})


def _collect_candidates(docs: Path) -> tuple[dict[str, Listing], dict[str, dict]]:
    """Returns (candidates, before) -- `before[key]` is each row's pre-mutation field
    snapshot, captured before any Listing is constructed or enriched."""
    cands: dict[str, Listing] = {}
    before: dict[str, dict] = {}
    for rec in iter_board_rows(docs / "listings.json.gz"):
        if (rec.get("state") or "").strip().upper() != STATE:
            continue
        if (rec.get("county") or "").replace(" County", "").strip().lower() != COUNTY.lower():
            continue
        if not (rec.get("parcel_id") or "").strip():
            continue
        raw_before = rec.get("raw")
        if isinstance(raw_before, dict) and isinstance(raw_before.get(RAW_KEY), dict):
            continue  # already done -- never a candidate at all
        li = _light(rec)
        try:
            key = li.dedupe_key()
        except Exception:  # noqa: BLE001
            continue
        before[key] = {f: rec.get(f) for f in _TOP_FIELDS}
        cands[key] = li
    return cands, before


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--allow-large", action="store_true")
    args = ap.parse_args()

    docs = REPO / "docs"
    candidates, before = _collect_candidates(docs)
    print(f"Yancey NC candidates with a parcel_id, not already done: {len(candidates):,}")
    if not candidates:
        print("\nnothing to do.")
        return 0

    listings = list(candidates.values())
    stats = asyncio.run(enrich_yancey_cama(listings))
    print(f"\nstats: {stats}")

    patches: dict[str, dict] = {}
    filled = {f: 0 for f in _TOP_FIELDS}
    for key, li in candidates.items():
        b = before[key]
        patch: dict = {}
        for f in _TOP_FIELDS:
            new_val = getattr(li, f, None)
            if new_val is not None and b.get(f) is None:
                patch[f] = new_val
                filled[f] += 1
        if isinstance(li.raw, dict) and isinstance(li.raw.get(RAW_KEY), dict):
            patch["raw"] = {RAW_KEY: li.raw[RAW_KEY]}
        if patch:
            patches[key] = patch
    print(f"\npatches staged: {len(patches):,} | filled by field: {filled}")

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

    with board_lock(REPO, owner="backfill_yancey_cama", wait=600, poll=10):
        result = patch_existing_rows(patches, {"filled": filled}, docs_dir=docs)
    print(f"\nwrote board: patched {result['applied']:,}/{len(patches):,} rows "
          f"(existing: {result['existing']:,}, not_found: {result['not_found']:,})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
