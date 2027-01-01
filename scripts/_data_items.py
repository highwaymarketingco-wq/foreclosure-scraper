"""Shared dry-run / apply / undo plumbing for the 2026-12-28 data items.

A plan is {row id: {"key": dedupe_key read now, "set": {identity field: value}, "raw": {...}}}.
Default is a dry run (board.db opened mode=ro). --apply takes the board lock, writes the undo file
first (refuses to overwrite one), then writes by row id. --undo FILE reverses an apply."""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
from foreclosure_scraper import board_db  # noqa: E402
from foreclosure_scraper.models import _normalize_parcel  # noqa: E402


def ro():
    return sqlite3.connect(f"file:{ROOT / 'board.db'}?mode=ro", uri=True, timeout=60)


def parcel_key(state, county, pid):
    return f"parcel:{state or ''}:{(county or '').strip().lower()}:{_normalize_parcel(pid)}"


def collisions(con, plan):
    """Ids in `plan` whose new parcel key another row (or an earlier plan entry) already holds."""
    out, claimed = set(), set()
    for lid, p in plan.items():
        if "parcel_id" not in p["set"]:
            continue
        r = con.execute("select state,county,dedupe_key from listings where id=?", (lid,)).fetchone()
        new = parcel_key(r[0], r[1], p["set"]["parcel_id"])
        if new == r[2]:
            continue
        if new in claimed or con.execute("select 1 from listings where dedupe_key=? and id<>? limit 1",
                                         (new, lid)).fetchone():
            out.add(lid)
        claimed.add(new)
    return out


def report(counts: Counter):
    for k, v in sorted(counts.items(), key=str):
        print(f"{v:>8,}  {k}")


def apply_identity(plan, undo_path, note):
    from foreclosure_scraper.web_artifact import board_lock, rekey_rows_by_id
    with board_lock(str(ROOT), owner=note, wait=2400, poll=10, exclusive=True), open(undo_path, "x") as u:
        con = ro()
        changes = {}
        for lid, p in plan.items():
            r = con.execute("select dedupe_key,parcel_id from listings where id=?", (lid,)).fetchone()
            if not r or r[0] != p["key"]:
                continue
            u.write(json.dumps({"id": lid, "new": p["set"]["parcel_id"], "old": r[1],
                                "raw_added": sorted(p.get("raw") or {})}) + "\n")
            changes[lid] = {"_expect_key": p["key"], **p["set"], "raw": p.get("raw") or {}}
        u.flush()
        res = rekey_rows_by_id(changes, {"notes": note}, str(ROOT / "docs"), allow_same_key=True)
    print({k: v for k, v in res.items() if k != "collision_ids"})


def undo_identity(undo_path, note):
    from foreclosure_scraper.web_artifact import board_lock, rekey_rows_by_id
    with board_lock(str(ROOT), owner=note + "_undo", wait=2400, poll=10, exclusive=True):
        con = ro()
        changes = {}
        for line in open(undo_path):
            e = json.loads(line)
            r = con.execute("select dedupe_key,parcel_id from listings where id=?", (e["id"],)).fetchone()
            if not r or r[1] != e["new"]:
                continue        # never applied, or changed since
            changes[e["id"]] = {"_expect_key": r[0], "parcel_id": e["old"],
                                "raw": {k: board_db.DELETE_RAW_FIELD for k in e["raw_added"]}}
        res = rekey_rows_by_id(changes, {"notes": note + " undo"}, str(ROOT / "docs"), allow_same_key=True)
    print({k: v for k, v in res.items() if k != "collision_ids"})


def cli(name, build, *, extra=None, apply=apply_identity, undo=undo_identity):
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--undo", metavar="FILE")
    ap.add_argument("--plan-out", default=str(ROOT / "data" / f"{name}_plan_2026-12-28.json"))
    if extra:
        extra(ap)
    a = ap.parse_args()
    if a.undo:
        return undo(a.undo, name)
    plan, counts = build(a)
    report(counts)
    print(f"{len(plan):,} rows would be written")
    Path(a.plan_out).write_text(json.dumps(plan))
    if a.apply:
        path = ROOT / "data" / "undo" / f"{name}_{datetime.now():%Y%m%dT%H%M%S}.jsonl"
        apply(plan, path, name)
        print("undo file:", path)
    else:
        print("dry run: board not written; plan in", a.plan_out)
