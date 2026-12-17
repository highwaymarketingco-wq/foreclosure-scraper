#!/usr/bin/env python3
"""Regenerate listings_slim.json(.gz) and run_meta.json's board block, without
load_board() or write_artifact() -- both OOM on this board's current size.

HISTORY, READ BEFORE CHANGING THIS AGAIN. v1 of this script streamed
board_stream.iter_board_rows() (no detail merge -- confirmed slim never reads
comps/vision/cama) but still HYDRATED every row into a Listing and accumulated
list[Listing] for write_artifact(), reasoning that write_artifact() itself was
memory-safe since its own 2026-10-05 rewrite. That held on the Mac (679,969
rows, ~600MB RSS) but OOM-killed the VM (dmesg: anon-rss 19.8GB on a 22GB box,
pid 3215704/3216926) on the SAME row count (676,943, confirmed via a separate
count-only iter_board_rows() pass that cost ~40MB) -- the VM's rows carry FAR
more raw content per row than the Mac's (continuously enriched by 7+ standing
wrappers there for months; the Mac's checkout is comparatively lean), so
list[Listing] itself, not detail-merging, was the real remaining cost.

v2 (this version) never builds list[Listing] and never calls write_artifact()
at all. For each raw row dict iter_board_rows() yields:
  1. annotate_stale_links(rec) -- mutates in place, the ONE thing _to_dict()
     does that _SLIM_TOP carries nothing else of (confirmed: the SC
     assessed_value fix and legal_description truncation _to_dict() also does
     touch fields NOT in _SLIM_TOP, so they don't matter for slim; the
     owner_email repair lives inside _project_slim_record itself already).
  2. the same invalid-street-address nulling _to_dict() does (street_address
     IS in _SLIM_TOP -- skipping this would ship court-doc/lien placeholders
     as if they were real addresses).
  3. _project_slim_record(rec) -- takes a plain dict (confirmed: no Listing
     needed), does its own exact _SLIM_RAW-based extraction regardless of
     whether the input was pre-trimmed by _slim_raw()/RAW_KEEP (it only ever
     copies what _SLIM_RAW names, so unfiltered input is equivalent, never
     wrong).
Only the SMALL projected result is kept (bounded by slim's own ~87MB-gzipped
footprint for the whole board, the entire reason "slim" exists) -- the raw
row is discarded immediately after. No list proportional to the FULL board's
raw content is ever held.

The board_lock() is held ONLY around the final write (slim files +
run_meta.json's board key), not the long read -- other standing wrappers on
the VM need that lock far more often than this script runs, so there's no
reason to hold it for the few minutes the streaming read takes. The count
this script writes to run_meta.json always matches exactly what it writes to
listings_slim.json, by construction, regardless of whether listings.json
itself changed slightly during the read -- boardExpectedCount() only compares
those two against each other, so self-consistency (not instant-of-read
perfection against listings.json) is all it needs.

detail_shards is deliberately left OUT of the board block this writes (not
carried forward from any prior run_meta.json): this script does not touch
docs/detail_shards/, and a stale shards reference would be worse than none
(see _emit_slim's own docstring on exactly this). Every OTHER run_meta.json
key is read and preserved untouched -- only "board" is replaced.

    python scripts/republish_slim_only.py --dry-run
    python scripts/republish_slim_only.py
"""
from __future__ import annotations

import argparse
import gzip
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))
DOCS = REPO / "docs"


def _build_slim_rows(annotate_stale_links, is_valid_addr, project_slim_record,
                      bulk_noise_sources, iter_board_rows):
    # Pass 1: just the `source` of every row, to decide the bulk-noise set
    # (web_artifact._bulk_noise_sources) BEFORE projecting any row — the
    # predicate is global (>=N rows for that source across the WHOLE board),
    # so there is no way to know it mid-stream. Still bounded memory: this
    # never holds more than a small Counter, never a row.
    bulk_sources = bulk_noise_sources(
        rec.get("source") for rec in iter_board_rows(DOCS / "listings.json.gz")
        if isinstance(rec, dict))

    # Pass 2: the real build, same as before, now with bulk_sources threaded
    # through so bulk-noise rows (see _is_bulk_noise_row) get the lighter stub.
    rows = []
    dropped = 0
    for rec in iter_board_rows(DOCS / "listings.json.gz"):
        if not isinstance(rec, dict):
            dropped += 1
            continue
        annotate_stale_links(rec)
        if not is_valid_addr(rec.get("street_address")):
            rec["street_address"] = None
        rows.append(project_slim_record(rec, bulk_sources))
    return rows, dropped


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true",
                     help="project and count only; no lock, no write")
    ap.add_argument("--wait-seconds", type=float, default=0.0,
                     help="poll for the board lock up to this long instead of "
                          "failing immediately on BoardLockBusy (board_lock()'s "
                          "own wait param, 5s poll interval) -- only matters "
                          "for the final write, not the read")
    args = ap.parse_args()

    from foreclosure_scraper.board_stream import iter_board_rows
    from foreclosure_scraper.stale_link_fallback import annotate_stale_links
    from foreclosure_scraper.web_artifact import (
        _is_valid_street_address, _project_slim_record, _bulk_noise_sources,
        _atomic_write_bytes, board_lock,
    )

    rows, dropped = _build_slim_rows(
        annotate_stale_links, _is_valid_street_address, _project_slim_record,
        _bulk_noise_sources, iter_board_rows,
    )
    print(f"projected {len(rows):,} rows, dropped {dropped:,} malformed")

    if args.dry_run:
        return 0

    def _write() -> None:
        parts = [
            json.dumps(r, ensure_ascii=False, default=str, separators=(",", ":")).encode("utf-8")
            for r in rows
        ]
        body = b"[" + b",".join(parts) + b"]"
        _atomic_write_bytes(DOCS / "listings_slim.json", body)
        _atomic_write_bytes(DOCS / "listings_slim.json.gz",
                             gzip.compress(body, compresslevel=9, mtime=0))

        meta_path = DOCS / "run_meta.json"
        meta: dict = {}
        if meta_path.exists():
            try:
                meta = json.loads(meta_path.read_text())
            except Exception:
                meta = {}
        if not isinstance(meta, dict):
            meta = {}
        meta["board"] = {"schema": "slim-v1", "count": len(rows)}
        _atomic_write_bytes(
            meta_path,
            json.dumps(meta, ensure_ascii=False, default=str, indent=2).encode("utf-8"),
        )
        print(f"wrote {DOCS / 'listings_slim.json'} (+.gz) and {meta_path}")

    with board_lock(REPO, owner="republish_slim_only", wait=args.wait_seconds):
        _write()
    return 0


if __name__ == "__main__":
    sys.exit(main())
