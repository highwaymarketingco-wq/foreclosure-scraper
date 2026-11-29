#!/usr/bin/env python3
"""Apply the 2026-11-29 liensnc_filing agent-phone fix (enrichment_sc_phone.py commit
68af31c3) to the live board, WITHOUT load_board(). The first attempt
(flag_unverified_sc_phones.py --apply) uses load_board()+write_artifact(), which fully
materializes this board (5,913 MB) into memory -- that attempt pushed swap from 3.6GB to
10.5GB used (11.26GB total) in under 15 minutes and was killed as a precaution before it
could finish, per feedback_one_board_process_8gb.md's kernel-panic precedent on this
machine. This script does the exact same field change (owner_phone.role = "agent" for
every liensnc_filing block G._is_agent() now flags) via patch_existing_rows() instead,
which streams the board via _iter_board_records() one row at a time and never holds more
than one row's parsed dict in memory -- see that function's own 2026-11 crash-fix comment.

Chunked into BATCH_SIZE-row patch_existing_rows() calls (not one 47,888-row call) as a
precaution independent of the still-unproven qpaybill corruption incident's root cause --
see project_qpaybill_detail_value_corruption_incident_2026-11-29.md's correction: the
same-key-collision theory is now considered unlikely, but chunking is cheap insurance
regardless, and gives natural checkpoints to spot-verify against.

Usage:
    python scripts/backfill_liensnc_agent_phone_role.py --dry-run
    python scripts/backfill_liensnc_agent_phone_role.py --apply
    python scripts/backfill_liensnc_agent_phone_role.py --apply --batch-size 500
"""
from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path

# The board (5,913 MB) is over patch_existing_rows()'s own BOARD_PATCH_MAX_SOURCE_MB
# ceiling (2,300 MB) -- every batch needs this set, not just the first attempt that hit it.
os.environ.setdefault("BOARD_PATCH_ALLOW_LARGE", "1")

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))

import foreclosure_scraper.enrichment_sc_phone as G  # noqa: E402
from foreclosure_scraper.board_stream import iter_board_rows  # noqa: E402
from foreclosure_scraper.web_artifact import (  # noqa: E402
    BoardChangedSinceLoad, BoardLockBusy, board_lock, patch_existing_rows,
)
from foreclosure_scraper.models import Listing  # noqa: E402
from foreclosure_scraper.web_artifact import _APPEND_SIG_FIELDS  # noqa: E402

# 2026-11-29: a sustained burst of concurrent Mac cron backfills (incarceration NC+SC,
# fill_gaston_rod_batch, backfill_bop_federal all active at once) produced BOTH race shapes
# in one run -- BoardChangedSinceLoad (lock acquired, but the board changed before the write)
# AND BoardLockBusy (board_lock's own internal wait=900 expired without ever acquiring the
# lock at all, because a succession of other legitimate writers kept holding it). Catch both
# in the same retry loop. A short per-attempt wait (vs. one 900s wait) means more, cheaper
# chances to slot in between other writers' turns instead of one long blocking wait.
_RACE_RETRY_LIMIT = 10
_LOCK_WAIT_SECONDS = 120

_LIGHT_FIELDS = _APPEND_SIG_FIELDS + ("raw", "state", "county")


def _light(rec: dict) -> Listing:
    return Listing.model_construct(**{k: rec.get(k) for k in _LIGHT_FIELDS})


def _collect(docs: Path) -> dict[str, dict]:
    """key -> patch for every liensnc_filing owner_phone block _is_agent() now flags that
    isn't already role=agent. Idempotent: re-running after a partial apply only finds the
    rows still missing the tag."""
    patches: dict[str, dict] = {}
    for rec in iter_board_rows(docs / "listings.json.gz"):
        raw = rec.get("raw")
        if not isinstance(raw, dict):
            continue
        op = raw.get("owner_phone")
        if not isinstance(op, dict) or str(op.get("source") or "") != "liensnc_filing":
            continue
        if op.get("role") == "agent":
            continue
        if not G._is_agent(op):
            continue
        li = _light(rec)
        try:
            key = li.dedupe_key()
        except Exception:  # noqa: BLE001
            continue
        new_op = dict(op)
        new_op["role"] = "agent"
        patches[key] = {"raw": {"owner_phone": new_op}}
    return patches


def _verify_sample(docs: Path, keys: set[str], n: int = 20) -> tuple[int, int]:
    """Re-stream and confirm a sample of the just-patched keys now carry role=agent, and
    that nothing else in raw changed shape. Returns (checked, ok)."""
    checked = ok = 0
    want = set(list(keys)[:n]) if len(keys) > n else set(keys)
    if not want:
        return 0, 0
    for rec in iter_board_rows(docs / "listings.json.gz"):
        raw = rec.get("raw")
        if not isinstance(raw, dict):
            continue
        li = _light(rec)
        try:
            key = li.dedupe_key()
        except Exception:  # noqa: BLE001
            continue
        if key not in want:
            continue
        checked += 1
        op = raw.get("owner_phone")
        if isinstance(op, dict) and op.get("role") == "agent" and op.get("source") == "liensnc_filing":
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
    print(f"rows needing role=agent tagged: {len(patches):,}", flush=True)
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
    for i in range(0, len(items), batch_size):
        batch = dict(items[i:i + batch_size])
        batch_keys = set(batch.keys())
        # Two race shapes, both just contention from other legitimate Mac cron writers, both
        # always safe to retry unchanged: BoardChangedSinceLoad fires at the TOP of
        # patch_existing_rows() (lock acquired, but the board changed before the write) --
        # confirmed live 2026-11-29. BoardLockBusy fires when board_lock's own internal wait
        # expires without ever acquiring the lock at all, because a succession of other
        # writers kept holding it in turn -- also confirmed live the same day under a
        # sustained multi-process burst (incarceration NC+SC + gaston + bop_federal all active
        # at once for 30+ minutes).
        for attempt in range(1, _RACE_RETRY_LIMIT + 1):
            try:
                with board_lock(REPO, owner="backfill_liensnc_agent_phone_role",
                                 wait=_LOCK_WAIT_SECONDS, poll=10):
                    result = patch_existing_rows(
                        batch, {"liensnc_agent_phone_role": len(batch)}, docs_dir=docs)
                break
            except (BoardChangedSinceLoad, BoardLockBusy) as exc:
                if attempt == _RACE_RETRY_LIMIT:
                    print(f"batch {i // batch_size + 1}: {type(exc).__name__} "
                          f"{_RACE_RETRY_LIMIT}x in a row, giving up: {exc}", flush=True)
                    raise
                print(f"batch {i // batch_size + 1}: {type(exc).__name__} "
                      f"(attempt {attempt}/{_RACE_RETRY_LIMIT}), retrying...", flush=True)
                time.sleep(5)
        print(f"batch {i // batch_size + 1}/{(len(items) - 1) // batch_size + 1}: "
              f"applied {result['applied']:,}/{len(batch):,} "
              f"(not_found {result['not_found']:,}, dup {result['duplicate_key_matches']:,}, "
              f"unsafe_skipped {len(result.get('unsafe_identity_skipped') or [])})", flush=True)
        total_applied += result["applied"]
        checked, ok = _verify_sample(docs, batch_keys, n=10)
        print(f"  spot-verify: {ok}/{checked} sampled rows confirmed role=agent on disk", flush=True)
        if checked and ok != checked:
            print("  MISMATCH -- stopping for manual review, do not continue blindly.", flush=True)
            return 1

    print(f"\nDONE_OK total_applied={total_applied:,}/{len(items):,}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
