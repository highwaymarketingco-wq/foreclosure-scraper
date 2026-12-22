#!/usr/bin/env python3
"""Board-wide run of the REAL enrich_lien_stack() (enrichment_lien_stack.py), screening every
row that hasn't been checked against it yet, not just whatever counties a full pipeline pass
happened to touch (no logged enrich_board_chunked.py run exists anywhere -- that function is
wired into the pipeline, per its own import at the "lien_stack" step, but the pipeline itself
hasn't had a complete run since October).

WHY COUNTY-GROUPED CHUNKS, NOT ARBITRARY BATCHES. enrich_lien_stack() builds a lien_index by
scanning EVERY listing passed to one call for raw['sc_state_tax_lien'], keyed (county,
name-tokens), then matches every OTHER listing in that SAME call against the index. A county's
tax-lien row and its matching subject row must be in the SAME call or the match is silently
lost forever -- exactly the cross-chunk risk enrich_board_chunked.py's own module docstring
discloses and narrows for its three population-level enrichers (score_board, board_quality,
board_qa). This script reuses THAT file's own build_chunk_plan() (groups by (state, county),
splits an oversized county by parcel-subkey without ever separating two rows that share one)
rather than inventing a second, un-audited chunker for the same hazard.

STAMP, AND WHY A NEW FIELD. gap_matrix.py's checked_columns() currently credits the 'liens'
column only from raw['rod'], raw['liens'], or raw['rod_lien_sweep']. That last field is a
DIFFERENT, already-owned mechanism (enrichment_register_lien_sweep.py / backfill_cchs_lien_
sweep.py: a real register-of-deeds adverse-lien sweep) -- reusing it here would falsely claim a
ROD sweep ran when only this SCDOR-tax-lien join did. So this script stamps a new, honestly
named field, raw['lien_stack_screened'] = {"checked_at": iso, "matched": bool, "version": 1},
on every row lien_stack considered (hit or not), and a companion change teaches gap_matrix.py's
checked_columns() to also credit 'liens' from it -- same commit, so the credit side of this
backfill isn't "built but unwired" the way the enrichment itself was before today.

BOARD I/O: board_stream.iter_board_rows() (streaming) to plan and load each chunk, a single
enrich_lien_stack() call per chunk (unchanged), then web_artifact.patch_existing_rows() for the
rows that changed -- never load_board()/write_artifact() for the whole board.

SELF-STOPPING: checks --stop-file before every chunk (touch it to stop a running loop cleanly);
--max-chunks / --budget-s bound a single invocation for a sample run or a VM3 relaunch loop.

    python scripts/backfill_lien_stack_boardwide.py --dry-run --max-rows 5000
    python scripts/backfill_lien_stack_boardwide.py --allow-large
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
from foreclosure_scraper.enrichment_lien_stack import (  # noqa: E402
    _is_business, _name_tokens, enrich_lien_stack,
)
from foreclosure_scraper.models import Listing  # noqa: E402
from foreclosure_scraper.web_artifact import (  # noqa: E402
    BoardChangedSinceLoad, BoardLockBusy, board_lock, board_patch_size_state, patch_existing_rows,
)
from enrich_board_chunked import build_chunk_plan, _dedupe_key_of_rec  # noqa: E402

STOP_FILE_DEFAULT = REPO / "docs" / "handoff" / "lien_stack_boardwide.stop"


def _already_screened(raw: dict) -> bool:
    # Deliberately NOT raw.get("liens") -- that field is also written by
    # enrichment_dew_liens.py / enrichment_irs_lien.py for a DIFFERENT lien type;
    # a row with one of those already present has not necessarily been through
    # THIS (SCDOR state-tax-lien) join yet, and skipping it here would silently
    # drop a real lien_stack match.
    return bool(raw.get("lien_stack_screened"))


def _is_eligible(li: Listing) -> bool:
    """SCOPED 2026-12-22 (owner directive, after chunk 1 stamped 43,362 NC rows the SCDOR
    index can never match): the lien_index enrich_lien_stack() builds is keyed from
    raw['sc_state_tax_lien'] rows -- SOUTH CAROLINA ONLY -- and its own subject-matching loop
    already skips any owner name under 3 tokens or read as a business (mirrors the index's
    own 3-token minimum, see enrichment_lien_stack.py). A row outside SC, or with no usable
    owner name, was never eligible to be matched against that index -- screening and stamping
    it anyway is a real write (board lock + patch export + Mac sync) for a check that could
    never have found anything. Same predicate as gap_matrix.py's checked_columns() liens
    credit gate (kept identical on purpose, so this script's own 'eligible' count and
    gap_matrix's credited count agree): state must be SC, and the owner name (gis.owner else
    defendant) must tokenize to 3+ tokens and not read as a business.
    """
    if (li.state or "").strip().upper() != "SC":
        return False
    raw = li.raw if isinstance(li.raw, dict) else {}
    gis = raw.get("gis") or {}
    toks: frozenset = frozenset()
    for cand in (gis.get("owner"), li.defendant):
        toks = _name_tokens(cand)
        if toks:
            break
    return len(toks) >= 3 and not _is_business(toks)


def _stamp_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def screen_listings(listings: list[Listing], keys: dict[int, str]) -> tuple[dict, dict]:
    """Pure (no I/O): run enrich_lien_stack() once over the WHOLE list (needed for index
    correctness, see module docstring -- a lien-source row must stay in the same call as the
    subjects it might match, even though it is never itself a stamping candidate), then
    compute patches + stats for the SC-eligible rows (see _is_eligible()) not yet stamped. An
    ineligible row (not SC, or no usable owner name) is left alone entirely: no patch, no
    stamp, not counted below -- it stays unstamped on every future run too, which is the
    point (nothing to gain by re-touching it). `keys` maps id(listing) -> its dedupe_key,
    computed by the caller BEFORE this call touches raw."""
    eligible = [li for li in listings if _is_eligible(li)]
    needing = [li for li in eligible
               if not _already_screened(li.raw if isinstance(li.raw, dict) else {})]
    if not needing:
        return {}, {"loaded": len(listings), "eligible": len(eligible), "needing": 0,
                     "matched": 0, "stamped": 0}

    enrich_lien_stack(listings)  # full chunk: lien-source rows must stay in scope

    now = _stamp_now()
    patches: dict[str, dict] = {}
    matched = 0
    for li in needing:
        raw = li.raw if isinstance(li.raw, dict) else {}
        has_real_lien = any(x.get("source") == "sc_state_tax_lien"
                             for x in (raw.get("liens") or []))
        if has_real_lien:
            matched += 1
        stamp = {"checked_at": now, "matched": has_real_lien, "version": 1}
        # FIXED 2026-12-22: patch_existing_rows() (web_artifact.py and its board_db twin)
        # merges a patch's "raw" sub-key into the row's raw dict; any OTHER key in the patch
        # is set as a TOP-LEVEL record field instead. A bare {"lien_stack_screened": stamp}
        # landed lien_stack_screened (and liens, for matched rows) as bogus top-level JSON
        # keys sibling to "raw" -- never seen by raw.get("lien_stack_screened") on reread, so
        # _already_screened() never recognized a row as done and gap_matrix's credit logic
        # never saw the stamp either. Caught live on VM3 after chunk 1 (43,362 rows) landed
        # this way -- those rows were cleaned up and will be re-screened correctly.
        raw_patch: dict = {"lien_stack_screened": stamp}
        if has_real_lien:
            raw_patch["liens"] = raw.get("liens")
        patches[keys[id(li)]] = {"raw": raw_patch}
    return patches, {"loaded": len(listings), "eligible": len(eligible), "needing": len(needing),
                      "matched": matched, "stamped": len(patches)}


def process_chunk(docs: Path, chunk_keys: frozenset, dry_run: bool) -> dict:
    listings: list[Listing] = []
    keys: dict[int, str] = {}
    for rec in iter_board_rows(docs / "listings.json.gz"):
        key = _dedupe_key_of_rec(rec)
        if key is None or key not in chunk_keys:
            continue
        li = Listing.model_validate(rec)
        listings.append(li)
        keys[id(li)] = key

    patches, stats = screen_listings(listings, keys)
    if dry_run or not patches:
        stats["patched"] = 0
        return stats

    # FIXED 2026-12-22: the real VM3 run crashed on chunk 1 with an UNCAUGHT BoardLockBusy
    # (board.lock held by a concurrent writer, e.g. backfill_tax_aging) -- board_lock()'s
    # own default wait=0.0 means "fail immediately if busy," and this is the exact same
    # contended-host failure mode backfill_deed_chain_v2.py's own comments document in
    # detail (5-17 writers rotating one lock on this board, hold times observed at 10-12+
    # min). A few retries, each with a real internal wait, turns "lose the whole run" into
    # "wait a while longer" at zero cost when the lock is free. patch_existing_rows() also
    # re-streams the board fresh on every call, so retrying the whole lock+patch sequence on
    # a BoardChangedSinceLoad (another writer replaced the board between load and write) is
    # correct too, same reasoning deed_chain_v2 already uses.
    _ATTEMPTS = 8
    result = None
    for attempt in range(_ATTEMPTS):
        try:
            with board_lock(owner="backfill_lien_stack_boardwide", wait=600, poll=10):
                result = patch_existing_rows(patches, {"job": "lien_stack_boardwide"}, docs_dir=docs)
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

    print(f"[{time.strftime('%H:%M:%S')}] building county-grouped chunk plan "
          f"(chunk-size={args.chunk_size}, max-rows={args.max_rows})...", flush=True)
    chunks, scanned, skipped = build_chunk_plan(docs, args.chunk_size, max_rows=args.max_rows)
    print(f"[{time.strftime('%H:%M:%S')}] {len(chunks)} chunks, {scanned} rows scanned, "
          f"{skipped} skipped (no dedupe key)", flush=True)

    t0 = time.time()
    totals = {"loaded": 0, "needing": 0, "matched": 0, "stamped": 0, "patched": 0}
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
        stats = process_chunk(docs, chunk_keys, args.dry_run)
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
