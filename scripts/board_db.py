"""Operate the database-backed board (src/foreclosure_scraper/board_db.py).

  BOARD_DB=~/board.db sh scripts/with_board_lock.sh board_db_setup -- \
      .venv/bin/python scripts/board_db.py setup [--docs docs] [--quick]
      The switch-over in one command: checks free disk, imports, then proves the database
      holds exactly what the files hold (row count against the manifest, then every row
      compared unless --quick) and prints the line to add to each writer's environment.
      Run it under the board lock so nothing writes the files mid-import.

  BOARD_DB=~/board.db .venv/bin/python scripts/board_db.py import [--docs docs]
      One-time (or re-sync): load the file board in docs/ into the database and bind the
      database to that docs/ directory. From then on, with BOARD_DB set, append/patch/load
      calls aimed at docs/ use the database.

  BOARD_DB=~/board.db sh scripts/with_board_lock.sh board_db_export -- \
      .venv/bin/python scripts/board_db.py export [--docs docs]
      Rewrite docs/listings_part_*.json.gz etc. from the database so the dashboard sees the
      latest rows. Writes files, so it takes the board lock like any file writer. Run it on
      a schedule (e.g. hourly), not after every patch. --if-stale MINUTES skips the export
      when the files are already current or were exported less than MINUTES ago.
      scripts/board_db_publish.sh wraps this plus a follow-on publish step for cron.

  BOARD_DB=~/board.db .venv/bin/python scripts/board_db.py status [--alert-after MINUTES]
      Row count, size, last write, what it is bound to, and how far docs/ is behind the
      database. --alert-after exits 1 with an ALERT line once the files have been behind for
      more than MINUTES, so a stalled export is loud instead of silently stale.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from foreclosure_scraper import board_db  # noqa: E402
from foreclosure_scraper import publish_internal  # noqa: E402


def _need_db() -> Path:
    p = board_db.db_path()
    if p is None:
        sys.exit(f"set {board_db.ENV} to the database path first")
    return p


def cmd_import(a) -> int:
    p = _need_db()
    docs = Path(a.docs)
    print(f"importing {docs} -> {p}", flush=True)
    try:
        stats = board_db.import_from_docs(
            docs, p, progress=lambda n, s: print(f"  {n:,} rows, {s:.0f}s", flush=True),
            drop_unplaced_internal=a.drop_unplaced_internal)
    except board_db.InternalValuesNotPlaced as e:
        sys.exit(f"FAILED: {e}")
    print(json.dumps(stats))
    return 0


# Measured on the 2026-12-08 board (1,149,430 rows): 413 MB of listings_part_*.json.gz became
# a 6.34 GB database, 15.3x. The import is one transaction, so the write-ahead log briefly
# needs about as much again as the database.
DB_BYTES_PER_GZ_BYTE = 16
IMPORT_HEADROOM = 2.1


def _gz_bytes(docs: Path) -> int:
    """Compressed size of the board and its detail sidecar (plain JSON counted at 1/8)."""
    total = 0
    parts = sorted(docs.glob("listings_part_*.json.gz"))
    if parts:
        total += sum(f.stat().st_size for f in parts)
    else:
        for name in ("listings.json.gz", "listings.json"):
            f = docs / name
            if f.exists():
                total += f.stat().st_size // (1 if name.endswith(".gz") else 8)
                break
    for name in ("listings_detail.json.gz", "listings_detail.json"):
        f = docs / name
        if f.exists():
            total += f.stat().st_size // (1 if name.endswith(".gz") else 8)
            break
    shards = docs / "detail_shards"
    if shards.is_dir():
        total += sum(f.stat().st_size for f in shards.rglob("*") if f.is_file())
    return total


def _manifest_count(docs: Path) -> int | None:
    m = docs / "board.manifest.json"
    if not m.exists():
        return None
    try:
        return int(json.loads(m.read_text()).get("count"))
    except (ValueError, TypeError, json.JSONDecodeError):
        return None


def cmd_setup(a) -> int:
    import shutil
    from foreclosure_scraper import web_artifact as wa

    p = _need_db()
    docs = Path(a.docs)
    if not docs.is_dir():
        sys.exit(f"{docs} is not a directory")
    # 1. nothing else may write the files while we copy them
    wa.require_board_lock(docs)
    # 2. never clobber a live database by accident
    if p.exists() and not a.force:
        with board_db.closing(board_db.connect(p)) as c:
            n = board_db.count(c)
        if n:
            sys.exit(f"{p} already holds {n:,} rows; pass --force to rebuild it from {docs}")
    # 3. disk
    need = int(_gz_bytes(docs) * DB_BYTES_PER_GZ_BYTE * IMPORT_HEADROOM)
    p.parent.mkdir(parents=True, exist_ok=True)
    free = shutil.disk_usage(p.parent).free
    print(f"disk: need about {need / 1e9:.1f} GB free at {p.parent}, have {free / 1e9:.1f} GB", flush=True)
    if free < need and not a.force:
        sys.exit("not enough free disk; free some up or pass --force")
    # 4. import
    print(f"importing {docs} -> {p}", flush=True)
    try:
        stats = board_db.import_from_docs(
            docs, p, progress=lambda n, s: print(f"  {n:,} rows, {s:.0f}s", flush=True),
            drop_unplaced_internal=a.drop_unplaced_internal)
    except board_db.InternalValuesNotPlaced as e:
        sys.exit(f"FAILED: {e}")
    print(json.dumps(stats), flush=True)
    # 5. prove it
    want = _manifest_count(docs)
    if want is not None and want != stats["rows"]:
        sys.exit(f"FAILED: manifest says {want:,} rows, database got {stats['rows']:,}. "
                 f"Do not set {board_db.ENV}.")
    if not a.quick:
        print("comparing every row, files vs database ...", flush=True)
        t0, n = time.time(), 0
        files = wa._iter_board_records(docs, files_only=True)
        for n, (f, d) in enumerate(zip(files, board_db.iter_records(p), strict=True), 1):
            if f != d:
                # the database may hold internal blocks the files do not carry
                for rec in (f, d):
                    publish_internal.scrub_record(rec, internal=True)
            if f != d:
                sys.exit(f"FAILED: row {n - 1} differs between files and database. "
                         f"Do not set {board_db.ENV}.")
            if n % 100000 == 0:
                print(f"  {n:,} rows match, {time.time() - t0:.0f}s", flush=True)
        print(f"all {n:,} rows match ({time.time() - t0:.0f}s)", flush=True)
    print(f"""
