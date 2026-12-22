#!/usr/bin/env python3
"""Board-wide run of the REAL match_rows() (enrichment_obituary_match.py) against the merged
ObituaryStore (VM3-canonical, data/heirs/obituary_store.jsonl.gz), stamping every row in a
county the store covers that hasn't been checked against it yet.

WHY SCOPED TO COVERED COUNTIES. A county-scoped sample (2026-12-22) found the store's covered
(state, county) set is 109 of ~146 core counties -- 915,916 of 985,244 board rows, since NC+SC
together are nearly this fleet's whole scope. match_rows() itself does no county filtering (it
checks every row against the whole ObituaryIndex); stamping a row OUTSIDE the covered set as
"screened" would be honest (it genuinely found nothing) but pointless -- the store can never
grow an obituary for a county none of the 3 harvesters touch, so re-checking it on every future
run buys nothing. Same reasoning as backfill_lien_stack_boardwide.py's SC-only eligibility gate.

WHY COUNTY-GROUPED CHUNKS. Reuses enrich_board_chunked.py's own build_chunk_plan() (groups by
(state, county), splits an oversized county by parcel-subkey) purely for its proven, already-
audited memory bound -- at most one chunk's Listings (<= chunk-size rows) alive at a time. There
is no cross-chunk correctness hazard here the way lien_stack has one (that script's lien_index
is built FROM the same call's rows; the ObituaryStore here is loaded once, independently, before
any chunk runs, so matching one chunk can never affect another chunk's result). A plain,
unbatched "materialize every covered-county row + match_rows() once" was tried for the earlier
sample and killed at 32GB RSS climbing on VM3 -- the same whole-population-at-once anti-pattern
just fixed in jail_rosters. Chunking here is the same fix, applied from the start.

STAMP: raw['obituary_screened'] = {"checked_at": iso, "matched": bool, "version": 1}, mirroring
lien_stack_screened's naming and shape. "matched" means match_rows() attached a real obituary
(raw['obituary_match']['status'] == 'attached'); an ambiguous or no-fit row still gets the
screened stamp (checked, no credit) with matched=False. The obituary_match payload itself
(survivors, name_fit, etc.) is also written to raw so a credited row carries the real data, not
just a boolean.

BOARD I/O: board_stream.iter_board_rows() to plan and load each chunk, match_rows() once per
chunk (the loaded ObituaryStore never changes across chunks), then web_artifact.
patch_existing_rows() for the rows that changed -- never load_board()/write_artifact().

SELF-STOPPING: checks --stop-file before every chunk; --max-chunks / --budget-s bound a single
invocation for a sample run or a VM3 relaunch loop.

    python scripts/backfill_obituary_match_boardwide.py --dry-run --max-rows 5000
    python scripts/backfill_obituary_match_boardwide.py --allow-large
"""
from __future__ import annotations

import argparse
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
from foreclosure_scraper.models import Listing  # noqa: E402
from foreclosure_scraper.web_artifact import (  # noqa: E402
    BoardChangedSinceLoad, BoardLockBusy, board_lock, board_patch_size_state, patch_existing_rows,
)
from enrich_board_chunked import build_chunk_plan, _dedupe_key_of_rec  # noqa: E402

STOP_FILE_DEFAULT = REPO / "docs" / "handoff" / "obituary_match_boardwide.stop"


def _already_screened(raw: dict) -> bool:
    return bool(raw.get("obituary_screened"))


def _covered_counties(store: ObituaryStore) -> set[tuple[str, str]]:
    return {(r.get("state"), r.get("county")) for r in store.values()
            if r.get("state") and r.get("county")}


def _is_eligible(li: Listing, covered: set[tuple[str, str]]) -> bool:
    return (li.state, li.county) in covered


def _stamp_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def screen_listings(listings: list[Listing], keys: dict[int, str], store: ObituaryStore,
                     covered: set[tuple[str, str]]) -> tuple[dict, dict]:
    """Pure (no I/O). An ineligible row (not in a covered county) is left alone entirely: no
    patch, no stamp, not counted -- it stays unstamped on every future run too, which is the
    point (the store can never grow an obituary for a county none of the 3 harvesters touch).
    `keys` maps id(listing) -> its dedupe_key, computed by the caller BEFORE this call."""
    eligible = [li for li in listings if _is_eligible(li, covered)]
    needing = [li for li in eligible
               if not _already_screened(li.raw if isinstance(li.raw, dict) else {})]
    if not needing:
        return {}, {"loaded": len(listings), "eligible": len(eligible), "needing": 0,
                     "matched": 0, "stamped": 0}

    match_rows(needing, store.values())

    now = _stamp_now()
    patches: dict[str, dict] = {}
    matched = 0
    for li in needing:
        raw = li.raw if isinstance(li.raw, dict) else {}
        obit_match = raw.get("obituary_match")
        is_attached = isinstance(obit_match, dict) and obit_match.get("status") == "attached"
        if is_attached:
            matched += 1
        stamp = {"checked_at": now, "matched": is_attached, "version": 1}
        raw_patch: dict = {"obituary_screened": stamp}
        if obit_match is not None:
            raw_patch["obituary_match"] = obit_match
        patches[keys[id(li)]] = {"raw": raw_patch}
    return patches, {"loaded": len(listings), "eligible": len(eligible), "needing": len(needing),
                      "matched": matched, "stamped": len(patches)}


