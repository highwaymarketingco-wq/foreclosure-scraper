#!/usr/bin/env python3
"""Scoped, SAFE version of scripts/run_parcel_from_geo.py for Marion County SC only --
that script uses load_board() directly, which on this board's current size (637,000+
rows) risks the Mac's memory ceiling, especially while another board process is
active (see feedback_one_board_process_8gb.md). This script uses the same streaming
iter_board_rows()/patch_existing_rows() discipline every other backfill this session
has used instead.

WHY THIS EXISTS. docs/gap_matrix/declined_registry.json's own Marion SC
assessed_value/lot_size entries (2026-11-17) found a real, live source on the WTH
'tgis' platform (marionsc.wthgis.com, DSID=1064 -- Land Value/Building Value/Total
Acres all confirmed populated) but declined to bind it: 0/280 Marion board rows
carried a parcel_id, and a surname-only search is not a safe binding key. Those
entries explicitly say "if Marion board rows ever gain a parcel_id... this should
be re-attempted, not re-researched from scratch." enrichment_parcel_from_geo.py
already does exactly this resolution generically (SC -> SCDOT SC_Parcels,
point-in-polygon on lat/lng, with a geocode-then-point-query fallback for
address-only rows) -- it was simply never run scoped to this county. Live-checked
2026-11-29: Marion now has 108/287 rows with real latitude/longitude (up from the
0 parcel_id the original entry found -- the geo data itself was already there, just
never fed through this resolver), plus 217/287 with a street_address for the
fallback path.

This script ONLY resolves parcel_id (via the existing, unmodified
enrich_parcel_from_geo()) -- it does NOT touch the wthgis assessed_value/lot_size
backfill itself. That is the natural next step once parcel_id lands here, in a
SEPARATE follow-up script, so each piece can be verified independently.

Usage:
    python scripts/backfill_marion_parcel_from_geo.py --dry-run
    python scripts/backfill_marion_parcel_from_geo.py --allow-large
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
from foreclosure_scraper.enrichment_parcel_from_geo import enrich_parcel_from_geo  # noqa: E402
from foreclosure_scraper.models import Listing  # noqa: E402
from foreclosure_scraper.web_artifact import (  # noqa: E402
    _APPEND_SIG_FIELDS, board_lock, board_patch_size_state, patch_existing_rows,
)

_LIGHT_FIELDS = _APPEND_SIG_FIELDS + ("raw", "state", "county", "parcel_id",
                                      "latitude", "longitude", "street_address",
                                      "zip_code", "city")
COUNTY = "Marion"
STATE = "SC"


def _light(rec: dict) -> Listing:
    return Listing.model_construct(**{k: rec.get(k) for k in _LIGHT_FIELDS})


def _collect_candidates(docs: Path) -> tuple[dict[str, Listing], dict[str, dict]]:
    cands: dict[str, Listing] = {}
    before: dict[str, dict] = {}
    for rec in iter_board_rows(docs / "listings.json.gz"):
        if (rec.get("state") or "").strip().upper() != STATE:
            continue
        if (rec.get("county") or "").replace(" County", "").strip().lower() != COUNTY.lower():
            continue
        if (rec.get("parcel_id") or "").strip():
            continue  # already done -- never a candidate at all
        li = _light(rec)
        try:
            key = li.dedupe_key()
        except Exception:  # noqa: BLE001
            continue
        before[key] = {"parcel_id": rec.get("parcel_id")}
        cands[key] = li
    return cands, before


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--allow-large", action="store_true")
    args = ap.parse_args()

    docs = REPO / "docs"
    candidates, before = _collect_candidates(docs)
    print(f"Marion SC candidates with no parcel_id: {len(candidates):,}")
    if not candidates:
        print("\nnothing to do.")
        return 0

    listings = list(candidates.values())
    stats = asyncio.run(enrich_parcel_from_geo(listings))
    print(f"\nstats: {stats}")

    patches: dict[str, dict] = {}
    for key, li in candidates.items():
        if li.parcel_id and not before[key].get("parcel_id"):
            patch = {"parcel_id": li.parcel_id}
            if isinstance(li.raw, dict) and isinstance(li.raw.get("parcel_from_geo"), dict):
                patch["raw"] = {"parcel_from_geo": li.raw["parcel_from_geo"]}
            patches[key] = patch
    print(f"\npatches staged: {len(patches):,}")

    if args.dry_run:
        print("\nDRY RUN -- nothing written.")
        for key, p in list(patches.items())[:5]:
            print(" ", p.get("parcel_id"))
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

    with board_lock(REPO, owner="backfill_marion_parcel_from_geo", wait=900, poll=10):
        result = patch_existing_rows(patches, {"resolved": len(patches)}, docs_dir=docs)
    print(f"\nwrote board: patched {result['applied']:,}/{len(patches):,} rows "
          f"(existing: {result['existing']:,}, not_found: {result['not_found']:,})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
