#!/usr/bin/env python3
"""CONFIRMED NON-FUNCTIONAL AS WRITTEN, 2026-11-29 -- kept as a scaffold, not working code.
Dry-run against the real cache found ZERO matches: this layer's own PID/ACCTNO ("01006001")
is a completely different identifier scheme from the board's dashed TMS parcel_id
("027-00-00-008 000"), not a formatting difference a normalizer can bridge (see
parcel_cache.py's own Union comment, "JOIN PROBLEM, CONFIRMED LIVE 2026-11-29"). The
living_sqft-based vacant LOGIC below is sound and already validated against the live cache
(27,696/118,059 parcels show living_sqft=0, correlating tightly with STRUCTTYPE blank) --
only the parcel_id join step needs replacing with an address-based match (PHYSSTRADD vs
the board's street_address, the enrichment_bt_parcel_info.py precedent) before this can
actually stamp anything. Do not run this as-is expecting real output; it will correctly
report zero patches every time until the join is rewritten.

UPDATE 2026-12-21: do not rewrite the join to use parcel_cache.py's old Union entry.
Live-verified it is actually Union County NORTH CAROLINA's ArcGIS layer, not SC's
(CURR_STATE="NC", real NC towns like Marshville/Wingate on every sampled row) -- removed
from SC_DUAL_LAYERS; `parcel_cache.lookup("Union", pid, "SC")` now correctly finds nothing
for every pid, same as this script's existing "zero matches" result but for the right
reason. This script's own living_sqft/vacant LOGIC is still sound; it just has no real SC
Union data source to run against. See docs/HANDOFF.md item 144 and
docs/reports/source_hunt_2026-12-21.md for the full finding, and parcel_cache.py's own
comment at the old "Union" spot for what was already tried and declined (unionsc.wthgis.com:
real SC data, but no owner/value fields on its detail page).

Stamp raw['vacant_lot'] for Union County SC board rows using the parcel_cache's living_sqft
field (0 or missing = no structure recorded = vacant), once parcel_cache.py's Union entry
(SC_DUAL_LAYERS, moved there 2026-12-14 -- see that dict's own comment) has a live cache
file (run scripts/refresh_parcel_cache.py Union:SC first).

WHY A DEDICATED SCRIPT, NOT enrichment_vacant_landuse.py's existing improvement_value
fallback: that fallback only reads a DOLLAR improvement value (county has none usable --
see parcel_cache.py's own Union comment for why FMV_IMPRV/FMV_LAND were ruled out).
Union's only usable signal is SQFT (building square footage), a county-specific shape
this shared module was never built to read. Mirrors enrich_vacant_landuse()'s exact
gating logic (has_other_signal required, idempotent, stamp shape) with living_sqft
substituted for improvement_value.

Pure read of the local parcel_cache (no network once the cache is built).

Usage:
    python scripts/backfill_union_vacant_lot.py --dry-run
    python scripts/backfill_union_vacant_lot.py --allow-large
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

from foreclosure_scraper import parcel_cache  # noqa: E402
from foreclosure_scraper.board_stream import iter_board_rows  # noqa: E402
from foreclosure_scraper.models import Listing  # noqa: E402
from foreclosure_scraper.web_artifact import (  # noqa: E402
    board_lock, board_patch_size_state, patch_existing_rows,
)

_SIG_FIELDS = ("state", "county", "parcel_id", "street_address", "zip_code",
              "case_number", "source_url", "listing_type")
COUNTY = "Union"
STATE = "SC"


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

    db_path = parcel_cache._db_path(COUNTY, STATE)  # noqa: SLF001
    if not db_path.exists():
        print(f"REFUSING: no parcel_cache file at {db_path} -- run "
              f"'python scripts/refresh_parcel_cache.py {COUNTY}:{STATE}' first.")
        return 1

    docs = REPO / "docs"
    lock = contextlib.nullcontext() if args.dry_run else board_lock(
        REPO, owner="backfill_union_vacant_lot", wait=600, poll=10)

    with lock:
        key_counts: Counter = Counter()
        patches: dict[str, dict] = {}
        scanned = in_scope = no_pid = no_cache_hit = already_stamped = no_signal = 0
        vacant = improved = 0

        for rec in iter_board_rows(docs / "listings.json.gz"):
            scanned += 1
            key = _dedupe_key(rec)
            if key is not None:
                key_counts[key] += 1

            if (rec.get("county") or "").replace(" County", "").strip().lower() != COUNTY.lower() \
                    or (rec.get("state") or "").upper() != STATE:
                continue
            in_scope += 1
            raw = rec.get("raw") or {}
            if isinstance(raw, dict) and raw.get("vacant_lot"):
                already_stamped += 1
                continue
            pid = (rec.get("parcel_id") or "").strip()
            if not pid:
                no_pid += 1
                continue
            cache_rec = parcel_cache.lookup(COUNTY, pid, STATE)
            if not cache_rec:
                no_cache_hit += 1
                continue
            sqft = cache_rec.get("living_sqft")
            has_other_signal = cache_rec.get("market_value") or cache_rec.get("acreage")
            if not has_other_signal:
                no_signal += 1
                continue
            if key is None or key_counts[key] > 1:
                continue
            if not sqft or float(sqft) == 0.0:
                patches[key] = {"raw": {"vacant_lot": {
                    "living_sqft": 0, "source": "parcel_cache_sqft",
                }}}
                vacant += 1
            else:
                improved += 1

        print(f"scanned {scanned:,} board rows | {COUNTY} {STATE} rows: {in_scope:,}")
        print(f"already_stamped={already_stamped:,} no_pid={no_pid:,} "
              f"no_cache_hit={no_cache_hit:,} no_other_signal={no_signal:,}")
        print(f"vacant (sqft=0, would stamp): {vacant:,} | improved (sqft>0, no stamp): {improved:,}")
        print(f"\npatches ready: {len(patches):,}")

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

        result = patch_existing_rows(patches, {"vacant": vacant}, docs_dir=docs)
        print(f"\nwrote board: patched {result['applied']}/{len(patches)} rows "
              f"(existing: {result['existing']:,}, not_found: {result['not_found']})")
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
