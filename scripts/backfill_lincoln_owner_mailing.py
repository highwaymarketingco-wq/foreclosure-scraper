#!/usr/bin/env python3
"""One-time catch-up for enrichment_owner_mailing.py against Lincoln NC.

2026-12-15 FOLLOW-UP to item 122's county-wide alt_parcel scan: that
investigation found no other county with a Spartanburg-style GISParcelNumber
gap, but surfaced a different, bigger problem for Lincoln NC -- its
COUNTY_GIS["NC:Lincoln"] url (arcgisserver.lincolncountync.gov/.../
Server_TaxParcelViewerSP/MapServer/0) was fully dead: every path 404s,
including the bare services root after its 301 redirect, so the whole
ArcGIS Server deployment was decommissioned, not one service renamed. NC
OneMap does not cover Lincoln as a fallback either (cntyname='LINCOLN'
returns 0 rows on the statewide layer, a real coverage gap, same class as
the documented Hoke gap) -- so this was Lincoln's ONLY live owner/mailing
path, meaning the county got zero owner_mailing coverage for an unknown
stretch of time.

Fixed (f18aa83b): found the replacement by crawling the county's own GIS
portal to its new tax parcel viewer's config.js --
gis.lincolncountync.gov/server/rest/services/Tax/Server_OperationalSP/
MapServer/6 ("Parcels"). Field names are UNCHANGED from the old dead config
(PIN/NAME1/NAME2/ADDRESS1/ADDRESS2/CITY/STATE/ZIP/PHYSICALADDR) -- a
straight host migration, same schema. Live-verified against 40 real stuck
board PINs: 37/40 found (92.5%), 33/37 with both owner and mailing state
populated (89.2%) -- roughly 82.5% of the 14,892-row unmailed residual.

This script is the Lincoln-scoped version, same shape as
backfill_spartanburg_owner_mailing.py, so the fix's real yield can be
measured and applied directly instead of waiting on patch_owner_mailing.py's
whole-board OM_MAX=6,000 cap to randomly sample into a single county's
14,892-row residual over many runs.

Reuses enrichment_owner_mailing.is_target() verbatim (its own docstring:
"so patch_owner_mailing.py's bounded streaming pass can reuse this EXACT
targeting predicate ... instead of re-deriving the same logic a second time")
-- this script is exactly that same kind of caller, just county-scoped.

Unlike cama_condition's backfill, owner_mailing can touch several top-level
Listing fields beyond raw (year_built/living_sqft/bedrooms/bathrooms/
tax_value/market_value/assessed_value, filled only when missing; parcel_id
only when the lead had none at all) plus two raw keys beyond owner_mailing
itself (cama, distressed) -- all watched below.

Staged like every other fix tonight: build+test, then THIS script's own
--dry-run at a moderate sample size to confirm the 82.5%-ish rate holds at
scale, before any live --allow-large run against the full 14,892-row
population.

    python scripts/backfill_lincoln_owner_mailing.py --dry-run --max-sample 2000
    python scripts/backfill_lincoln_owner_mailing.py --dry-run
    BOARD_PATCH_ALLOW_LARGE=1 python scripts/backfill_lincoln_owner_mailing.py --allow-large
"""
from __future__ import annotations

import argparse
import asyncio
import copy
import os
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))

from foreclosure_scraper.board_stream import iter_board_rows  # noqa: E402
from foreclosure_scraper.enrichment_owner_mailing import (  # noqa: E402
    enrich_owner_mailing, is_target,
)
from foreclosure_scraper.models import Listing  # noqa: E402
from foreclosure_scraper.web_artifact import (  # noqa: E402
    board_lock, board_patch_size_state, patch_existing_rows,
)

