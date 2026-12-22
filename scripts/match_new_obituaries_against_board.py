#!/usr/bin/env python3
"""Matches NEW (never-yet-matched) ObituaryStore records against the board, writes real hits
only (attached or ambiguous), and marks every record it fully checked as matched_at=now in the
store -- so tomorrow's run only has to check tomorrow's new harvest, never rescanning a record
that has already been checked against the whole board once.

REPLACES backfill_obituary_match_boardwide.py (2026-12-22, owner caught this before it wrote
anything -- the first version was killed mid-plan, zero board rows ever stamped). That version
board-outer-loop'd the problem: for every row in a "covered" county, check the whole store, stamp
a 'screened, none found' negative on a miss. Two things were wrong with it:
  - "109 covered counties" meant only "the store has >=1 obituary from that county" -- a store
    of ~1,400 records does not meaningfully cover 915,916 board rows across 109 counties, and a
    negative stamp from a check that thin is not a real negative signal.
  - It would have written ~900,000 patches (one per covered-county row) for a source whose real
    yield is ~110-150 attached matches -- the same write-volume inflation
    backfill_lien_stack_boardwide.py's own 2026-12-21 eligibility-scoping fix was for.

THIS VERSION never writes a negative stamp at all. gap_matrix.py's obituary_matched() (taught
2026-12-22 to also credit raw['obituary_match']) only ever credits on status=="attached"; an
ambiguous hit is still recorded (so a human reviewing the lead sees "more than one obituary
fits, not credited") but never counted as a filled column; a no-fit row carries no trace it was
ever checked.

STILL ONE BOARD PASS PER RUN, BY NECESSITY: board_db's schema has no secondary index on owner
name or county (every row is an opaque JSON blob) -- there is no way to ask "which board rows
might match decedent X" without a linear scan. What THIS version makes cheap is the matching
work itself (the ObituaryIndex here holds only the handful of not-yet-matched records, typically
hundreds on an ordinary day, not the whole store) and the write volume (only real hits). The
board is read as raw dicts (match_rows() works on dicts via its own _get()/_raw() helpers, no
Listing validation needed) in bounded chunks, the same flat-memory shape
backfill_jail_rosters.py's 2026-12-22 streaming fix uses.

matched_at is only ever set after a COMPLETE, unbudgeted, unsampled pass over the whole board
(no --max-rows, not stopped early by --stop-file or --budget-s) -- marking a record "checked"
after only a partial scan would silently drop a real match sitting in the unscanned remainder.

SIDECAR WORKFLOW (owner directive, 2026-12-22, after the tightened matcher's first real run was
caught before it wrote anything): a fresh matcher, even a tightened one, does not get to write to
the board or touch matched_at on its first live run. --sidecar PATH runs the full match pass and
saves every patch plus the list of store records it checked to a JSON file -- no board write, no
matched_at update. Hand-check some of the sidecar's attached matches; only if most hold up, run
--apply-sidecar PATH to write those patches for real and mark the checked records matched_at.
Nothing is credited until that explicit apply step runs.

    python scripts/match_new_obituaries_against_board.py --sidecar /tmp/obit_run.json
    # hand-check attached matches in /tmp/obit_run.json, then:
    python scripts/match_new_obituaries_against_board.py --apply-sidecar /tmp/obit_run.json --allow-large
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))
sys.path.insert(0, str(REPO / "scripts"))

from foreclosure_scraper.board_stream import iter_board_rows  # noqa: E402
from foreclosure_scraper.enrichment_obituary_match import match_rows  # noqa: E402
from foreclosure_scraper.heirs_store import ObituaryStore  # noqa: E402
from foreclosure_scraper.web_artifact import (  # noqa: E402
    BoardChangedSinceLoad, BoardLockBusy, board_lock, board_patch_size_state, patch_existing_rows,
)
from enrich_board_chunked import _dedupe_key_of_rec  # noqa: E402

STOP_FILE_DEFAULT = REPO / "docs" / "handoff" / "obituary_match_new_records.stop"


def unmatched_records(store: ObituaryStore) -> list[dict]:
    return [r for r in store.values() if not r.get("matched_at")]


def _stamp_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def match_batch(batch: list[dict], new_records: list[dict]) -> dict[str, dict]:
    """Pure (no I/O). Returns a patch only for a row match_rows() actually set
    raw['obituary_match'] on (attached or ambiguous) -- never for a no-fit row."""
    if not new_records:
        return {}
    match_rows(batch, new_records)
    patches: dict[str, dict] = {}
    for rec in batch:
        om = (rec.get("raw") or {}).get("obituary_match")
        if not isinstance(om, dict):
            continue
        key = _dedupe_key_of_rec(rec)
        if key is None:
            continue
        patches[key] = {"raw": {"obituary_match": om}}
    return patches


def write_patches(docs: Path, patches: dict[str, dict]) -> int:
    if not patches:
        return 0
    _ATTEMPTS = 8
    result = None
    for attempt in range(_ATTEMPTS):
        try:
            with board_lock(owner="match_new_obituaries_against_board", wait=600, poll=10):
                result = patch_existing_rows(
                    patches, {"job": "obituary_new_records_match"}, docs_dir=docs)
            break
        except (BoardLockBusy, BoardChangedSinceLoad) as exc:
            if attempt == _ATTEMPTS - 1:
                raise
            print(f"    board write contention (attempt {attempt + 1}/{_ATTEMPTS}), "
                  f"retrying: {type(exc).__name__}: {exc}", flush=True)
    return result.get("applied", len(patches))


def apply_sidecar(path: Path, docs: Path) -> int:
    data = json.loads(path.read_text())
    patches = data["patches"]
    checked_urls = set(data["store_records_checked"])
    print(f"[{time.strftime('%H:%M:%S')}] applying {len(patches)} patches from {path} "
          f"({data.get('totals')})", flush=True)
    applied = write_patches(docs, patches) if patches else 0
    store = ObituaryStore().load()
    now = _stamp_now()
    marked = 0
    for rec in store.values():
        if rec.get("url") in checked_urls and not rec.get("matched_at"):
            rec["matched_at"] = now
            marked += 1
    store.dirty = True
    store.save()
    print(f"[{time.strftime('%H:%M:%S')}] applied {applied} patches, marked {marked} store "
          f"records matched_at={now}, store saved", flush=True)
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--allow-large", action="store_true")
    ap.add_argument("--chunk-size", type=int, default=50000)
    ap.add_argument("--max-rows", type=int, default=None,
                    help="cap rows scanned, for a bounded sample; disables matched_at marking")
    ap.add_argument("--budget-s", type=float, default=None)
    ap.add_argument("--stop-file", type=Path, default=STOP_FILE_DEFAULT)
    ap.add_argument("--sidecar", type=Path, default=None,
                    help="write patches + checked-record list here instead of the board; "
                         "no board write, no matched_at update")
    ap.add_argument("--apply-sidecar", type=Path, default=None,
                    help="apply a --sidecar file's patches to the board for real and mark its "
                         "checked records matched_at; ignores every other matching argument")
    args = ap.parse_args()

    docs = REPO / "docs"

    if args.apply_sidecar:
        if not args.allow_large:
            size_state = board_patch_size_state(docs)
            if not size_state["ok"]:
                print(f"REFUSING: {size_state['reason']}. Re-run with --allow-large.")
                return 1
        return apply_sidecar(args.apply_sidecar, docs)

    if not args.dry_run and not args.sidecar:
        size_state = board_patch_size_state(docs)
        if not size_state["ok"] and not args.allow_large:
            print(f"REFUSING: {size_state['reason']}. Re-run with --allow-large.")
            return 1

    store = ObituaryStore().load()
    new_records = unmatched_records(store)
    print(f"[{time.strftime('%H:%M:%S')}] store: {len(store)} records, "
          f"{len(new_records)} not yet matched", flush=True)
    if not new_records:
        print("nothing new to match", flush=True)
        return 0

    t0 = time.time()
    totals = {"scanned": 0, "attached": 0, "ambiguous": 0, "patched": 0}
    chunk: list[dict] = []
    stopped_early = False
    sidecar_patches: dict[str, dict] = {}

    def flush(chunk: list[dict]) -> None:
        patches = match_batch(chunk, new_records)
        attached = sum(1 for p in patches.values()
                        if p["raw"]["obituary_match"]["status"] == "attached")
        ambiguous = sum(1 for p in patches.values()
                         if p["raw"]["obituary_match"]["status"] == "ambiguous")
        if args.sidecar:
            sidecar_patches.update(patches)
            patched = 0
        else:
            patched = 0 if args.dry_run else write_patches(docs, patches)
        totals["scanned"] += len(chunk)
        totals["attached"] += attached
        totals["ambiguous"] += ambiguous
        totals["patched"] += patched
        print(f"[{time.strftime('%H:%M:%S')}] ...scanned={totals['scanned']:,} "
              f"totals={totals}", flush=True)

    for rec in iter_board_rows(docs / "listings.json.gz"):
        if args.max_rows is not None and totals["scanned"] + len(chunk) >= args.max_rows:
            stopped_early = True
            break
        if args.stop_file.exists():
            print(f"[{time.strftime('%H:%M:%S')}] stop file present, stopping", flush=True)
            stopped_early = True
            break
        chunk.append(rec)
        if len(chunk) >= args.chunk_size:
            flush(chunk)
            chunk = []
            if args.budget_s is not None and (time.time() - t0) >= args.budget_s:
                print(f"[{time.strftime('%H:%M:%S')}] budget exhausted", flush=True)
                stopped_early = True
                break
    if chunk and not stopped_early:
        flush(chunk)

    elapsed = time.time() - t0
    print(f"[{time.strftime('%H:%M:%S')}] done: scanned {totals['scanned']:,} board rows "
          f"in {elapsed:.1f}s -- {totals}", flush=True)

    full_pass = (not stopped_early and args.max_rows is None)
    if args.sidecar:
        args.sidecar.write_text(json.dumps({
            "generated_at": _stamp_now(),
            "full_pass": full_pass,
            "totals": totals,
            "store_records_checked": [r["url"] for r in new_records] if full_pass else [],
            "patches": sidecar_patches,
        }))
        print(f"[{time.strftime('%H:%M:%S')}] wrote {len(sidecar_patches)} patches to "
              f"{args.sidecar} -- no board write, no matched_at update. Hand-check, then "
              f"--apply-sidecar {args.sidecar}", flush=True)
        return 0

    if full_pass and not args.dry_run:
        now = _stamp_now()
        for rec in new_records:
            rec["matched_at"] = now
        store.dirty = True
        store.save()
        print(f"[{time.strftime('%H:%M:%S')}] marked {len(new_records)} records "
              f"matched_at={now}, store saved", flush=True)
    else:
        print(f"[{time.strftime('%H:%M:%S')}] partial/dry run: matched_at NOT updated -- "
              f"these {len(new_records)} records stay 'new' for the next run", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
