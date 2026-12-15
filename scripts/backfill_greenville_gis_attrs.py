#!/usr/bin/env python3
"""Greenville SC-scoped catch-up for enrichment_gis_attrs.py.

WHY THIS EXISTS. gap_matrix.py (2026-12-14 run) found Greenville SC -- 226,149 board
rows, 24.7% of the whole board, by far the single biggest county -- reading 0-1.5%
yield across dozens of per-row signals at once (sqft, beds_baths, lot_size,
assessed_value family, owner_name, plus several unrelated signal families this script
does not touch). Checked live (streamed, county-filtered, never a full board load):
only 2,539/226,149 (1.1%) of Greenville's rows carry raw['gis']['queried'] -- i.e.
enrichment_gis_attrs.py has essentially never run against this county, the same
dormant-producer shape documented board-wide in project_gis_attrs_boardwide_dormant_
2026-10-23 and already fixed the same way for Mecklenburg and Lexington.

Every piece this needs already exists:
  * parcel_cache.py already has Greenville's ArcGIS layer configured
    (PARCEL_LAYERS["Greenville"], www.gcgis.org/arcgis3/.../GreenvilleNJ/QueryLayers,
    244,178 parcels, PIN-keyed) and its FACT_MAPS overlay (bedrooms=BEDROOMS,
    bathrooms=BATHRMS/HALFBATH).
  * data/parcel_cache/greenville.sqlite already exists and was refreshed 2026-12-13 --
    the expensive live-query part of this work is already done; what is missing is
    purely the join-and-patch step onto the board.
  * scripts/backfill_gis_attrs_boardwide.py (the un-scoped board-wide sweep) has no
    per-county scope and walks the board in file order, so there is no guarantee it
    reaches Greenville's rows in any bounded number of runs. This script is that
    scope -- the same Lexington-scoped pattern (backfill_lexington_gis_attrs.py),
    verbatim except for the state/county filter.

NOT in scope here: Greenville's other near-0% signals from the same gap_matrix run
(atty_legal_description, atty_deed_ref, liens, atty_rod_lien_checked, divorce,
marriage_license, repeat_tax_loss, deed_chain family, comps/comps_tight) are read by
DIFFERENT enrichers entirely -- enrich_gis_attrs() does not write any of them. This
script only ever touches the fields enrich_gis_attrs() itself writes (assessed_value,
market_value, tax_value, living_sqft, year_built, acreage, land_use, owner_name,
bedrooms, bathrooms via parcel_cache_join).

SAFETY. Same guarantees as backfill_lexington_gis_attrs.py / backfill_gis_attrs_
boardwide.py: patch_existing_rows only (never load_board()/write_artifact()), trimmed
raw keys (board-scale memory safety), deepcopy'd before/after raw-dict snapshots
(enrich_gis_attrs mutates raw['gis'] in place), the GLOBAL shared-fallback-point
pre-pass kept board-wide (a Greenville row's lat/lng can coincide with a point shared
by OTHER counties' rows, so this check cannot be county-scoped without losing
correctness), and board_lock() with a real wait/poll (never forces past a held lock).

    python scripts/backfill_greenville_gis_attrs.py --dry-run --max-rows 3000
    BOARD_PATCH_ALLOW_LARGE=1 python scripts/backfill_greenville_gis_attrs.py --allow-large --max-rows 3000
"""
from __future__ import annotations

import argparse
import asyncio
import copy
import os
import sys
from collections import Counter
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))

from foreclosure_scraper.block_binding import FALLBACK_POINT_MIN_ROWS  # noqa: E402
from foreclosure_scraper.board_stream import iter_board_rows  # noqa: E402
from foreclosure_scraper.enrichment_gis_attrs import enrich_gis_attrs  # noqa: E402
from foreclosure_scraper.models import Listing  # noqa: E402
from foreclosure_scraper.web_artifact import (  # noqa: E402
    _APPEND_SIG_FIELDS, BoardLockBusy, board_lock, board_patch_size_state, patch_existing_rows,
)

STATE, COUNTY = "SC", "Greenville"

_LIGHT_FIELDS = _APPEND_SIG_FIELDS + ("raw", "latitude", "longitude", "owner_name",
                                      "market_value", "tax_value", "living_sqft",
                                      "year_built", "acreage", "assessed_value",
                                      "land_use")
_TOP_FIELDS = ("assessed_value", "market_value", "tax_value", "living_sqft",
               "year_built", "acreage", "land_use", "owner_name", "street_address",
               # see backfill_lexington_gis_attrs.py's own comment on this pair: without
               # them, real bedroom/bathroom fills computed in memory are silently
               # dropped from the patch sent to patch_existing_rows.
               "bedrooms", "bathrooms")
