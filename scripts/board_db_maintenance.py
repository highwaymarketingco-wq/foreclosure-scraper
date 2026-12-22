"""Weekly maintenance for the database-backed board (src/foreclosure_scraper/board_db.py).

  BOARD_DB=~/board.db .venv/bin/python scripts/board_db_maintenance.py
      Dry run (default). Reports current database/WAL size, free disk, whether
      a writer currently holds the board lock, and whether VACUUM would be
      eligible right now. Takes no lock and changes nothing.

  BOARD_DB=~/board.db .venv/bin/python scripts/board_db_maintenance.py --apply
      Take the exclusive board lock (waits up to --wait seconds for any
      in-flight writer to drain), run PRAGMA wal_checkpoint(TRUNCATE), then run
      VACUUM only if free disk is still at least --vacuum-margin times the
      database file's size afterward -- and if VACUUM ran, checkpoint again
      (VACUUM's own rewrite goes through the WAL, not the main file, so
      without this the WAL it leaves behind can be nearly as large as the
      database itself). Logs a disk snapshot before and after. If the lock
      cannot be had within --wait, this skips cleanly (exit 0,
      {"skipped": "lock busy", ...}) rather than queueing behind whatever
      holds it -- the next scheduled run tries again.

  ... --apply --skip-vacuum
      Still run the checkpoint, but never VACUUM this time even if the margin
      would allow it -- for a machine with other writers during the hours this
      happens to run (VACUUM's exclusive hold is long; the margin rule alone
      does not know about "now is a bad time", only "there is enough disk").

  ... --apply --vacuum-min-reclaim-pct 10
      Also skip VACUUM when it would not be worth its own cost: estimate what
      it would reclaim from PRAGMA freelist_count/page_count (the free-page
      fraction of the file) WITHOUT running it, and skip unless that estimate
      is at least this percent of the database. 10 is the default already --
      pass 0 to disable this gate and VACUUM on the disk-margin rule alone.
      Added 2026-12-22: VM3's VACUUM held the exclusive lock 996s to reclaim
      320MB of an 8.6GB database (3.7%) -- a real but small payoff that is not
      worth excluding every other writer on the machine for 16+ minutes every
      week. This gate and --skip-vacuum compose: both must allow VACUUM for it
      to run.

WHY. In-place UPDATEs grow board.db even when the row count does not: a
scoring-only pass with zero new rows grew it 9GB -> 11.2GB (+1.6GB WAL) on
2026-12-22 -- sqlite's own page churn, not real content growth, and it
tripped the export's disk guard. The WAL checkpoint (done once by hand that
day) reclaims the -wal file's disk; it is cheap and always safe to run. VACUUM
reclaims bloat in the database file itself, but needs roughly a full extra
copy of its size in free disk while it runs and excludes every other writer
for its whole duration (VACUUM is not a row-limited pass like
patch_existing_rows -- the exclusive board lock has to cover all of it), so it
only runs when there is room to spare, and only after the checkpoint has
already given back what it can for free.

Run this on a schedule (weekly, during a quiet window for that machine) via
cron/systemd, same as scripts/board_db_publish.sh's export loop -- not wired
into anything automatically by this script itself.
"""
from __future__ import annotations

import argparse
import json
import shutil
import sqlite3
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from foreclosure_scraper import board_db  # noqa: E402
from foreclosure_scraper import web_artifact as wa  # noqa: E402

DEFAULT_VACUUM_MARGIN = 2.5
DEFAULT_WAIT_S = 1800.0
DEFAULT_VACUUM_MIN_RECLAIM_PCT = 10.0


def _disk_snapshot(db_path: Path) -> dict:
    wal_path = db_path.with_name(db_path.name + "-wal")
    return {
        "free_bytes": shutil.disk_usage(db_path.parent).free,
        "db_bytes": db_path.stat().st_size if db_path.exists() else 0,
        "wal_bytes": wal_path.stat().st_size if wal_path.exists() else 0,
    }


def _lock_status(root: Path) -> str:
    d = wa.board_lock_dir(root)
    if not d.exists():
        return "not held"
    described = wa.board_lock_describe(d)
    return f"held ({described})" if described else "held"


def _vacuum_fits(snapshot: dict, margin: float) -> bool:
    # No existing database (db_bytes == 0) never happens here -- main() already
    # refused to run against a missing file -- so this is never a division/degenerate case.
    return snapshot["free_bytes"] >= margin * snapshot["db_bytes"]


def _vacuum_payoff(db_path: Path) -> dict:
    """Estimates what VACUUM would reclaim WITHOUT running it: sqlite tracks its own
    free (unused) pages in the freelist, and VACUUM's whole effect is rewriting the file
    without them -- so freelist_count/page_count is the fraction VACUUM would shrink the
    file by. Cheap: three PRAGMAs, no rewrite."""
    with board_db.closing(board_db.connect(db_path)) as conn:
        (page_count,) = conn.execute("PRAGMA page_count").fetchone()
        (freelist_count,) = conn.execute("PRAGMA freelist_count").fetchone()
        (page_size,) = conn.execute("PRAGMA page_size").fetchone()
    reclaim_pct = (freelist_count / page_count * 100.0) if page_count else 0.0
    return {
        "page_count": page_count, "freelist_count": freelist_count, "page_size": page_size,
        "estimated_reclaim_bytes": freelist_count * page_size,
        "estimated_reclaim_pct": round(reclaim_pct, 2),
    }


