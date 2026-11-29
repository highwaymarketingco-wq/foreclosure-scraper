#!/usr/bin/env python3
"""Resolve `county` for NC/SC board rows that currently have none, using the existing
`_bankruptcy_city_to_county.py` gazetteer (full 146-county NC+SC coverage, built 2026-09-23,
careful about cross-state/cross-county town-name collisions -- see that module's own
docstring) against each row's own `city` field.

WHY THIS MATTERS. gap_matrix.py tracks rows with no resolved county separately (the
`UNKNOWN` bucket) and explicitly skips every per-county signal/screen check for them
(`co != UNKNOWN and SL.screened(...)`, scripts/gap_matrix.py). Confirmed live 2026-11-29:
5,297 NC+SC board rows (4,508 NC + 789 SC) have no county, matching gap_matrix's own count
exactly. 3,710 of the NC ones are `counties_generic.liensnc` rows that carry a `city` but
never had it resolved to a county. Resolving county on these rows doesn't just fix a label --
it lets every per-county check that currently can't run on them start running for the first
time, for however many of them turn out to carry a real distress signal.

MEASURED HIT RATE (2026-11-29, live board): of the 5,297 unknown-county rows, 1,203 (22.7%)
resolve immediately via the EXISTING, unmodified `bankruptcy_county_for(city, state)` lookup
-- no new mapping entries added, no risk of introducing a wrong one. The remaining ~4,094
either have no city at all (851), a clearly bad city value (a street address, a builder name,
a subdivision name -- data-quality noise upstream, not a mapping gap), or a real NC town not
yet in that gazetteer (a separate, smaller follow-up, not attempted here to keep this pass's
risk to zero: it means touching a module shared with the bankruptcy-docket attribution code).

Uses patch_existing_rows() (not load_board()) per feedback_one_board_process_8gb.md's
kernel-panic precedent on this 8GB Mac -- same streaming/chunking/race-retry pattern as
scripts/backfill_liensnc_agent_phone_role.py (2026-11-29, same day).

Usage:
    python scripts/backfill_unknown_county_from_city.py --dry-run
    python scripts/backfill_unknown_county_from_city.py --apply
    python scripts/backfill_unknown_county_from_city.py --apply --batch-size 500
"""
from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path

os.environ.setdefault("BOARD_PATCH_ALLOW_LARGE", "1")

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))

from foreclosure_scraper._bankruptcy_city_to_county import bankruptcy_county_for  # noqa: E402
from foreclosure_scraper.board_stream import iter_board_rows  # noqa: E402
from foreclosure_scraper.county_name import canonical_county  # noqa: E402
from foreclosure_scraper.web_artifact import (  # noqa: E402
    BoardChangedSinceLoad, BoardLockBusy, board_lock, patch_existing_rows,
)
from foreclosure_scraper.models import Listing  # noqa: E402
from foreclosure_scraper.web_artifact import _APPEND_SIG_FIELDS  # noqa: E402

# Same two race shapes documented live 2026-11-29 under sustained concurrent Mac cron
# activity -- both pure contention from other legitimate writers, both safe to retry
# unchanged. See backfill_liensnc_agent_phone_role.py's own comment for the fuller story.
_RACE_RETRY_LIMIT = 10
_LOCK_WAIT_SECONDS = 120


def _light(rec: dict) -> Listing:
    return Listing.model_construct(**{k: rec.get(k) for k in _APPEND_SIG_FIELDS})


def _collect(docs: Path) -> dict[str, dict]:
    """key -> patch for every NC/SC row with no county but a city that resolves via the
    existing bankruptcy_county_for() gazetteer. Idempotent: re-running after a partial apply
    only finds rows still missing county."""
    patches: dict[str, dict] = {}
    for rec in iter_board_rows(docs / "listings.json.gz"):
        state = (rec.get("state") or "").upper()
        if state not in ("NC", "SC"):
            continue
        if canonical_county(rec.get("county")):
            continue
        city = rec.get("city")
        if not city:
            continue
        resolved = bankruptcy_county_for(city, state)
        if not resolved:
            continue
        resolved = canonical_county(resolved)
        if not resolved:
            continue
        li = _light(rec)
        try:
            key = li.dedupe_key()
        except Exception:  # noqa: BLE001
            continue
        patches[key] = {"county": resolved}
    return patches


def _verify_sample(docs: Path, keys: set[str], n: int = 20) -> tuple[int, int]:
    checked = ok = 0
    want = set(list(keys)[:n]) if len(keys) > n else set(keys)
    if not want:
        return 0, 0
    for rec in iter_board_rows(docs / "listings.json.gz"):
        li = _light(rec)
        try:
            key = li.dedupe_key()
        except Exception:  # noqa: BLE001
            continue
        if key not in want:
            continue
        checked += 1
        if rec.get("county"):
            ok += 1
        want.discard(key)
        if not want:
            break
    return checked, ok


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--batch-size", type=int, default=1000)
    args = ap.parse_args()

    docs = REPO / "docs"
    print("collecting candidates (streaming, read-only)...", flush=True)
    patches = _collect(docs)
    print(f"rows resolvable via bankruptcy_county_for(city, state): {len(patches):,}", flush=True)
    if not patches:
        print("nothing to do.")
        return 0
    if args.dry_run:
        print("DRY RUN -- nothing written.")
        return 0
    if not args.apply:
        print("pass --apply or --dry-run.")
        return 1

    items = list(patches.items())
    batch_size = args.batch_size
    total_applied = 0
    total_unsafe = 0
    for i in range(0, len(items), batch_size):
        batch = dict(items[i:i + batch_size])
        batch_keys = set(batch.keys())
        for attempt in range(1, _RACE_RETRY_LIMIT + 1):
            try:
                with board_lock(REPO, owner="backfill_unknown_county_from_city",
                                 wait=_LOCK_WAIT_SECONDS, poll=10):
                    result = patch_existing_rows(
                        batch, {"unknown_county_from_city": len(batch)}, docs_dir=docs)
                break
            except (BoardChangedSinceLoad, BoardLockBusy) as exc:
                if attempt == _RACE_RETRY_LIMIT:
                    print(f"batch {i // batch_size + 1}: {type(exc).__name__} "
                          f"{_RACE_RETRY_LIMIT}x in a row, giving up: {exc}", flush=True)
                    raise
                print(f"batch {i // batch_size + 1}: {type(exc).__name__} "
                      f"(attempt {attempt}/{_RACE_RETRY_LIMIT}), retrying...", flush=True)
                time.sleep(5)
        unsafe = len(result.get("unsafe_identity_skipped") or [])
        total_unsafe += unsafe
        print(f"batch {i // batch_size + 1}/{(len(items) - 1) // batch_size + 1}: "
              f"applied {result['applied']:,}/{len(batch):,} "
              f"(not_found {result['not_found']:,}, dup {result['duplicate_key_matches']:,}, "
              f"unsafe_skipped {unsafe})", flush=True)
        total_applied += result["applied"]
        checked, ok = _verify_sample(docs, batch_keys, n=10)
        print(f"  spot-verify: {ok}/{checked} sampled rows confirmed county set on disk", flush=True)
        if checked and ok != checked:
            print("  MISMATCH -- stopping for manual review, do not continue blindly.", flush=True)
            return 1

    print(f"\nDONE_OK total_applied={total_applied:,}/{len(items):,} total_unsafe_skipped={total_unsafe:,}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