COUNTY = "Lincoln"
STATE = "NC"
_RAW_WATCH_KEYS = ("owner_mailing", "cama", "distressed")
_SCALAR_WATCH_KEYS = (
    "year_built", "living_sqft", "bedrooms", "bathrooms",
    "tax_value", "market_value", "assessed_value", "parcel_id",
)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--allow-large", action="store_true")
    ap.add_argument("--max-sample", type=int, default=0,
                     help="cap candidate rows (0 = no cap, the full county)")
    args = ap.parse_args()

    docs_dir = REPO / "docs"
    if not args.dry_run:
        size_state = board_patch_size_state(docs_dir)
        if not size_state["ok"] and not args.allow_large:
            print(f"REFUSING: {size_state['reason']}. Re-run with --allow-large.")
            return 1
        if args.allow_large:
            os.environ["BOARD_PATCH_ALLOW_LARGE"] = "1"

    print(f"streaming board for {COUNTY}, {STATE} rows -- is_target() "
          f"(reachable, has a parcel_id or street_address, not already mailed, "
          f"not a tax-sale-overage lead)...")
    keyed: dict[str, Listing] = {}
    before_raw: dict[str, dict] = {}
    before_scalar: dict[str, dict] = {}
    for rec in iter_board_rows(docs_dir / "listings.json.gz"):
        if (rec.get("county") or "").strip() != COUNTY or (rec.get("state") or "").strip() != STATE:
            continue
        li = Listing.model_validate(rec)
        if not is_target(li):
            continue
        try:
            key = li.dedupe_key()
        except Exception:  # noqa: BLE001
            continue
        keyed[key] = li
        before_raw[key] = {k: copy.deepcopy(li.raw.get(k)) if isinstance(li.raw, dict) else None
                            for k in _RAW_WATCH_KEYS}
        before_scalar[key] = {k: getattr(li, k) for k in _SCALAR_WATCH_KEYS}
        if args.max_sample and len(keyed) >= args.max_sample:
            break

    print(f"candidate rows this run: {len(keyed):,}")
    print("running enrich_owner_mailing() (per-listing cascading GIS resolve, "
          "concurrency=6)...")

    async def run():
        return await enrich_owner_mailing(list(keyed.values()), max_concurrency=6)

    stats = asyncio.run(run())
    print(f"enrich stats: {stats}")

    patches: dict[str, dict] = {}
    for key, li in keyed.items():
        after_raw = {k: li.raw.get(k) if isinstance(li.raw, dict) else None for k in _RAW_WATCH_KEYS}
        raw_patch = {k: after_raw[k] for k in _RAW_WATCH_KEYS if after_raw[k] != before_raw[key][k]}
        patch: dict = {}
        if raw_patch:
            patch["raw"] = raw_patch
        for k in _SCALAR_WATCH_KEYS:
            after_v = getattr(li, k)
            if after_v != before_scalar[key][k] and after_v is not None:
                patch[k] = after_v
        if patch:
            patches[key] = patch

    print(f"rows changed: {len(patches):,}")
    absentee_n = out_of_state_n = distressed_n = cama_n = 0
    for key, p in patches.items():
        om = (p.get("raw", {}) or {}).get("owner_mailing")
        if isinstance(om, dict):
            if om.get("absentee"):
                absentee_n += 1
            if om.get("out_of_state"):
                out_of_state_n += 1
        if (p.get("raw", {}) or {}).get("distressed") is True:
            distressed_n += 1
        if "cama" in (p.get("raw", {}) or {}):
            cama_n += 1
    print(f"  absentee: {absentee_n:,} | out_of_state: {out_of_state_n:,} | "
          f"cama distress stamped: {cama_n:,} | newly distressed: {distressed_n:,}")
    if args.dry_run:
        print("DRY RUN -- nothing written.")
        for key, p in list(patches.items())[:5]:
            print("  ", key, p)
        return 0
    if not patches:
        print("nothing to patch.")
        return 0

    # wait=21600 (6h), not Spartanburg's 3600: 2026-12-15 the main pipeline
    # (foreclosure-scraper) held the board's global write lock for its whole
    # multi-hour run while this script's own enrich phase was also running
    # long (NC OneMap always misses Lincoln, so every failed primary match
    # pays a wasted fallback round-trip) -- a 1h wait would have thrown away
    # hours of already-resolved owner_mailing data, which lives only in this
    # process's memory until the write actually lands. Matches board_lock's
    # own default max_runtime (BOARD_LOCK_DEFAULT_MAX_RUNTIME), so this never
    # out-waits a lock that would anyway be broken as stale by then.
    with board_lock(REPO, owner="backfill_lincoln_owner_mailing", wait=21600, poll=10):
        pstats = patch_existing_rows(
            patches, {"backfill_lincoln_owner_mailing": len(patches)}, docs_dir=docs_dir)
    print(f"patch_existing_rows: {pstats}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
