#!/usr/bin/env python3
"""One-time catch-up sweep: run enrichment_qpaybill_multiyear_tax.py's existing, pure,
no-network restatement across EVERY SC qpaybill county at once, not scoped to one.

WHY THIS EXISTS. This module (built 2026-10-18, wired into main.py) is already working well
-- live-checked 2026-11-29 across 18 of the 29 qpaybill counties cited as "sourced-not-built"
for multi_year_delinquent_tax/two_year_delinquent in gap_list_2026-11-28.csv (a STALE
snapshot relative to this module): 17/18 already show two_year_delinquent on 100%+ of their
qpaybill_roll-bearing rows (100%+ because other vendors also feed some of the same counties).
Only Orangeburg showed a real residual (2,408/3,470, ~69%). Rather than write an
Orangeburg-only script, this sweeps every qpaybill county in one streaming pass -- the
restatement function itself is already scoped by raw['qpaybill_roll'] presence, so no
per-county filtering is needed here at all.

Patches raw['multi_year_delinquent_tax'] + raw['two_year_delinquent'] only (never touches
raw['qpaybill_roll'] itself or any other producer's keys).

Usage:
    python scripts/backfill_qpaybill_multiyear_sweep.py --dry-run
    python scripts/backfill_qpaybill_multiyear_sweep.py --allow-large
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))

from foreclosure_scraper.board_stream import iter_board_rows  # noqa: E402
from foreclosure_scraper.enrichment_qpaybill_multiyear_tax import (  # noqa: E402
    enrich_qpaybill_multiyear_tax, MYDT_KEY, TYD_KEY, SOURCE_KEY,
)
from foreclosure_scraper.models import Listing  # noqa: E402
from foreclosure_scraper.web_artifact import (  # noqa: E402
    _APPEND_SIG_FIELDS, _is_weak_identity_key, board_lock, board_patch_size_state,
    patch_existing_rows,
)

_LIGHT_FIELDS = _APPEND_SIG_FIELDS + ("raw", "state", "county")
_WATCH_KEYS = (MYDT_KEY, TYD_KEY)


def _light(rec: dict) -> Listing:
    return Listing.model_construct(**{k: rec.get(k) for k in _LIGHT_FIELDS})


#: Set by _collect_candidates(): candidate rows left out because they share a weak identity key
#: (url:, county-wide addr:, digits-only case:) with another candidate, by county.
SHARED_WEAK_KEY_SKIPPED: dict[str, int] = {}


def _collect_candidates(docs: Path) -> tuple[dict[str, Listing], dict[str, dict]]:
    """Rows to restate, keyed by dedupe_key().

    A row with no parcel, address or case number keys as url:<the county's roll page>, the
    same key for every such row of that county (1,062 in Orangeburg on 2026-12-21). Keying
    candidates by it kept ONE of them per county, and patch_existing_rows() then rightly
    refused the patch as an unsafe identity -- every pass staged the same 6 patches and wrote
    0. Such rows cannot be addressed by a patch at all, so they are left out and counted."""
    cands: dict[str, Listing] = {}
    before: dict[str, dict] = {}
    seen: dict[str, int] = {}
    SHARED_WEAK_KEY_SKIPPED.clear()
    for rec in iter_board_rows(docs / "listings.json.gz"):
        if (rec.get("state") or "").strip().upper() != "SC":
            continue
        raw_before = rec.get("raw")
        if not isinstance(raw_before, dict) or not isinstance(raw_before.get(SOURCE_KEY), dict):
            continue
        if isinstance(raw_before.get(MYDT_KEY), dict) and isinstance(raw_before.get(TYD_KEY), dict):
            continue  # already fully done
        li = _light(rec)
        try:
            key = li.dedupe_key()
        except Exception:  # noqa: BLE001
            continue
        seen[key] = seen.get(key, 0) + 1
        before[key] = dict(raw_before)
        cands[key] = li
    for key, n in seen.items():
        if n > 1 and _is_weak_identity_key(key):
            county = cands[key].county or "?"
            SHARED_WEAK_KEY_SKIPPED[county] = SHARED_WEAK_KEY_SKIPPED.get(county, 0) + n
            del cands[key], before[key]
    return cands, before


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--allow-large", action="store_true")
    ap.add_argument("--rest-hours", type=float, default=12.0,
                    help="after a pass that staged no patch, later runs exit at once for this "
                         "many hours (0 = never rest)")
    args = ap.parse_args()

    from foreclosure_scraper.patch_identity import mark_idle, resting
    idle_marker = REPO / "logs" / "backfill_qpaybill_multiyear_sweep.idle"
    if not args.dry_run and args.rest_hours > 0 and resting(idle_marker, args.rest_hours):
        print(f"resting: the last pass staged no patch ({idle_marker.name})")
        return 0

    docs = REPO / "docs"
    candidates, before = _collect_candidates(docs)
    print(f"SC qpaybill-roll candidates not fully restated: {len(candidates):,}")
    if SHARED_WEAK_KEY_SKIPPED:
        print(f"left out, no parcel/address/case to address the row by "
              f"({sum(SHARED_WEAK_KEY_SKIPPED.values()):,} rows): "
              f"{dict(sorted(SHARED_WEAK_KEY_SKIPPED.items()))}")
    if not candidates:
        print("\nnothing to do.")
        if not args.dry_run:
            mark_idle(idle_marker, idle=True)
        return 0

    listings = list(candidates.values())
    stats = enrich_qpaybill_multiyear_tax(listings)
    print(f"\nstats: {stats}")

    patches: dict[str, dict] = {}
    by_county: dict[str, int] = {}
    for key, li in candidates.items():
        b = before[key]
        raw_patch = {k: li.raw.get(k) for k in _WATCH_KEYS
                    if isinstance(li.raw, dict) and li.raw.get(k) != b.get(k)}
        if raw_patch:
            patches[key] = {"raw": raw_patch}
            by_county[li.county or "?"] = by_county.get(li.county or "?", 0) + 1
    print(f"\npatches staged: {len(patches):,}")
    print("by county:", dict(sorted(by_county.items(), key=lambda kv: -kv[1])[:20]))

    if args.dry_run:
        print("\nDRY RUN -- nothing written.")
        return 0
    if not patches:
        print("\nnothing to do.")
        mark_idle(idle_marker, idle=True)
        return 0
    mark_idle(idle_marker, idle=False)

    size_state = board_patch_size_state(docs)
    _allow_large = args.allow_large or os.environ.get(
        "BOARD_PATCH_ALLOW_LARGE", "").strip().lower() in ("1", "true", "yes")
    if not size_state["ok"] and not _allow_large:
        print(f"\nREFUSING: {size_state['reason']}. Re-run with --allow-large.")
        return 1
    if _allow_large:
        os.environ["BOARD_PATCH_ALLOW_LARGE"] = "1"

    with board_lock(REPO, owner="backfill_qpaybill_multiyear_sweep", wait=900, poll=10):
        result = patch_existing_rows(patches, {"counties": len(by_county)}, docs_dir=docs)
    existing = result.get("existing")
    not_found = result.get("not_found")
    print(f"\nwrote board: patched {result['applied']:,}/{len(patches):,} rows "
          f"(existing: {existing if existing is None else f'{existing:,}'}, "
          f"not_found: {not_found if not_found is None else f'{not_found:,}'})")
    refused = result.get("unsafe_identity_skipped") or []
    if refused:
        print(f"refused, key matches more than one board row ({len(refused):,}): {refused[:10]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