def process_chunk(docs: Path, chunk_keys: frozenset, dry_run: bool, store: ObituaryStore,
                   covered: set[tuple[str, str]]) -> dict:
    listings: list[Listing] = []
    keys: dict[int, str] = {}
    for rec in iter_board_rows(docs / "listings.json.gz"):
        key = _dedupe_key_of_rec(rec)
        if key is None or key not in chunk_keys:
            continue
        li = Listing.model_validate(rec)
        listings.append(li)
        keys[id(li)] = key

    patches, stats = screen_listings(listings, keys, store, covered)
    if dry_run or not patches:
        stats["patched"] = 0
        return stats

    _ATTEMPTS = 8
    result = None
    for attempt in range(_ATTEMPTS):
        try:
            with board_lock(owner="backfill_obituary_match_boardwide", wait=600, poll=10):
                result = patch_existing_rows(
                    patches, {"job": "obituary_match_boardwide"}, docs_dir=docs)
            break
        except (BoardLockBusy, BoardChangedSinceLoad) as exc:
            if attempt == _ATTEMPTS - 1:
                raise
            print(f"    board write contention (attempt {attempt + 1}/{_ATTEMPTS}), "
                  f"retrying: {type(exc).__name__}: {exc}", flush=True)
    stats["patched"] = result.get("applied", len(patches))
    return stats


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--allow-large", action="store_true")
    ap.add_argument("--max-rows", type=int, default=None,
                    help="cap rows scanned while planning chunks, for a bounded sample")
    ap.add_argument("--max-chunks", type=int, default=None)
    ap.add_argument("--budget-s", type=float, default=None)
    ap.add_argument("--chunk-size", type=int, default=50000)
    ap.add_argument("--stop-file", type=Path, default=STOP_FILE_DEFAULT)
    args = ap.parse_args()

    docs = REPO / "docs"
    if not args.dry_run:
        size_state = board_patch_size_state(docs)
        if not size_state["ok"] and not args.allow_large:
            print(f"REFUSING: {size_state['reason']}. Re-run with --allow-large.")
            return 1

    store = ObituaryStore().load()
    covered = _covered_counties(store)
    print(f"[{time.strftime('%H:%M:%S')}] store: {len(store)} records, "
          f"{len(covered)} covered (state, county) pairs", flush=True)

    print(f"[{time.strftime('%H:%M:%S')}] building county-grouped chunk plan "
          f"(chunk-size={args.chunk_size}, max-rows={args.max_rows})...", flush=True)
    chunks, scanned, skipped = build_chunk_plan(docs, args.chunk_size, max_rows=args.max_rows)
    print(f"[{time.strftime('%H:%M:%S')}] {len(chunks)} chunks, {scanned} rows scanned, "
          f"{skipped} skipped (no dedupe key)", flush=True)

    t0 = time.time()
    totals = {"loaded": 0, "eligible": 0, "needing": 0, "matched": 0, "stamped": 0, "patched": 0}
    done_chunks = 0
    for i, chunk_keys in enumerate(chunks):
        if args.stop_file.exists():
            print(f"[{time.strftime('%H:%M:%S')}] stop file present, exiting after "
                  f"{done_chunks} chunks", flush=True)
            break
        if args.max_chunks is not None and done_chunks >= args.max_chunks:
            break
        if args.budget_s is not None and (time.time() - t0) >= args.budget_s:
            print(f"[{time.strftime('%H:%M:%S')}] budget exhausted after "
                  f"{done_chunks} chunks", flush=True)
            break
        stats = process_chunk(docs, chunk_keys, args.dry_run, store, covered)
        for k in totals:
            totals[k] += stats[k]
        done_chunks += 1
        print(f"[{time.strftime('%H:%M:%S')}] chunk {i + 1}/{len(chunks)}: {stats}", flush=True)

    elapsed = time.time() - t0
    print(f"[{time.strftime('%H:%M:%S')}] done: {done_chunks} chunks in {elapsed:.1f}s -- "
          f"{totals}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
