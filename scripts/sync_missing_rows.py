#!/usr/bin/env python3
"""Carry board rows one machine has and another lacks, matched by identity, never by row id.

Scrapers add rows on the Mac only, and the VM sync carries patches, not rows, so a VM's board
falls behind (2026-12-24: VM1 lacked 33,519 Mac rows and its tax sweep could not see them).
Row ids are NOT the same rows on every machine, so nothing here trusts an id.

Three steps, each run on the machine whose board it reads or writes (BOARD_DB set):

  target:  sync_missing_rows.py keys target_keys.jsonl.gz
  source:  sync_missing_rows.py export target_keys.jsonl.gz rows.jsonl.gz
  target:  sync_missing_rows.py apply rows.jsonl.gz UNDO.json            (dry run)
  target:  sh scripts/with_board_lock.sh <owner> --wait 900 -- \\
               python scripts/sync_missing_rows.py apply rows.jsonl.gz UNDO.json --apply

Append only. No existing row is changed or removed, no patch export is written, no score or
tier is computed: a row arrives exactly as the source stores it. A row is NOT appended when
  - its dedupe key is already on the target (any number of rows),
  - this machine's code would key the record differently,
  - one of its property signatures matches a row already here (maybe the same row, rekeyed),
  - its source is held: the target has rows of that source under keys the source machine
    lacks, at least half as many as are missing, which is what a rekey on one side looks
    like (export works this out; --hold-source adds more).
Keys present on both machines with a different number of rows are reported, never touched.
The undo file (new id, key, source id per row) is written before the commit and never
overwritten; undo = delete those ids and their sigs rows.
"""
from __future__ import annotations

import argparse
import collections
import gzip
import json
import os
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))

from foreclosure_scraper import board_db  # noqa: E402

FORMAT = "sync-missing-rows-v1"
HOLD_MIN = 3


def dump_keys(conn, out: Path) -> dict:
    n = 0
    with gzip.open(out, "wt", encoding="utf-8") as f:
        for key, source in conn.execute("SELECT dedupe_key, source FROM listings ORDER BY id"):
            f.write(json.dumps([key, source]) + "\n")
            n += 1
    return {"rows": n}


def read_keys(path: Path) -> dict[str, collections.Counter]:
    """key -> Counter(source), for one machine's key dump. A row with no key is kept under None."""
    by: dict = collections.defaultdict(collections.Counter)
    with gzip.open(path, "rt", encoding="utf-8") as f:
        for ln in f:
            key, source = json.loads(ln)
            by[key][source or ""] += 1
    return by


def export_missing(conn, target: dict, out: Path) -> dict:
    """Write the rows of this (source) board whose key the target lacks entirely."""
    here: dict = collections.defaultdict(list)
    for lid, key, source in conn.execute("SELECT id, dedupe_key, source FROM listings ORDER BY id"):
        here[key].append((lid, source or ""))
    missing = [(lid, key) for key, rows in here.items() if key and key not in target
               for lid, _ in rows]
    missing_src = collections.Counter(s for key, rows in here.items() if key and key not in target
                                      for _, s in rows)
    only_target = collections.Counter()
    for key, srcs in target.items():
        if key not in here:
            only_target.update(srcs)
    uneven = {k: (len(rows), sum(target[k].values())) for k, rows in here.items()
              if k in target and len(rows) != sum(target[k].values())}
    # A source rekeyed on one side shows up as rows missing on the target AND about as many
    # rows only on the target. A few target-only rows are normal (rows that machine added).
    # Fewer than HOLD_MIN target-only rows is too little to call; the signature check in
    # plan() still stands between any such row and the board.
    hold = sorted(s for s, n in missing_src.items()
                  if only_target.get(s, 0) >= HOLD_MIN and only_target[s] * 2 >= n)
    stats = {"format": FORMAT, "exported_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
             "source_rows": sum(len(r) for r in here.values()),
             "target_rows": sum(sum(c.values()) for c in target.values()),
             "missing_on_target_rows": len(missing),
             "missing_on_target_keys": len({k for _, k in missing}),
             "only_on_target_rows": sum(only_target.values()),
             "uneven_keys": len(uneven),
             "uneven_extra_source_rows": sum(max(0, a - b) for a, b in uneven.values()),
             "rows_without_key": len(here.get(None, [])) + len(here.get("", [])),
             "hold_sources": hold,
             "missing_by_source": dict(missing_src.most_common()),
             "only_on_target_by_source": dict(only_target.most_common())}
    shared = board_db._Shared(conn)
    with gzip.open(out, "wt", encoding="utf-8") as f:
        f.write(json.dumps({"meta": stats}) + "\n")
        for lid, key in sorted(missing):
            doc, refs = conn.execute("SELECT doc, shared_refs FROM listings WHERE id=?",
                                     (lid,)).fetchone()
            rec = shared.inflate(json.loads(doc), refs)
            f.write(json.dumps({"source_id": lid, "key": key, "rec": rec},
                               ensure_ascii=False, default=str) + "\n")
    return stats


def read_rows(path: Path) -> tuple[dict, list[dict]]:
    with gzip.open(path, "rt", encoding="utf-8") as f:
        first = json.loads(f.readline())
        meta = first.get("meta") or {}
        if meta.get("format") != FORMAT:
            raise ValueError(f"{path}: not a {FORMAT} file")
        return meta, [json.loads(ln) for ln in f if ln.strip()]