def _exclusive_lock(root: Path, owner: str, wait: float):
    """board_lock() with a real exclusive hold -- but not every deployed copy of
    web_artifact.py has the `exclusive=` kwarg (2026-12-22: VM1's own copy predates
    it, and is unconditionally exclusive already). Direct writes to the sqlite file
    itself (VACUUM, checkpoint) need every other writer drained either way, so fall
    back to the plain call where the newer signature is not there to ask for it."""
    try:
        return wa.board_lock(str(root), owner=owner, wait=wait, exclusive=True)
    except TypeError:
        return wa.board_lock(str(root), owner=owner, wait=wait)


def run(db_path: Path, root: Path, apply: bool, vacuum_margin: float, wait: float,
        skip_vacuum: bool = False,
        vacuum_min_reclaim_pct: float = DEFAULT_VACUUM_MIN_RECLAIM_PCT) -> dict:
    before = _disk_snapshot(db_path)
    result: dict = {"db": str(db_path), "apply": apply, "before": before}

    if not apply:
        payoff = _vacuum_payoff(db_path)
        result["dry_run"] = {
            "lock": _lock_status(root),
            "would_checkpoint_wal_bytes": before["wal_bytes"],
            "vacuum_margin": vacuum_margin,
            "vacuum_payoff": payoff,
            "vacuum_min_reclaim_pct": vacuum_min_reclaim_pct,
            "would_vacuum_if_run_now": (
                _vacuum_fits(before, vacuum_margin)
                and payoff["estimated_reclaim_pct"] >= vacuum_min_reclaim_pct),
            "note": "no lock taken, nothing touched",
        }
        return result

    owner = f"board_db_maintenance_{int(time.time())}"
    try:
        lock_cm = _exclusive_lock(root, owner, wait)
        with lock_cm:
            t_lock_start = time.time()
            with board_db.closing(board_db.connect(db_path)) as conn:
                busy, log, checkpointed = conn.execute(
                    "PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
            result["checkpoint"] = {"busy": busy, "log": log, "checkpointed": checkpointed}

            after_checkpoint = _disk_snapshot(db_path)
            result["after_checkpoint"] = after_checkpoint

            fits_margin = _vacuum_fits(after_checkpoint, vacuum_margin)
            payoff = _vacuum_payoff(db_path)
            result["vacuum_payoff"] = payoff
            worth_it = payoff["estimated_reclaim_pct"] >= vacuum_min_reclaim_pct
            eligible = fits_margin and worth_it
            result["vacuum_eligible"] = eligible
            if skip_vacuum:
                result["vacuum_skipped"] = "skip_vacuum requested"
            elif eligible:
                t0 = time.time()
                try:
                    with board_db.closing(board_db.connect(db_path)) as conn:
                        conn.execute("VACUUM")
                    result["vacuum_seconds"] = round(time.time() - t0, 1)
                    # VACUUM in WAL mode writes its whole rebuilt copy through the WAL, not
                    # the main file directly -- measured on VM3 (8.6GB db): a 996s VACUUM
                    # left an 8.3GB -wal file sitting on disk, un-truncated, because nothing
                    # had re-checkpointed since. Without this, the run's own "after" disk
                    # snapshot (and the freed space it was supposed to report) is wrong, and
                    # that WAL sits there, exposed to a crash, until some LATER process
                    # happens to checkpoint it.
                    with board_db.closing(board_db.connect(db_path)) as conn:
                        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
                except sqlite3.OperationalError as e:
                    # A reader (e.g. a dashboard process) with its own open connection can
                    # make VACUUM's exclusive sqlite-level lock time out even though the
                    # board lock excludes every other WRITER; report rather than crash.
                    result["vacuum_failed"] = str(e)
            elif not fits_margin:
                result["vacuum_skipped"] = (
                    f"free {after_checkpoint['free_bytes']:,} < "
                    f"{vacuum_margin:g}x db {after_checkpoint['db_bytes']:,}")
            else:
                result["vacuum_skipped"] = (
                    f"estimated reclaim {payoff['estimated_reclaim_pct']:g}% < "
                    f"{vacuum_min_reclaim_pct:g}% minimum -- not worth the exclusive hold")
            result["lock_held_seconds"] = round(time.time() - t_lock_start, 1)
    except wa.BoardLockBusy as e:
        result["skipped"] = "lock busy"
        result["detail"] = str(e)
        return result

    result["after"] = _disk_snapshot(db_path)
    return result


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--apply", action="store_true",
                    help="actually run (default: dry run, reports only, takes no lock)")
    ap.add_argument("--vacuum-margin", type=float, default=DEFAULT_VACUUM_MARGIN,
                    help=f"only VACUUM when free disk is at least this many times the "
                         f"database file's size (default {DEFAULT_VACUUM_MARGIN:g})")
    ap.add_argument("--wait", type=float, default=DEFAULT_WAIT_S,
                    help=f"seconds to wait for the exclusive lock to drain before skipping "
                         f"this run cleanly rather than queueing (default {DEFAULT_WAIT_S:g})")
    ap.add_argument("--skip-vacuum", action="store_true",
                    help="still checkpoint, but never VACUUM this run even if eligible")
    ap.add_argument("--vacuum-min-reclaim-pct", type=float,
                    default=DEFAULT_VACUUM_MIN_RECLAIM_PCT,
                    help=f"only VACUUM when the estimated reclaim (from "
                         f"PRAGMA freelist_count, no rewrite needed to check) is at "
                         f"least this percent of the database "
                         f"(default {DEFAULT_VACUUM_MIN_RECLAIM_PCT:g}; 0 disables this gate)")
    a = ap.parse_args(argv)

    db_path = board_db.db_path()
    if db_path is None:
        sys.exit(f"set {board_db.ENV} to the database path first")
    if not db_path.exists():
        sys.exit(f"{db_path} does not exist")

    result = run(db_path, ROOT, a.apply, a.vacuum_margin, a.wait, a.skip_vacuum,
                 a.vacuum_min_reclaim_pct)
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
