#!/usr/bin/env python3
"""Board-wide 'sos_dissolution'/'sos_screen' catch-up via FREE reuse only -- NO live
fetch, NO stealth browser, NO network call of any kind.

WHY: enrichment_sos_dissolution.py's enrich_with_sos_dissolution() has carried a free
reuse path since 2026-12-10 (_status_from_sos_agent): for any NC entity-owned row that
already has raw['sos_agent'] resolved for its CURRENT defendant name, it derives
sos_dissolution/sos_status (positive) or sos_screen (negative/checked) with zero new
network calls. That reuse path has only ever run inside a live enrich_with_sos_
dissolution() call (main.py's dormant full pipeline, or the Mecklenburg-only backfill
script, which also live-fetches for its uncovered rows) -- never board-wide, free-only.

Found 2026-12-22 (peer-session finding): board-wide, sos_dissolution=0, sos_screen=0,
despite 5,682+ rows already carrying raw['sos_agent'] (board_db direct count). This
script closes that specific gap with ZERO risk: it calls ONLY
enrichment_sos_dissolution._status_from_sos_agent() + _apply_status() directly on a
lightweight Listing built from already-stored raw['sos_agent'] data -- it never
constructs a target list for the live-fetch branch and never imports Scrapling.

Usage:
    python scripts/backfill_sos_dissolution_free_reuse.py --dry-run
    python scripts/backfill_sos_dissolution_free_reuse.py
"""
from __future__ import annotations

import argparse
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Optional

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))

from foreclosure_scraper.board_stream import iter_board_rows  # noqa: E402
from foreclosure_scraper.enrichment_sos_dissolution import (  # noqa: E402
    _apply_status,
    _status_from_sos_agent,
)
from foreclosure_scraper.models import Listing  # noqa: E402
from foreclosure_scraper.name_normalize import is_entity  # noqa: E402
from foreclosure_scraper.web_artifact import patch_existing_rows  # noqa: E402

_SIG_FIELDS = ("state", "county", "parcel_id", "street_address", "zip_code",
              "case_number", "source_url", "listing_type")
_ALREADY_CHECKED_KEYS = ("sos_dissolution", "sos_screen")


def _dedupe_key(rec: dict) -> Optional[str]:
    light = Listing.model_construct(**{k: rec.get(k) for k in _SIG_FIELDS})
    try:
        return light.dedupe_key()
    except Exception:  # noqa: BLE001
        return None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true",
                     help="Count only: no writes.")
    ap.add_argument("--limit", type=int, default=None)
    args = ap.parse_args()

    docs = REPO / "docs"

    print("pass 1/2: streaming the board for dedupe-collision tally + candidate "
          "selection (NC, entity defendant, raw['sos_agent'] present, not yet "
          "sos_dissolution/sos_screen)...", flush=True)
    key_counts: Counter = Counter()
    candidates: list[tuple[str, dict]] = []  # (dedupe_key, sos_agent profile dict)
    scanned = 0
    nc_entity_rows = 0
    already_checked = 0
    no_sos_agent = 0
    skipped_no_key = 0

    for rec in iter_board_rows(docs / "listings.json.gz"):
        scanned += 1
        key = _dedupe_key(rec)
        if key is None:
            skipped_no_key += 1
        else:
            key_counts[key] += 1

        st = (rec.get("state") or "").strip().upper()
        defendant = rec.get("defendant")
        if st == "NC" and defendant and is_entity(defendant):
            nc_entity_rows += 1
            raw = rec.get("raw") or {}
            if any(raw.get(k) for k in _ALREADY_CHECKED_KEYS):
                already_checked += 1
            elif not isinstance(raw.get("sos_agent"), dict):
                no_sos_agent += 1
            elif key is not None:
                candidates.append((key, defendant, raw.get("sos_agent")))
        if args.limit and scanned >= args.limit:
            break

    print(f"scanned {scanned:,} board rows")
    print(f"NC entity-defendant rows: {nc_entity_rows:,}")
    print(f"  already have sos_dissolution/sos_screen: {already_checked:,}")
    print(f"  no sos_agent profile at all (nothing free to reuse): {no_sos_agent:,}")
    print(f"  candidates (have sos_agent, not yet screened): {len(candidates):,}")
    print(f"  (no dedupe key at all, board-wide: {skipped_no_key:,})")

    # Drop collision keys up front -- never patch a non-unique identity.
    safe_candidates = [(k, d, prof) for (k, d, prof) in candidates if key_counts[k] <= 1]
    dropped_collisions = len(candidates) - len(safe_candidates)
    if dropped_collisions:
        print(f"  dropped for non-unique dedupe_key (collision): {dropped_collisions:,}")

    patches: dict[str, dict] = {}
    reuse_failed = 0
    dissolved = 0
    screened_negative = 0

    for key, defendant, prof in safe_candidates:
        li = Listing.model_construct(defendant=defendant, raw={"sos_agent": prof})
        info = _status_from_sos_agent(li)
        if info is None:
            reuse_failed += 1  # resolved_for_entity missing/mismatched -- correctly skipped
            continue
        _apply_status(li, info)  # writes sos_dissolution/sos_status OR sos_screen into li.raw
        update = {k2: v for k2, v in li.raw.items() if k2 in ("sos_dissolution", "sos_status", "sos_screen")}
        if "sos_dissolution" in update:
            dissolved += 1
        else:
            screened_negative += 1
        patches[key] = {"raw": update}

    print(f"\nfree-reuse resolved: {len(patches):,} (resolved_for_entity mismatch/missing, "
          f"correctly skipped: {reuse_failed:,})")
    print(f"  dissolved/admin_dissolved/suspended (positive): {dissolved:,}")
    print(f"  active/unknown (negative, now screened): {screened_negative:,}")

    if args.dry_run:
        print("\nDRY RUN -- no writes made.")
        return 0
    if not patches:
        print("\nnothing to patch.")
        return 0

    stats = patch_existing_rows(
        patches, {"backfill_sos_dissolution_free_reuse": f"{len(patches)} free-reuse rows"},
        docs_dir=docs,
    )
    print(f"\n=== RESULTS ===")
    print(f"rows patched: {stats['applied']:,}/{len(patches):,} "
          f"(not_found: {stats['not_found']}, duplicate_key_matches: {stats['duplicate_key_matches']})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