def plan(conn, rows: list[dict], hold_sources: set[str]) -> tuple[list[dict], dict]:
    """Which rows would be appended to the board behind conn, and why the others would not."""
    why: collections.Counter = collections.Counter()
    held_src: collections.Counter = collections.Counter()
    add_src: collections.Counter = collections.Counter()
    todo = []
    for d in rows:
        rec, key = d["rec"], d["key"]
        src = str(rec.get("source") or "")
        if src in hold_sources:
            why["held_source"] += 1
            held_src[src] += 1
            continue
        if not key or board_db._light_key(rec) != key:
            why["held_key_differs_here"] += 1
            held_src[src] += 1
            continue
        if conn.execute("SELECT 1 FROM listings WHERE dedupe_key=? LIMIT 1", (key,)).fetchone():
            why["already_here_by_key"] += 1
            continue
        sigs = board_db._row_sig_hashes(rec)
        if not sigs:                    # cannot be compared with the rows here: do not guess
            why["held_no_signature"] += 1
            held_src[src] += 1
            continue
        if any(conn.execute("SELECT 1 FROM sigs WHERE sig=? LIMIT 1", (s,)).fetchone()
               for s in sigs):
            why["held_signature_matches_a_row_here"] += 1
            held_src[src] += 1
            continue
        todo.append(d)
        add_src[src] += 1
    stats = {"candidates": len(rows), "to_append": len(todo), "not_appended": dict(why),
             "held_by_source": dict(held_src.most_common()),
             "append_by_source": dict(add_src.most_common())}
    return todo, stats


def apply_rows(rows: list[dict], undo_path: Path, hold_sources: set[str], *,
               apply: bool) -> dict:
    conn = board_db.connect()
    with board_db.closing(conn):
        before = board_db.count(conn)
        if not apply:
            _, stats = plan(conn, rows, hold_sources)
            return {**stats, "rows_before": before, "written": False}
        if undo_path.exists():
            raise FileExistsError(f"{undo_path} exists; an undo file is never overwritten")
        shared = board_db._Shared(conn)
        added: list[dict] = []
        wrote_undo = False
        try:
            with board_db.write_txn(conn):      # plan and insert under one write lock
                before = board_db.count(conn)
                todo, stats = plan(conn, rows, hold_sources)
                for d in todo:
                    # _insert moves shared blocks out of the record it is given: hand it a copy
                    lid = board_db._insert(conn, json.loads(json.dumps(d["rec"])), shared)
                    added.append({"id": lid, "key": d["key"], "source_id": d["source_id"]})
                if added:
                    undo_path.parent.mkdir(parents=True, exist_ok=True)
                    with open(undo_path, "x", encoding="utf-8") as f:   # on disk before commit
                        wrote_undo = True
                        json.dump({"what": "rows appended by sync_missing_rows.py; undo = "
                                           "delete these ids and their sigs rows",
                                   "written_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                                   "rows_before": before, "appended": added}, f)
                        f.flush()
                        os.fsync(f.fileno())
                    board_db._bump(conn)
                after = board_db.count(conn)
                bad = sum(1 for a in added if (conn.execute(
                    "SELECT dedupe_key FROM listings WHERE id=?", (a["id"],)).fetchone()
                    or [None])[0] != a["key"])
                if after != before + len(added) or bad:
                    raise RuntimeError(f"re-read failed: rows {before}+{len(added)} != {after}, "
                                       f"{bad} key mismatch(es); nothing written")
        except BaseException:
            # rolled back: the ids in the undo file were never kept and may be reused by an
            # unrelated later append, so the file must not survive
            if wrote_undo:
                undo_path.unlink(missing_ok=True)
            raise
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    return {**stats, "rows_before": before, "rows_after": after, "appended": len(added),
            "written": bool(added), "undo": str(undo_path) if added else None,
            "id_range": [added[0]["id"], added[-1]["id"]] if added else None}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("keys", help="dump this board's keys")
    p.add_argument("out", type=Path)
    p = sub.add_parser("export", help="export rows this board has and the target lacks")
    p.add_argument("target_keys", type=Path)
    p.add_argument("out", type=Path)
    p = sub.add_parser("apply", help="append exported rows to this board (dry run by default)")
    p.add_argument("rows", type=Path)
    p.add_argument("undo", type=Path)
    p.add_argument("--apply", action="store_true")
    p.add_argument("--hold-source", action="append", default=[])
    a = ap.parse_args(argv)
    if not board_db.enabled():
        print("!! no board database on this machine (BOARD_DB); nothing done")
        return 1
    if a.cmd == "keys":
        conn = board_db.connect()
        with board_db.closing(conn):
            out = dump_keys(conn, a.out)
    elif a.cmd == "export":
        conn = board_db.connect()
        with board_db.closing(conn):
            out = export_missing(conn, read_keys(a.target_keys), a.out)
    else:
        meta, rows = read_rows(a.rows)
        hold = set(meta.get("hold_sources") or []) | set(a.hold_source)
        out = apply_rows(rows, a.undo, hold, apply=a.apply)
        out["hold_sources"] = sorted(hold)
        if not a.apply:
            print("DRY RUN, nothing written")
    print(json.dumps(out, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
