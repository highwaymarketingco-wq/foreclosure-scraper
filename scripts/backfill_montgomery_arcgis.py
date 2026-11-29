#!/usr/bin/env python3
"""Backfill: run enrichment_arcgis.enrich()'s Montgomery NC catch-up (added
2026-11-28 -- see enrichment_arcgis._missing_cama_detail / NC_GIS["Montgomery"])
against the board's existing Montgomery rows and patch the results.

Montgomery's local parcel_cache (data/parcel_cache/montgomery.sqlite, 60,777
rows) has living_sqft NULL on every row and no bedrooms/bathrooms column at
all, even though the live www.webgis.net ArcGIS layer carries real
Num_Bedrms/Num_Baths/FinishedAr/DeedBook/DeedPage/TransDate/SalesAmt/TotASVCur
data -- enrich()'s own parcel-cache fast path would otherwise return on a cache
hit before this new data is ever looked up (same problem _missing_cohort_flags
already documents for Gaston). This backfill is the one-shot catch-up for rows
already on the board; enrich() itself handles any NEW Montgomery row going
forward through the normal pipeline.

Scoped pre-filter (bedrooms/bathrooms/living_sqft all empty AND
raw.gis.cama_detail_checked not yet set) mirrors _missing_cama_detail exactly,
so this never re-queries a row enrich() has already settled -- whether it
found real CAMA data or confirmed the parcel is genuinely CAMA-sparse (e.g. a
vacant lot).

Usage:
    python scripts/backfill_montgomery_arcgis.py --dry-run --max-rows 10
    python scripts/backfill_montgomery_arcgis.py --max-rows 751 --allow-large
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
from foreclosure_scraper.enrichment_arcgis import enrich  # noqa: E402
from foreclosure_scraper.models import Listing  # noqa: E402
from foreclosure_scraper.web_artifact import (  # noqa: E402
    BoardChangedSinceLoad, BoardLockBusy, _APPEND_SIG_FIELDS, board_lock,
    board_patch_size_state, patch_existing_rows,
)

_LIGHT_FIELDS = _APPEND_SIG_FIELDS + (
    "raw", "latitude", "longitude", "owner_name", "market_value", "tax_value",
    "living_sqft", "acreage", "bedrooms", "bathrooms", "year_built", "zoning",
)
# Every field enrich() can mutate on a Listing -- diffed before/after to build
# the patch. Deliberately excludes parcel_id/street_address: _apply_attrs only
# ever writes those when _match_confident, and this backfill's candidates all
# already carry a board parcel_id, so touching either here would risk
# overwriting a correct existing value with a same-ish GIS match. raw is
# diffed separately below (just the "gis" sub-dict enrich() actually touches).
_WATCH_FIELDS = ("latitude", "longitude", "owner_name", "market_value", "tax_value",
                 "living_sqft", "acreage", "bedrooms", "bathrooms", "year_built", "zoning")


def _light(rec: dict) -> Listing:
    return Listing.model_construct(**{k: rec.get(k) for k in _LIGHT_FIELDS})


def _eligible(li: Listing) -> bool:
    if (li.state or "").upper() != "NC":
        return False
    if (li.county or "").replace(" County", "").strip() != "Montgomery":
        return False
    # Scoped to rows that already have a parcel_id, same discipline as the
    # Watauga/Dare backfills: dedupe_key() falls back to a url:/no-zip-addr: key
    # for an identity-less row, both confirmed non-unique at scale (see
    # feedback_dedupe_key_url_fallback_landmine). A parcel_id-less Montgomery row
    # never takes enrich()'s fast path anyway (its outer `if li.parcel_id and
    # (...)` gate is False), so it already reaches the live NC_GIS query through
    # the NORMAL route on any regular enrich() pass -- it does not need this
    # one-shot catch-up.
    if not li.parcel_id:
        return False
    if li.bedrooms or li.bathrooms or li.living_sqft:
        return False
    gis = li.raw.get("gis") if isinstance(li.raw, dict) else None
    return not (isinstance(gis, dict) and gis.get("cama_detail_checked"))


def _collect_candidates(docs: Path, max_rows: int) -> tuple[dict[str, Listing], dict[str, dict]]:
    cands: dict[str, Listing] = {}
    before: dict[str, dict] = {}
    for rec in iter_board_rows(docs / "listings.json.gz"):
        if len(cands) >= max_rows:
            break
        li = _light(rec)
        if not _eligible(li):
            continue
        try:
            key = li.dedupe_key()
        except Exception:  # noqa: BLE001
            continue
        before[key] = {f: getattr(li, f, None) for f in _WATCH_FIELDS}
        before[key]["gis"] = dict(li.raw.get("gis", {})) if isinstance(li.raw, dict) else {}
        cands[key] = li
    return cands, before


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--allow-large", action="store_true")
    ap.add_argument("--max-rows", type=int, default=50)
    args = ap.parse_args()

    docs = REPO / "docs"
    candidates, before = _collect_candidates(docs, args.max_rows)
    print(f"NC Montgomery candidates needing a CAMA-detail catch-up: {len(candidates):,} "
          f"(this invocation capped at --max-rows {args.max_rows:,})")
    if not candidates:
        print("\nnothing to do.")
        return 0

    listings = list(candidates.values())
    stats = asyncio.run(enrich(listings, concurrency=8))
    print(f"\nenrich() ran on {len(stats):,} listings")

    patches: dict[str, dict] = {}
    cama_filled = 0
    for key, li in candidates.items():
        b = before[key]
        patch: dict = {}
        for f in _WATCH_FIELDS:
            new = getattr(li, f, None)
            if new not in (None, "", 0) and new != b.get(f):
                patch[f] = new
        gis_now = li.raw.get("gis", {}) if isinstance(li.raw, dict) else {}
        gis_before = b.get("gis", {})
        gis_patch = {k: v for k, v in gis_now.items() if gis_now.get(k) != gis_before.get(k)}
        if gis_patch:
            patch["raw"] = {"gis": {**gis_before, **gis_patch}}
        if patch:
            patches[key] = patch
            if any(f in patch for f in ("bedrooms", "bathrooms", "living_sqft")):
                cama_filled += 1
    print(f"\npatches staged: {len(patches):,} (of which {cama_filled:,} carry new "
          f"bedrooms/bathrooms/living_sqft)")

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

    # Same lock-wait + outer-retry pattern as backfill_watauga_tax_search.py /
    # backfill_dare_tax_search.py (added 2026-11-28 after a live TOCTOU race found
    # there) -- board_lock's own wait=/poll= covers ordinary contention; the outer
    # loop additionally covers BoardChangedSinceLoad and gives real headroom beyond
    # one 600s window.
    _ATTEMPTS = 8
    result = None
    for attempt in range(_ATTEMPTS):
        try:
            with board_lock(REPO, owner="montgomery_arcgis_backfill", wait=600, poll=10):
                result = patch_existing_rows(patches, {"cama_filled": cama_filled}, docs_dir=docs)
            break
        except (BoardLockBusy, BoardChangedSinceLoad) as exc:
            if attempt == _ATTEMPTS - 1:
                raise
            print(f"  board write contention (attempt {attempt + 1}/{_ATTEMPTS}), retrying: "
                  f"{type(exc).__name__}: {exc}")

    print(f"\nwrote board: patched {result['applied']}/{len(patches)} rows "
          f"(existing: {result['existing']:,}, not_found: {result['not_found']})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
