#!/usr/bin/env python3
"""Join the local parcel cache onto Aiken/Hampton SC's existing board rows -- owner mailing,
owner name, value, sqft, acreage, situs -- streamed, never load_board().

WHY THIS EXISTS. scripts/join_parcel_cache_to_board.py (the general, all-counties version of
this same join) calls load_board() unconditionally. Tried its --dry-run 2026-12-15 to size up
Aiken/Hampton's own gap and it refused immediately: "board source is 7169 MB, over the 1200 MB
ceiling" -- the board has grown past this script's own safety limit since it was last touched,
and it has no streaming path at all. The candidate population itself is tiny: live-checked via
board_stream.iter_board_rows() directly, Aiken SC carries 839 rows with a real parcel_id (of
1,927 total) and Hampton SC carries 322 (of 489) -- ALL of them (839/839, 322/322) missing an
owner mailing address, despite both counties already having a real, rich parcel_cache.py ArcGIS
registry entry (Aiken: City of Aiken PublicGIS, 103,207 parcels; Hampton: the county's own AGOL
layer, 14,871 parcels) that the general join would fill from if it could ever run. Same shape
every other fix this week found: the candidate set was never the memory problem, load_board()'s
full-board materialization purely to reach a small subset of it was.

BOARD I/O: streams via board_stream.iter_board_rows() (NEVER load_board()), the same cheap
dict-level pre-filter (_is_candidate) before Listing.model_validate() every other streaming
rewrite this week uses, so only the ~1,161 real candidates are ever materialized as Listing
objects -- not the other ~99.9% of the board. The join itself (parcel_cache_join.join_listings)
is a pure, local, synchronous cache lookup -- zero network, zero async -- so this script is
simpler than resolve_anderson_from_roll.py in that one respect, but shares its EXACT patch-
building shape: join_listings' own mutation surface spans owner_name, market_value, tax_value,
living_sqft, acreage, year_built, bedrooms, bathrooms, street_address (via the situs rule) and
several raw["gis"]/raw["owner_mailing"] sub-keys (see parcel_cache_join.apply_hit's own
docstring) -- too broad to safely hand-enumerate like a 1-3-key watch list, so this captures a
full before/after Listing.model_dump(mode="json") snapshot and diffs it field-agnostically
(_diff_dump, copied from resolve_anderson_from_roll.py verbatim) rather than naming fields.

Identity (dedupe_key()) is captured BEFORE the join runs, matching the "mutation can change
which key a row would compute" hazard every streaming rewrite this week guards against --
here the join can fill street_address (via the situs rule) from empty, which is one of
dedupe_key()'s own identity inputs.

No lock needed for the streaming collection or the join itself (read-only + zero-network);
the lock wraps only the final patch_existing_rows() call, same narrowing every other fix this
week made.

Usage:
    python scripts/backfill_aiken_hampton_parcel_cache_join.py            # dry run, counts only
    python scripts/backfill_aiken_hampton_parcel_cache_join.py --apply    # writes via a brief lock
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))
sys.path.insert(0, str(REPO / "scripts"))

from foreclosure_scraper.board_stream import iter_board_rows  # noqa: E402
from foreclosure_scraper.models import Listing  # noqa: E402
from foreclosure_scraper.parcel_cache_join import join_listings  # noqa: E402
from foreclosure_scraper.web_artifact import board_lock, patch_existing_rows  # noqa: E402
from fill_address_from_parcel import classify_situs  # noqa: E402

#: Lowercase, " County" already stripped by _is_candidate -- matches join_parcel_cache_to_board.py's
#: own county-name handling.
COUNTIES = {"aiken", "hampton"}


def _is_candidate(state, county, parcel_id) -> bool:
    return (
        (state or "").strip().upper() == "SC"
        and (county or "").replace(" County", "").strip().lower() in COUNTIES
        and bool((parcel_id or "").strip())
    )


def _fill_situs(li: Listing, hit: dict, c) -> None:
    """Identical rule to join_parcel_cache_to_board.py's own _fill_situs: write the cache situs
    only when it is a numbered street (the cache "address" column is often not one, e.g. "SPLIT
    FROM 116-00-01-048", "OFF SR 1151 EXT")."""
    if hit.get("address") and not (li.street_address or "").strip():
        sit = classify_situs(hit["address"])
        if sit["kind"] == "numbered":
            li.street_address = sit["address"]
            c["filled situs address"] += 1
        else:
            c[f"situs not written ({sit['kind']})"] += 1


def _dedupe_key(li: Listing) -> str | None:
    try:
        return li.dedupe_key()
    except Exception:  # noqa: BLE001 - a row too malformed to key is simply skipped
        return None


def _diff_dump(before: dict, after: dict) -> dict | None:
    """Every top-level field that changed since `before` (a pre-mutation
    Listing.model_dump(mode="json") snapshot), plus a one-level raw sub-diff matching
    patch_existing_rows' own merge depth. None when nothing changed. Field-agnostic on
    purpose -- join_listings' mutation surface is too broad to safely hand-enumerate; see the
    module docstring. Copied verbatim from resolve_anderson_from_roll.py."""
    patch: dict = {}
    for key, before_val in before.items():
        if key == "raw":
            continue
        after_val = after.get(key)
        if after_val != before_val:
            patch[key] = after_val
    raw_before = before.get("raw") if isinstance(before.get("raw"), dict) else {}
    raw_after = after.get("raw") if isinstance(after.get("raw"), dict) else {}
    raw_patch = {k: v for k, v in raw_after.items() if raw_before.get(k) != v}
    if raw_patch:
        patch["raw"] = raw_patch
    return patch or None


def _collect_candidates(docs_path) -> tuple[list[Listing], int]:
    """Every Aiken/Hampton SC row with a parcel_id, streamed via iter_board_rows() -- never
    load_board(). The cheap (state, county, parcel_id) check runs on the raw dict before
    Listing.model_validate() is ever called, so only real candidates are materialized."""
    targets: list[Listing] = []
    scanned = 0
    for rec in iter_board_rows(docs_path):
        scanned += 1
        if not _is_candidate(rec.get("state"), rec.get("county"), rec.get("parcel_id")):
            continue
        try:
            li = Listing.model_validate(rec)
        except Exception:  # noqa: BLE001 - a malformed row must not crash the whole run
            continue
        targets.append(li)
    return targets, scanned


def _dry_run(docs_path) -> int:
    targets, scanned = _collect_candidates(docs_path)
    print(f"board rows streamed: {scanned:,}")
    print(f"Aiken/Hampton SC candidates (parcel_id present): {len(targets):,}")
    stats = join_listings(targets, situs_fill=_fill_situs)
    print()
    for k, n in stats.most_common():
        print(f"  {n:>8,}  {k}")
    print("\nDRY RUN -- nothing written. Re-run with --apply.")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()

    docs = REPO / "docs"
    docs_path = docs / "listings.json.gz"

    if not args.apply:
        return _dry_run(docs_path)

    # No lock yet: a read-only stream + the zero-network, local-cache join, neither of which
    # touches the board file. patch_existing_rows() re-streams the board fresh at write time
    # and matches by key, so a snapshot gone slightly stale by then still applies correctly --
    # same trade-off resolve_anderson_from_roll.py's own main() makes.
    targets, scanned = _collect_candidates(docs_path)
    print(f"board rows streamed: {scanned:,}")
    print(f"Aiken/Hampton SC candidates (parcel_id present): {len(targets):,}")

    # Identity + a full before-snapshot, captured BEFORE the join can change either (the situs
    # rule can fill street_address from empty, one of dedupe_key()'s own identity inputs).
    pre = [(_dedupe_key(li), li.model_dump(mode="json")) for li in targets]

    stats = join_listings(targets, situs_fill=_fill_situs)
    print("join:", {k: v for k, v in stats.items() if v})

    key_counts: dict = {}
    for key, _ in pre:
        if key is not None:
            key_counts[key] = key_counts.get(key, 0) + 1

    patches: dict = {}
    for li, (key, before) in zip(targets, pre):
        if key is None or key_counts.get(key, 0) > 1:
            continue
        patch = _diff_dump(before, li.model_dump(mode="json"))
        if patch is not None:
            patches[key] = patch

    if not patches:
        print(f"wrote board: {scanned:,} rows; nothing changed")
        return 0

    with board_lock(REPO, owner="aiken_hampton_parcel_cache_join"):
        result = patch_existing_rows(
            patches, {"aiken_hampton_parcel_cache_join": len(patches)}, docs_dir=docs)
    print(f"patched {len(patches)} rows (applied={result.get('applied', 0)}); "
          f"candidates={len(targets):,}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