_RAW_WATCH_KEYS = ("gis", "gis_attrs", "gis_attrs_full", "owner_name_as_of")
_NEEDED_RAW_KEYS = ("gis", "gis_attrs", "gis_attrs_full", "owner_name_as_of",
                    "geo_imprecise", "geocoded_by_name", "parcel_id_nulled",
                    "parcel_id_alias")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--allow-large", action="store_true")
    ap.add_argument("--max-rows", type=int, default=0,
                     help="process at most this many never-queried Greenville SC rows "
                          "this run (0 = all ~224k candidates in one pass)")
    args = ap.parse_args()

    docs_dir = REPO / "docs"
    if not args.dry_run:
        size_state = board_patch_size_state(docs_dir)
        if not size_state["ok"] and not args.allow_large:
            print(f"REFUSING: {size_state['reason']}. Re-run with --allow-large.")
            return 1
        if args.allow_large:
            os.environ["BOARD_PATCH_ALLOW_LARGE"] = "1"

    print("pass 1: finding globally-shared fallback points (lat,lng only, board-wide, "
          "cheap) -- kept board-wide on purpose, see module docstring...")
    point_counts: Counter = Counter()
    for rec in iter_board_rows(docs_dir / "listings.json.gz"):
        lat, lng = rec.get("latitude"), rec.get("longitude")
        try:
            point_counts[(round(float(lat), 5), round(float(lng), 5))] += 1
        except (TypeError, ValueError):
            continue
    shared_points = {p for p, c in point_counts.items() if c >= FALLBACK_POINT_MIN_ROWS}
    print(f"  {len(shared_points):,} points shared by >={FALLBACK_POINT_MIN_ROWS} rows board-wide")

    print(f"pass 2: streaming board, filtered to {STATE}/{COUNTY} only...")
    keyed: dict[str, Listing] = {}
    before: dict[str, dict] = {}
    never_queried_count = 0
    already_queried_skipped = 0
    structurally_unresolvable = 0
    not_target = 0
    for rec in iter_board_rows(docs_dir / "listings.json.gz"):
        if (rec.get("state") or "") != STATE or (rec.get("county") or "") != COUNTY:
            not_target += 1
            continue
        full_raw = rec.get("raw") if isinstance(rec.get("raw"), dict) else {}
        never_queried = not (full_raw.get("gis") or {}).get("queried")
        if not never_queried:
            continue
        if not (rec.get("parcel_id") or (rec.get("latitude") and rec.get("longitude"))):
            structurally_unresolvable += 1
            continue
        if not rec.get("parcel_id"):
            try:
                pt = (round(float(rec.get("latitude")), 5), round(float(rec.get("longitude")), 5))
            except (TypeError, ValueError):
                pt = None
            if pt in shared_points:
                structurally_unresolvable += 1
                continue
        if args.max_rows and never_queried_count >= args.max_rows:
            already_queried_skipped += 1
            continue
        never_queried_count += 1
        li = Listing.model_construct(**{k: rec.get(k) for k in _LIGHT_FIELDS})
        li.raw = {k: full_raw[k] for k in _NEEDED_RAW_KEYS if k in full_raw}
        try:
            key = li.dedupe_key()
        except Exception:  # noqa: BLE001
            continue
        keyed[key] = li
        before[key] = {**{f: getattr(li, f, None) for f in _TOP_FIELDS},
                       **{k: copy.deepcopy(li.raw.get(k)) for k in _RAW_WATCH_KEYS}}

    print(f"{COUNTY} {STATE} rows seen: {never_queried_count + already_queried_skipped:,} "
          f"never-queried-and-resolvable "
          f"({already_queried_skipped:,} left for a future batch if --max-rows capped it, "
          f"{structurally_unresolvable:,} structurally unresolvable -- no parcel_id and no "
          f"usable lat/lng, this function can never act on them)")
    print(f"rows loaded this run: {len(keyed):,} (scanned past {not_target:,} non-{COUNTY} rows)")

    if not keyed:
        print("nothing to do.")
        return 0

    async def run():
        return await enrich_gis_attrs(list(keyed.values()))

    stats = asyncio.run(run())
    print(f"enrich stats: {stats}")

    patches: dict[str, dict] = {}
    for key, li in keyed.items():
        after = {**{f: getattr(li, f, None) for f in _TOP_FIELDS},
                 **{k: li.raw.get(k) if isinstance(li.raw, dict) else None
                    for k in _RAW_WATCH_KEYS}}
        if after == before[key]:
            continue
        patch: dict = {}
        for f in _TOP_FIELDS:
            if after[f] != before[key][f]:
                patch[f] = after[f]
        raw_patch = {k: after[k] for k in _RAW_WATCH_KEYS if after[k] != before[key][k]}
        if raw_patch:
            patch["raw"] = raw_patch
        if patch:
            patches[key] = patch

    print(f"rows changed: {len(patches):,}")
    beds_gained = sum(1 for p in patches.values()
                      if isinstance(p.get("raw", {}).get("gis_attrs_full"), dict)
                      and any(str(k).lower() in ("bedrooms",)
                              for k in p["raw"]["gis_attrs_full"]))
    print(f"  of those, raw.gis_attrs_full carries a bedroom-shaped key: {beds_gained:,}")
    if args.dry_run:
        print("DRY RUN -- nothing written.")
        for key, p in list(patches.items())[:5]:
            print("  ", key, {k: v for k, v in p.items() if k != "raw"},
                  "raw_keys_changed=", list(p.get("raw", {}).keys()))
        return 0
    if not patches:
        print("nothing to patch.")
        return 0

    try:
        with board_lock(REPO, owner="backfill_greenville_gis_attrs", wait=3600, poll=10):
            pstats = patch_existing_rows(
                patches, {"backfill_greenville_gis_attrs": len(patches)}, docs_dir=docs_dir)
    except BoardLockBusy as exc:
        print(f"{exc} -- refusing to write ({len(patches):,} patches from this "
              f"invocation's enrichment pass are lost; re-run to redo them and retry).")
        return 1
    print(f"patch_existing_rows: {pstats}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
