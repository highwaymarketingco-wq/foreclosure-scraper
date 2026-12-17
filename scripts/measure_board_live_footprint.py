#!/usr/bin/env python3
"""What it REALLY costs, right now, to hold the whole board as one list of live
Listing objects -- the peak the merge_prior_board() -> correct_prior_rows() ->
the whole enrichment tail -> dedupe() -> write_artifact() stretch of main.py's
run() holds resident for the pipeline's whole, multi-hour duration. READ-ONLY:
streams via web_artifact._iter_board_records(), no network, no mutation, no
board lock, nothing written.

Why this exists and the methodology, in order (2026-12-17): a 2026-12-16 session
measured this on VM1 and, after catching its own front-loaded-cost artifact
(ru_maxrss is a monotonic HIGH-WATER MARK, so a naive two-point before/after can
read 0.0 delta if a warm-up phase already pushed the peak as high as the
measured phase needs), landed on ~30 KB/row via a small warm-then-hold step.
This script replicates that corrected technique but (a) samples SYSTEMATICALLY
across the WHOLE board (every Nth row via --stride, not just a sequential head
slice) because per-row richness varies by which part of the board you land in --
a purely-sequential sample risks measuring one unrepresentative slice, not the
board's real average; this was caught directly: a first head-sample run here
gave a misleadingly high ~47 GB extrapolation that a systematic re-sample
corrected to ~30.5 GB; and (b) holds rows CUMULATIVELY across chunks (never
discarding) rather than discard-then-separately-hold, since that is what the
real `deduped`/`enriched` list in main.py actually does -- it never shrinks
mid-run. Chunk 1 is excluded from the steady-state average (cold-start /
allocator-arena-growth cost, several times any later chunk's marginal cost --
the exact artifact the Dec16 session's own first pass also had to correct for).

Cross-validate before trusting a run's output: this is the THIRD independent
measurement of this same question (see the 2026-12-16 VM1 session's own
~27-30 GB corrected estimate, and a same-day Task-F extrapolation from the
2026-10-04 Oracle VM trial's ratio at ~32-33 GB) -- a fourth run landing well
outside that ~27-33 GB band on a board of similar size is a signal to
re-examine the sample, not to trust a new number blindly.

    python scripts/measure_board_live_footprint.py
    python scripts/measure_board_live_footprint.py --total-sample 96000 --chunks 16
"""
from __future__ import annotations

import argparse
import gc
import json
import resource
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from foreclosure_scraper import web_artifact as wa  # noqa: E402
from foreclosure_scraper.models import Listing  # noqa: E402

DOCS = ROOT / "docs"
UNIT_DIVISOR = 1024 * 1024 if sys.platform == "darwin" else 1024  # macOS: bytes; Linux: KB


def rss_mb() -> float:
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / UNIT_DIVISOR


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--total-sample", type=int, default=48_000,
                     help="Total rows to sample across the whole board (default 48000).")
    ap.add_argument("--chunks", type=int, default=12,
                     help="Number of cumulative hold-chunks to measure (default 12).")
    ap.add_argument("--json", type=Path, default=None,
                     help="Optional path to write the summary as JSON.")
    args = ap.parse_args()

    manifest = json.loads((DOCS / "board.manifest.json").read_text())
    real_count = manifest["count"]
    stride = max(1, real_count // args.total_sample)
    chunk_target = args.total_sample // args.chunks
    print(f"[plan] real_count={real_count:,} stride={stride} "
          f"chunks={args.chunks} x ~{chunk_target}/chunk")

    t0 = time.time()
    held: list[Listing] = []
    raw_bytes_total = 0
    n_ok_total = 0
    prev_rss = rss_mb()
    print(f"[start] rss={prev_rss:.1f} MB")

    chunk_deltas: list[tuple[int, float, float]] = []
    it = wa._iter_board_records(DOCS)
    seen = 0
    chunk_n_ok = 0
    chunk_idx = 0
    t_chunk = time.time()
    for raw in it:
        seen += 1
        if seen % stride != 0:
            continue
        raw_bytes_total += len(json.dumps(raw))
        try:
            held.append(Listing.model_validate(raw))
            chunk_n_ok += 1
            n_ok_total += 1
        except Exception:
            pass
        if chunk_n_ok >= chunk_target:
            gc.collect()
            rss_now = rss_mb()
            delta = rss_now - prev_rss
            per_row_kb = (delta * 1024) / chunk_n_ok if chunk_n_ok else float("nan")
            chunk_deltas.append((chunk_n_ok, delta, per_row_kb))
            chunk_idx += 1
            print(f"[chunk {chunk_idx}/{args.chunks}] +{chunk_n_ok} sampled rows "
                  f"(seen {seen:,}/{real_count:,}) in {time.time()-t_chunk:.1f}s, "
                  f"rss={rss_now:.1f} MB (+{delta:.1f} MB, {per_row_kb:.2f} KB/row)")
            prev_rss = rss_now
            chunk_n_ok = 0
            t_chunk = time.time()
            if chunk_idx >= args.chunks:
                break

    rest = chunk_deltas[1:]  # exclude chunk 1's cold-start artifact
    rest_rows = sum(c[0] for c in rest)
    rest_mb = sum(c[1] for c in rest)
    steady_kb_per_row = (rest_mb * 1024) / rest_rows if rest_rows else float("nan")
    per_row_kb_json = raw_bytes_total / n_ok_total / 1024 if n_ok_total else float("nan")
    extrapolated_gb = steady_kb_per_row * real_count / 1024 / 1024

    print(f"\n[summary] total held = {n_ok_total} rows, final rss = {rss_mb():.1f} MB")
    print(f"[summary] steady-state (chunks 2..N, {rest_rows} rows) = "
          f"{steady_kb_per_row:.2f} KB/row")
    print(f"[summary] on-disk JSON equivalent = {per_row_kb_json:.2f} KB/row "
          f"(live:json ratio = {steady_kb_per_row / per_row_kb_json:.2f}x)")
    print(f"[extrapolate] {steady_kb_per_row:.2f} KB/row x {real_count:,} rows = "
          f"{extrapolated_gb:.1f} GB to hold the whole real board warm, live, as one list")
    print(f"[done] total wall time {time.time()-t0:.1f}s")

    if args.json:
        args.json.write_text(json.dumps({
            "real_count": real_count,
            "steady_state_kb_per_row": steady_kb_per_row,
            "json_kb_per_row": per_row_kb_json,
            "extrapolated_gb": extrapolated_gb,
            "chunk_deltas": chunk_deltas,
        }, indent=2))
        print(f"[json] wrote {args.json}")


if __name__ == "__main__":
    main()