OK. The database is ready and bound to {docs.resolve()}.
Next:
  1. Add this to the environment of every board writer and reader on this machine
     (crontab, systemd units, launchd plists, your shell profile):
        export {board_db.ENV}={p}
  2. Restart those jobs.
  3. Schedule the dashboard export, e.g. hourly:
        {board_db.ENV}={p} sh scripts/with_board_lock.sh board_db_export -- \\
            .venv/bin/python scripts/board_db.py export --docs {docs}
Until step 1 the database is not used by anything; deleting {p} undoes all of this.""")
    return 0


def cmd_export(a) -> int:
    p = _need_db()
    docs = Path(a.docs)
    if not board_db.routes(docs):
        sys.exit(f"{p} is bound to {board_db.bound_docs()}, not {docs.resolve()}; refusing")
    if a.if_stale is not None:
        lag = board_db.files_lag()
        age = time.time() - lag["files_at"] if lag["files_at"] else None
        if lag["unexported_writes"] == 0:
            print(json.dumps({"skipped": "files already current", **lag}))
            return 0
        if age is not None and age < a.if_stale * 60:
            print(json.dumps({"skipped": f"last export {age / 60:.0f} min ago, "
                                         f"waiting for {a.if_stale:g} min", **lag}))
            return 0
    t0 = time.time()
    stats = board_db.export_to_docs(docs, force=a.force)
    print(json.dumps({**stats, "seconds": round(time.time() - t0, 1)}))
    return 0


def cmd_status(a) -> int:
    p = _need_db()
    if not p.exists():
        sys.exit(f"{p} does not exist; run import first")
    with board_db.closing(board_db.connect(p)) as c:
        meta = dict(c.execute("SELECT key, value FROM meta").fetchall())
        rows = board_db.count(c)
        last = meta.get("last_write")
        lag = board_db.files_lag(c)
        wal_path = p.with_name(p.name + "-wal")
        print(json.dumps({
            "db": str(p), "bytes": p.stat().st_size, "rows": rows,
            # 2026-12-22: nothing in the fleet check could see the WAL growing at all -- it
            # reached 4.0GB on the Mac two hours after a manual checkpoint had zeroed it, with
            # no signal anywhere until someone happened to look. Weekly-only checkpointing
            # (board_db_maintenance.py's own cron cadence) is far too rare for this write rate;
            # a light checkpoint is now piggybacked on each export cycle (see
            # unattended_board_db_export.sh / vm1_export_loop.sh), but this field is what makes
            # a stuck or growing WAL visible in between, on any host, without sshing in to stat it.
            "wal_bytes": wal_path.stat().st_size if wal_path.exists() else 0,
            "bound_docs": meta.get("docs_dir"), "imported_at": meta.get("imported_at"),
            "write_seq": int(meta.get("write_seq") or 0),
            "last_write": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(float(last)))
            if last else None,
            "unexported_writes": lag["unexported_writes"],
            "files_exported_at": _iso(lag["files_at"]),
        }, indent=2))
    if a.alert_after is not None and lag["unexported_writes"] > 0:
        behind = (time.time() - lag["files_at"]) / 60 if lag["files_at"] else float("inf")
        if behind > a.alert_after:
            print(f"ALERT: docs/ is {lag['unexported_writes']} database write(s) behind and was "
                  f"last exported {_iso(lag['files_at']) or 'never'} ({behind:.0f} min > "
                  f"{a.alert_after:g} min). Anything serving docs/ is stale: check the scheduled "
                  f"export.", file=sys.stderr)
            return 1
    return 0


def cmd_feature_sigs(a) -> int:
    """Index the source feature identity of rows stored before it existed (index only)."""
    _need_db()
    r = board_db.backfill_feature_sigs(apply=a.apply)
    for src, st in r["by_source"].items():
        print(f"{src}: rows={st['rows']} with_id={st['with_id']} missing_from_index={st['missing']}")
    print(f"inserted={r['inserted']}" if a.apply else "dry run: pass --apply to insert")
    return 0


def _iso(t) -> str | None:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t)) if t else None


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name, fn in (("setup", cmd_setup), ("import", cmd_import), ("export", cmd_export),
                     ("status", cmd_status), ("feature-sigs", cmd_feature_sigs)):
        s = sub.add_parser(name)
        if name == "feature-sigs":
            s.add_argument("--apply", action="store_true")
        if name not in ("status", "feature-sigs"):
            s.add_argument("--docs", default=str(ROOT / "docs"))
        if name == "export":
            s.add_argument("--force", action="store_true",
                           help="overwrite files that changed outside the database")
            s.add_argument("--if-stale", type=float, default=None, metavar="MINUTES",
                           help="only export when the database has writes the files lack AND "
                                "the last export is at least MINUTES old (0: whenever behind)")
        if name == "status":
            s.add_argument("--alert-after", type=float, default=None, metavar="MINUTES",
                           help="exit 1 with an ALERT line when the files have been behind the "
                                "database for more than MINUTES (for cron alerting)")
        if name == "setup":
            s.add_argument("--quick", action="store_true", help="skip the row-by-row compare")
            s.add_argument("--force", action="store_true",
                           help="rebuild an existing database / ignore the disk check")
        if name in ("setup", "import"):
            s.add_argument("--drop-unplaced-internal", action="store_true",
                           help="discard database-only values a re-import cannot match to a row")
        s.set_defaults(fn=fn)
    a = ap.parse_args(argv)
    return a.fn(a)


if __name__ == "__main__":
    raise SystemExit(main())
