#!/usr/bin/env python3
"""Run enrich_deed_chain() board-wide using the modern streamed/patch board I/O instead of
scripts/backfill_deed_chain.py's load_board()/write_artifact(). That script's load_board() call
alone was measured live 2026-10-22 at 13.5GB RSS and still climbing after <2 minutes (full
Pydantic validation of 447,664 rows) -- killed before it risked an OOM.

A FIRST attempt here still held every row's full `raw` dict (via lightweight model_construct,
not full validation) in memory at once -- also killed, at 19+ GB RSS and still climbing. The
real cost isn't validation, it's simply holding 447K rows' nested raw dicts simultaneously
(Python object overhead on deeply nested structures is real).

Fixed with a genuine two-pass, bounded-memory design:
  PASS 1 -- stream the board ONCE collecting only (lat, lng) per row (tiny: a list of float
            pairs, no raw data at all) and compute block_binding.shared_points() from that.
            This is the one thing that genuinely needs whole-board context; it's cheap.
  PASS 2 -- stream the board AGAIN in bounded batches (default 20,000 rows). Each batch builds
            light Listings WITH raw, calls enrich_deed_chain(batch, shared_pts=<pass 1's set>)
            (enrichment_deed_chain.py now accepts a precomputed set, added alongside this
            script), patches results, then DISCARDS the batch before the next one. Peak memory
            is bounded by one batch's raw data, not the whole board's.

    python scripts/backfill_deed_chain_v2.py --dry-run
    BOARD_PATCH_ALLOW_LARGE=1 python scripts/backfill_deed_chain_v2.py
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))

# AUTO-RESUME (2026-11-25). Found live via gap_matrix.py: despite the two board_lock retry
# fixes above both confirmed firing-and-succeeding, real board coverage for deed_chain_fetched
# and its 3 dependents had NOT moved AT ALL since the 2026-11-24 baseline (covered=129,900,
# identical digit-for-digit in both runs). Root cause: this script's own --skip-rows flag
# already existed for manual resume, but the standing wrapper
# (for i in $(seq 1 1000); do python3.12 scripts/backfill_deed_chain_v2.py --allow-large; ...)
# never passes it, so EVERY crash-and-relaunch starts pass 2 over at row 0. Every "deed_chain.done"
# line logged this session shows IDENTICAL stamped/cleared counts for the first one or two
# batches -- direct proof the run has never gotten past ~40,000 of 633,730 rows before something
# (lock contention, a future exception type, host load) ends it, no matter how robust a single
# flush() is. This file persists the last successfully-flushed row boundary locally (per host,
# not git-tracked -- logs/ is gitignored) so a relaunch resumes instead of redoing the same
# early rows forever; a full clean finish resets it to 0 so the next natural pass re-scans
# everything (to pick up newly added/changed rows), rather than resuming into "0 rows left"
# forever.
_RESUME_FILE = REPO / "logs" / "deed_chain_v2_resume.json"


def _load_resume_skip() -> int:
    try:
        return max(0, int(json.loads(_RESUME_FILE.read_text())["skip_rows"]))
    except (OSError, ValueError, KeyError, TypeError):
        return 0


def _save_resume_skip(n: int) -> None:
    from datetime import datetime, timezone
    try:
        _RESUME_FILE.parent.mkdir(parents=True, exist_ok=True)
        _RESUME_FILE.write_text(json.dumps(
            {"skip_rows": n, "updated_at": datetime.now(timezone.utc).isoformat()}))
    except OSError:
        pass  # resume is a throughput optimization, never worth failing the run over

from foreclosure_scraper.board_stream import iter_board_rows  # noqa: E402
from foreclosure_scraper.block_binding import FALLBACK_POINT_MIN_ROWS  # noqa: E402
from foreclosure_scraper.enrichment_deed_chain import enrich_deed_chain  # noqa: E402
from foreclosure_scraper.models import Listing  # noqa: E402
from foreclosure_scraper.web_artifact import (  # noqa: E402
    BoardChangedSinceLoad, BoardLockBusy, _APPEND_SIG_FIELDS, board_lock, board_patch_size_state,
    patch_existing_rows,
)

_LIGHT_FIELDS = _APPEND_SIG_FIELDS + ("raw", "latitude", "longitude")


def _digest(value) -> str:
    """A stable fingerprint of a deed_chain value, to tell a changed one from a re-save."""
    return hashlib.sha1(
        json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()


def _point(rec: dict):
    lat, lng = rec.get("latitude"), rec.get("longitude")
    try:
        return (round(float(lat), 5), round(float(lng), 5))
    except (TypeError, ValueError):
        return None


def _compute_shared_points(docs_dir: Path) -> tuple[set, dict]:
    """(fallback points shared by many rows, {dedupe key: row count} for keys held by 2+ rows).

    SHARED KEYS (2026-12-23). This lane saves by dedupe key, and a patch for a key lands on
    every row that holds it. Two rows of one key whose own deed chains differ therefore
    overwrote each other on every pass: on VM1 each pass "changed" the same 494 rows (applied
    1,000 = two rows a key), and 12,127 of the 14,973 patches waiting for the Mac were 266
    keys saved about 45 times each. Rows of a shared key are now held to the end of the pass
    and saved only when every row of the key came out with the same value."""
    from collections import Counter
    n: Counter = Counter()
    keys: Counter = Counter()
    total = 0
    for rec in iter_board_rows(docs_dir / "listings.json.gz"):
        p = _point(rec)
        if p is not None:
            n[p] += 1
        try:
            keys[Listing.model_construct(**{k: rec.get(k) for k in _LIGHT_FIELDS}).dedupe_key()] += 1
        except Exception:  # noqa: BLE001
            pass
        total += 1
    print(f"pass 1: {total:,} rows scanned for (lat,lng) clustering")
    return ({p for p, c in n.items() if c >= FALLBACK_POINT_MIN_ROWS},
            {k: c for k, c in keys.items() if c > 1})


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--allow-large", action="store_true")
    ap.add_argument("--batch-size", type=int, default=20000)
    ap.add_argument("--skip-rows", type=int, default=None,
                     help="Resume support: skip this many streamed rows before batching. If "
                          "omitted (the normal case -- the standing wrapper never passes this), "
                          "auto-resumes from logs/deed_chain_v2_resume.json, the last row "
                          "boundary this host successfully flushed. Pass 0 explicitly to force "
                          "a full fresh pass, ignoring any saved resume point.")
    ap.add_argument("--rest-hours", type=float, default=6.0,
                    help="after a pass that found nothing to do, later runs exit at once "
                         "for this many hours (0 = never rest)")
    ap.add_argument("--idle-below", type=int, default=25,
                    help="a full pass that saved fewer rows than this counts as having "
                         "found nothing to do")
    args = ap.parse_args()

    # A standing wrapper starts a new full pass 20 seconds after the last one ends. Once the
    # board is stamped a pass recomputes every row to save a handful (VM1, 2026-12-24: 518,826
    # rows unchanged, 9 saved, pass after pass).
    from foreclosure_scraper.patch_identity import mark_idle, resting
    idle_marker = REPO / "logs" / "backfill_deed_chain_v2.idle"
    if (not args.dry_run and args.skip_rows is None and args.rest_hours > 0
            and not _load_resume_skip() and resting(idle_marker, args.rest_hours)):
        print(f"resting: the last full pass saved almost nothing ({idle_marker.name})")
        return 0
    skip_rows = args.skip_rows if args.skip_rows is not None else _load_resume_skip()
    if skip_rows:
        print(f"resuming: skipping {skip_rows:,} rows already flushed by a prior run")

    docs_dir = REPO / "docs"
    if not args.dry_run:
        size_state = board_patch_size_state(docs_dir)
        if not size_state["ok"] and not args.allow_large:
            print(f"REFUSING: {size_state['reason']}. Re-run with --allow-large.")
            return 1
        if args.allow_large:
            os.environ["BOARD_PATCH_ALLOW_LARGE"] = "1"

    shared_pts, shared_keys = _compute_shared_points(docs_dir)
    print(f"shared fallback points: {len(shared_pts):,}; keys held by several rows: {len(shared_keys):,}")
    held: dict[str, list] = {}      # shared key -> [(value now or None, digest before)] per row

    total_rows = 0
    before_count = 0
    after_count = 0
    cleared_count = 0
    new_count = 0
    total_patched = 0
    changed_count = unchanged_count = 0
    batch: list[tuple[str, Listing, str]] = []

    def flush(batch: list[tuple[str, Listing, str]]) -> None:
        nonlocal after_count, total_patched, cleared_count, new_count
        nonlocal changed_count, unchanged_count
        if not batch:
            return
        listings = [li for _, li, _ in batch]
        enrich_deed_chain(listings, shared_pts=shared_pts)
        patches = {}
        for key, li, had_before in batch:
            if key is None or not (li.parcel_id or li.street_address
                                    or (li.case_number and li.county)):
                continue
            has_now = isinstance(li.raw, dict) and isinstance(li.raw.get("deed_chain"), dict)
            if has_now:
                after_count += 1
            if key in shared_keys:      # decided at the end of the pass: see SHARED KEYS
                held.setdefault(key, []).append((li.raw["deed_chain"] if has_now else None, had_before))
                continue
            if has_now and not had_before:
                new_count += 1
                patches[key] = {"raw": {"deed_chain": li.raw["deed_chain"]}}
            elif had_before and not has_now:
                # enrich_deed_chain() deliberately pops a stale deed_chain built from a
                # fallback-point-contaminated source when it finds no genuine records this
                # pass (enrichment_deed_chain.py line ~408) -- must propagate the removal to
                # the board too, not just skip it, or the wrong data stays live.
                cleared_count += 1
                patches[key] = {"raw": {"deed_chain": None}}
            elif has_now and had_before:
                # Refreshed: save it only when the value changed. Saved unconditionally, as
                # it was until 2026-12-21, 93% of this lane's patches on VM1 (4.48M of 4.82M
                # in five hours, 2.3 GB of export files) wrote back what the row already had.
                if _digest(li.raw["deed_chain"]) != had_before:
                    changed_count += 1
                    patches[key] = {"raw": {"deed_chain": li.raw["deed_chain"]}}
                else:
                    unchanged_count += 1
        save(patches)

    def save(patches: dict) -> None:
        nonlocal total_patched
        if not patches or args.dry_run:
            return
        # FIXED 2026-11-24: board_lock(wait=600) already retries internally for up to 600s,
        # but on this VM that is NOT always enough -- the other standing lanes (meck_gis_attrs,
        # meck_code_enforcement) are observed live holding the SAME lock for 10+ minutes at a
        # stretch. Before this fix, a single BoardLockBusy here was uncaught and crashed the
        # WHOLE multi-hour run (pass 1 + however much of pass 2 had completed), and the
        # supervisor's relaunch starts over from row 0 every time -- on a contended host this
        # could mean near-zero net progress despite "running continuously" for hours (confirmed
        # live: logs/manual_deed_chain_v2_run.log shows BoardLockBusy crashes on most
        # invocations). Retrying the SAME lock acquisition a few more times here (each with its
        # own full 600s internal wait) costs nothing when the lock is free, and turns a
        # transient long hold into "wait a while longer" instead of "lose this whole run."
        #
        # EXTENDED 2026-11-25: confirmed live that the first fix's own retry can SUCCEED at
        # acquiring the lock and still crash one line later. patch_existing_rows() stamps
        # listings.json's mtime/size (web_artifact.py's _LOAD_STAMPS) after its own first
        # successful write in this process; every call after that checks the file still
        # matches that stamp before writing again (BoardChangedSinceLoad otherwise -- "another
        # writer replaced the board while this one worked on a stale copy"). On this host,
        # 5+ other lanes each take the lock and write in the gap between two of THIS script's
        # own flush() calls, so the stamp from our last write is routinely stale by the time we
        # get the lock back -- confirmed live 2026-11-25 00:17-ish: lock acquired on a retry
        # (attempt 1/4 against backfill_mecklenburg_code_enforcement), then
        # BoardChangedSinceLoad fired on the very next line and crashed the run (same
        # restart-from-row-0 cost the first fix was written to avoid). patch_existing_rows()
        # re-streams the current board fresh on every call rather than reusing anything from an
        # earlier call, so simply retrying the whole lock+patch sequence again is correct here
        # too, same as BoardLockBusy -- it will see the board as it is right now, not the stale
        # view that triggered the guard.
        #
        # WIDENED 2026-11-25 (same day, later): confirmed live that even the above two fixes
        # together can still exhaust against SUSTAINED contention -- watched one flush lose to
        # gis_attrs_boardwide, then mecklenburg_code_enforcement, then backfill_comps back to
        # back (3 different holders inside one 40-min window), and separately watched
        # mecklenburg_gis_attrs hold the SAME lock for 12 min straight (vs. the "10+ minutes"
        # this comment originally cited as the reason for 4 attempts -- hold times have grown,
        # not shrunk). Two consecutive full process lifetimes since the auto-resume fix
        # (deed_chain_v2_resume.json) deployed have now failed to complete even their FIRST
        # batch, meaning resume has had zero chance to prove itself -- it can only help once a
        # flush actually succeeds. Doubling the attempt budget (40 min worst case -> 80 min)
        # directly answers the observed hold-time growth; it does not fix the underlying
        # contention, but every attempt still costs nothing when the lock is free, same
        # reasoning as the original fix.
        _ATTEMPTS = 8
        for attempt in range(_ATTEMPTS):
            try:
                with board_lock(REPO, owner="deed_chain_backfill_v2", wait=600, poll=10):
                    pstats = patch_existing_rows(
                        patches, {"deed_chain_backfill_v2_batch": len(patches)}, docs_dir=docs_dir)
                break
            except (BoardLockBusy, BoardChangedSinceLoad) as exc:
                if attempt == _ATTEMPTS - 1:
                    raise
                print(f"  board write contention (attempt {attempt + 1}/{_ATTEMPTS}), retrying: "
                      f"{type(exc).__name__}: {exc}")
        print(f"  patch_existing_rows: {pstats}")
        total_patched += pstats.get("applied", 0)

    print("pass 2: streaming board in batches...")
    for rec in iter_board_rows(docs_dir / "listings.json.gz"):
        total_rows += 1
        if total_rows <= skip_rows:
            continue
        raw = rec.get("raw") if isinstance(rec.get("raw"), dict) else {}
        # "" when the row has no deed_chain; otherwise a digest of the value as it is on the
        # board now, taken before the enricher runs (it may rebuild the value in place).
        had_before = _digest(raw["deed_chain"]) if raw.get("deed_chain") else ""
        if had_before:
            before_count += 1
        li = Listing.model_construct(**{k: rec.get(k) for k in _LIGHT_FIELDS})
        try:
            key = li.dedupe_key()
        except Exception:  # noqa: BLE001
            key = None
        batch.append((key, li, had_before))
        if len(batch) >= args.batch_size:
            print(f"  batch at row {total_rows:,}...")
            flush(batch)
            batch = []
            if not args.dry_run:
                _save_resume_skip(total_rows)
    flush(batch)
    # Shared keys: save a key only when every row holding it was seen this pass and all of
    # them came out with the same value (or all with none); rows that disagree keep what
    # they have, so they are not written over each other pass after pass.
    shared_patches: dict[str, dict] = {}
    shared_disagree = shared_unseen = shared_same = 0
    for key, rows in held.items():
        if len(rows) != shared_keys[key]:
            shared_unseen += 1          # a resumed pass skipped some of its rows
            continue
        now = {_digest(v) if v is not None else "" for v, _ in rows}
        if len(now) != 1:
            shared_disagree += 1
            continue
        value, digest_now = rows[0][0], next(iter(now))
        if all(b == digest_now for _, b in rows):
            shared_same += 1
            continue
        if value is None:
            cleared_count += 1
        elif any(not b for _, b in rows):
            new_count += 1
        else:
            changed_count += 1
        shared_patches[key] = {"raw": {"deed_chain": value}}
    save(shared_patches)
    if not args.dry_run:
        # reached the end clean -- reset to 0 so the next natural pass re-scans the whole
        # board (new/changed rows since this run), instead of resuming into "nothing left"
        # forever.
        _save_resume_skip(0)

    print(f"\nboard rows: {total_rows:,}")
    print(f"rows with deed_chain before: {before_count:,}")
    print(f"rows with deed_chain after: {after_count:,} (net {after_count - before_count:+,})")
    print(f"  newly stamped: {new_count:,}")
    print(f"  cleared (stale/contaminated, no genuine records this pass): {cleared_count:,}")
    print(f"  refreshed with a changed value: {changed_count:,}; "
          f"unchanged, not saved again: {unchanged_count:,}")
    print(f"  keys held by several rows: saved (rows agree) {len(shared_patches):,}; already the same "
          f"{shared_same:,}; left as they are because the rows disagree {shared_disagree:,}; "
          f"not all rows seen this pass {shared_unseen:,}")
    if args.dry_run:
        print("DRY RUN -- nothing written.")
    else:
        print(f"total applied: {total_patched:,}")
        saved = new_count + cleared_count + changed_count
        mark_idle(idle_marker, idle=(not skip_rows and saved < args.idle_below))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
