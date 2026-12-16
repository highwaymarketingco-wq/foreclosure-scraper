#!/usr/bin/env python3
"""--county/--state-scoped variant of scripts/backfill_mecklenburg_deed_chain.py's
enrich_deed_chain() backfill, for the 2026-12-14/15 bulk-import-backlog follow-up
(Spartanburg/York/Greenville/Lexington SC -- the same bulk-imported, never-enriched
cohorts the gis_attrs backfill round just finished atty_legal_description's and
atty_deed_ref's adjacent signal, deed_chain itself, still needed).

WHY A NEW FILE INSTEAD OF JUST PASSING --county/--state TO THE EXISTING SCRIPT
    backfill_mecklenburg_deed_chain.py is already a fully generic --county/--state tool
    (its own code takes both as CLI args; only its filename and argparse defaults are
    Mecklenburg-specific) -- its logic did not need touching. The one real blocker: it
    hardcodes docs_dir / "listings.json.gz" (matching gap_matrix.py's own default board
    path), which does not exist on this Mac -- only the uncompressed docs/listings.json
    does (confirmed: `ls docs/listings.json.gz` -> No such file or directory,
    docs/listings.json present at 6.9GB). Editing that file in place would change its
    behavior on the VM/other machines where the .gz DOES exist and other sessions may
    rely on the default as-is, so this is a copy with ONLY that path fixed, not a
    refactor -- every other line of logic (two-pass shared-points, batch flush, patch
    construction, board_lock, size-ceiling gate) is copied verbatim.

enrich_deed_chain() ITSELF (verified by reading it, not assumed from this docstring):
    100% OFFLINE, no network calls -- it only reorganizes raw['assessor_card'].sales,
    raw['county_sales'].sales, raw['gis'].last_sale (written by enrichment_gis_attrs.py --
    the exact function this session's prior round ran extensively on these same 4
    counties), raw['rod_docs'] and raw['relationship_signal'] (all written by OTHER,
    already-run enrichers) into a per-row chronological chain + summary at
    raw['deed_chain'] = {transfers, summary}. atty_deed_ref needs a transfer with both
    book and page (deed_ref_present() in gap_matrix.py) -- NOTE gis.last_sale only ever
    carries amount/date, never book/page (confirmed by reading enrichment_gis_attrs.py
    itself), so the gis_attrs round's sale-date fills feed this enricher's chronology but
    do NOT by themselves satisfy atty_deed_ref; the actual book/page has to come from one
    of the other four sources. This is a pure function over one Listing, with exactly ONE
    genuinely whole-board dependency: shared_pts (block_binding.shared_points()), used to
    detect a shared/fallback geocode point so a row sitting on one does not inherit a
    DIFFERENT parcel's sale history. That dependency is NOT county-scoped -- so PASS 1
    below still scans the WHOLE board for (lat,lng) clustering, exactly as the Mecklenburg
    script and v2 do. Only pass 2's eligibility/patch set is scoped to --county/--state.

BOARD I/O: identical to backfill_mecklenburg_deed_chain.py -- board_stream.iter_board_rows()
(never load_board()), bounded --batch-size-row batches (default 20,000), light
Listing.model_construct() carrying only raw/latitude/longitude plus the identity fields
dedupe_key() needs, patches keyed by dedupe_key() via patch_existing_rows(),
BOARD_PATCH_ALLOW_LARGE=1 / --allow-large gate (board_patch_size_state()).

    python scripts/backfill_sc_bulk_deed_chain.py --dry-run --county Spartanburg --state SC
    python scripts/backfill_sc_bulk_deed_chain.py --allow-large --county Spartanburg --state SC
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))

# AUTO-RESUME (2026-12-15), same pattern as scripts/backfill_deed_chain_v2.py's own
# _RESUME_FILE: found live this round on Greenville -- a long multi-batch run can lose a race
# with another writer (board_lock's own BoardChangedSinceLoad refusal, a correct safety check,
# not a bug) and a from-scratch re-run then redoes every already-written batch before reaching
# new rows. One file per --county/--state pair (never git-tracked -- logs/ is gitignored) so
# concurrent counties don't collide; a full clean finish resets it to 0 so the next natural pass
# re-scans everything (to pick up newly added/changed rows), rather than resuming into "0 rows
# left" forever.
def _resume_file(state: str | None, county: str | None) -> Path:
    tag = re.sub(r"[^A-Za-z0-9]+", "_", f"{state or 'any'}_{county or 'any'}").strip("_").lower()
    return REPO / "logs" / f"sc_bulk_deed_chain_resume_{tag}.json"


def _load_resume_skip(path: Path) -> int:
    try:
        return max(0, int(json.loads(path.read_text())["skip_rows"]))
    except (OSError, ValueError, KeyError, TypeError):
        return 0


def _save_resume_skip(path: Path, n: int) -> None:
    from datetime import datetime, timezone
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(
            {"skip_rows": n, "updated_at": datetime.now(timezone.utc).isoformat()}))
    except OSError:
        pass  # resume is a throughput optimization, never worth failing the run over

from foreclosure_scraper.board_stream import iter_board_rows  # noqa: E402
from foreclosure_scraper.block_binding import FALLBACK_POINT_MIN_ROWS  # noqa: E402
from foreclosure_scraper.enrichment_deed_chain import enrich_deed_chain  # noqa: E402
from foreclosure_scraper.models import Listing  # noqa: E402
from foreclosure_scraper.web_artifact import (  # noqa: E402
    _APPEND_SIG_FIELDS, board_lock, board_patch_size_state, patch_existing_rows,
)

_LIGHT_FIELDS = _APPEND_SIG_FIELDS + ("raw", "latitude", "longitude")
_BOARD_FILE = "listings.json"  # this Mac has no listings.json.gz; the only real fix vs the
                                # Mecklenburg template this was copied from


def _point(rec: dict):
    lat, lng = rec.get("latitude"), rec.get("longitude")
    try:
        return (round(float(lat), 5), round(float(lng), 5))
    except (TypeError, ValueError):
        return None


def _compute_shared_points(docs_dir: Path) -> set:
    """Pass 1: (lat,lng) clustering over the WHOLE board -- see module docstring for why this
    cannot be scoped to --county without risking a wrong fallback-point verdict on a row whose
    cluster-mate sits in a different county."""
    from collections import Counter
    n: Counter = Counter()
    total = 0
    for rec in iter_board_rows(docs_dir / _BOARD_FILE):
        p = _point(rec)
        if p is not None:
            n[p] += 1
        total += 1
    print(f"pass 1: {total:,} board rows scanned for (lat,lng) clustering (whole board, "
          f"not scoped -- see module docstring)")
    return {p for p, c in n.items() if c >= FALLBACK_POINT_MIN_ROWS}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--allow-large", action="store_true")
    ap.add_argument("--batch-size", type=int, default=20000)
    ap.add_argument("--state", default="SC", help="Restrict pass 2 to one state (default SC)")
    ap.add_argument("--county", default="",
                    help="Restrict pass 2 to one county. Pass '' for board-wide (then just "
                         "use backfill_deed_chain_v2.py instead).")
    ap.add_argument("--skip-rows", type=int, default=None,
                    help="Skip this many board rows (pass 2, whole-board count) before "
                         "resuming batching. Default: read from this county's resume file.")
    args = ap.parse_args()

    docs_dir = REPO / "docs"
    want_state = (args.state or "").strip().upper() or None
    want_county = (args.county or "").strip() or None
    resume_path = _resume_file(want_state, want_county)
    skip_rows = args.skip_rows if args.skip_rows is not None else _load_resume_skip(resume_path)
    if skip_rows:
        print(f"resuming: skipping {skip_rows:,} board rows already flushed by a prior run "
              f"({resume_path.name})")

    if not args.dry_run:
        size_state = board_patch_size_state(docs_dir)
        print(f"board_patch_size_state: {size_state}")
        if not size_state["ok"] and not args.allow_large:
            print(f"REFUSING: {size_state['reason']}. Re-run with --allow-large.")
            return 1
        if args.allow_large:
            os.environ["BOARD_PATCH_ALLOW_LARGE"] = "1"
    else:
        print(f"board_patch_size_state (informational, dry-run never calls patch_existing_rows): "
              f"{board_patch_size_state(docs_dir)}")

    shared_pts = _compute_shared_points(docs_dir)
    print(f"shared fallback points (whole board): {len(shared_pts):,}")

    total_rows = 0
    in_scope_rows = 0
    before_count = 0
    after_count = 0
    cleared_count = 0
    new_count = 0
    refreshed_count = 0
    total_patched = 0
    collisions = 0
    batch: list[tuple[str | None, Listing, bool]] = []

    def flush(batch: list[tuple[str | None, Listing, bool]]) -> None:
        nonlocal after_count, total_patched, cleared_count, new_count, refreshed_count, collisions
        if not batch:
            return
        listings = [li for _, li, _ in batch]
        enrich_deed_chain(listings, shared_pts=shared_pts)
        patches: dict[str, dict] = {}
        for key, li, had_before in batch:
            if key is None:
                collisions += 1  # no usable identity at all -- counted, never guessed at
                continue
            has_now = isinstance(li.raw, dict) and isinstance(li.raw.get("deed_chain"), dict)
            if has_now:
                after_count += 1
            if has_now and not had_before:
                new_count += 1
                patches[key] = {"raw": {"deed_chain": li.raw["deed_chain"]}}
            elif had_before and not has_now:
                cleared_count += 1
                patches[key] = {"raw": {"deed_chain": None}}
            elif has_now and had_before:
                refreshed_count += 1
                patches[key] = {"raw": {"deed_chain": li.raw["deed_chain"]}}
        if not patches or args.dry_run:
            return
        with board_lock(REPO, owner="sc_bulk_deed_chain_backfill", wait=3600, poll=10):
            pstats = patch_existing_rows(
                patches, {"backfill_sc_bulk_deed_chain_batch": len(patches)}, docs_dir=docs_dir)
        print(f"  patch_existing_rows: {pstats}")
        total_patched += pstats.get("applied", 0)

    print(f"pass 2: streaming board, scoped to state={want_state or 'any'} "
          f"county={want_county or 'any'}...")
    for rec in iter_board_rows(docs_dir / _BOARD_FILE):
        total_rows += 1
        if total_rows <= skip_rows:
            continue
        st = (rec.get("state") or "").strip().upper()
        co = (rec.get("county") or "").strip()
        if want_state and st != want_state:
            continue
        if want_county and co != want_county:
            continue
        in_scope_rows += 1
        raw = rec.get("raw") if isinstance(rec.get("raw"), dict) else {}
        had_before = bool(raw.get("deed_chain"))
        if had_before:
            before_count += 1
        li = Listing.model_construct(**{k: rec.get(k) for k in _LIGHT_FIELDS})
        try:
            key = li.dedupe_key()
        except Exception:  # noqa: BLE001
            key = None
        batch.append((key, li, had_before))
        if len(batch) >= args.batch_size:
            print(f"  batch at in-scope row {in_scope_rows:,} (board row {total_rows:,})...")
            flush(batch)
            batch = []
            if not args.dry_run:
                _save_resume_skip(resume_path, total_rows)
    flush(batch)
    if not args.dry_run:
        _save_resume_skip(resume_path, 0)  # clean finish -- next pass re-scans everything

    print(f"\n=== RESULTS (state={want_state or 'any'} county={want_county or 'any'}) ===")
    print(f"board rows scanned (whole board, pass 2): {total_rows:,}")
    print(f"in-scope rows: {in_scope_rows:,}")
    print(f"  with deed_chain before: {before_count:,}")
    print(f"  with deed_chain after:  {after_count:,} (net {after_count - before_count:+,})")
    print(f"    newly stamped: {new_count:,}")
    print(f"    refreshed (already had one, re-patched with current data): {refreshed_count:,}")
    print(f"    cleared (stale/fallback-contaminated, no genuine records this pass): "
          f"{cleared_count:,}")
    print(f"  no usable dedupe_key (skipped, never guessed at): {collisions:,}")
    if args.dry_run:
        print("\nDRY RUN -- enrich_deed_chain() WAS called (pure/offline, no network; this is a "
              "real logic+yield measurement, not just an eligibility count) -- patch_existing_rows "
              "was NOT called. Nothing written.")
    else:
        print(f"\ntotal rows patched: {total_patched:,}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
