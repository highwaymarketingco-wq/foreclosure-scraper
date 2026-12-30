#!/usr/bin/env python3
"""Clean stored raw.value_split entries that fail land_labels.sound_split.

  python scripts/fix_value_splits.py                      dry run, writes a plan
  python scripts/fix_value_splits.py --apply --plan FILE
  python scripts/fix_value_splits.py --undo FILE

A building value of 0 on a house becomes unknown; a split more than 25% off a county total is
removed. Left alone and only reported: a split that disagrees only with the row's own market_value
(not a county total), one whose halves are the county record's own, and an SC split more than three
times the county total (that total is likely an assessed value). A row is changed only while it still holds the split the plan saw.
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
from collections import Counter
from datetime import date, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from _dq_common import norm_county  # noqa: E402
from foreclosure_scraper import land_labels as L, parcel_cache  # noqa: E402

BATCH = 10_000
HELD_COUNTY = "Buncombe"


def _num(x):
    try:
        return float(x) or None
    except (TypeError, ValueError):
        return None


def ro(db) -> sqlite3.Connection:
    return sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=60)


def decide(rec: dict, cache: dict | None, layer) -> tuple[str, dict | None]:
    """(reason, new split). Reason "" means nothing to do; "left ..." means reported, not changed."""
    split = (rec.get("raw") or {}).get("value_split")
    if not split:
        return "", split
    if rec.get("county") == HELD_COUNTY:
        same = L.sound_split(split, rec, cache, (layer,)) == split
        return ("", split) if same else ("left: Buncombe held (two county value sets disagree)", split)
    new = L.sound_split(split, rec, cache, (layer,))
    if new == split:
        return "", split
    if new is not None:
        return "building 0 on a house: unknown", new
    if not split.get("land_value") and not split.get("building_value"):
        return "only a zero building: removed", None
    c = cache or {}
    total = layer or _num(c.get("market_value")) or _num(c.get("tax_value"))
    if total:
        halves = (_num(split.get("land_value")), _num(split.get("building_value")))
        own = (_num(c.get("land_value")), _num(c.get("bldg_value") or c.get("improvement_value")))
        if any(halves) and all(h is None or h == o for h, o in zip(halves, own)):
            return "left: same halves as the county's own record", split
        if rec.get("state") == "SC" and sum(h or 0 for h in halves) > 3 * total:
            return "left: county total looks like an assessed value (SC)", split
        both = sum(h or 0 for h in halves)
        mine = [*L.own_totals(rec, split.get("source")), _num(rec.get("market_value"))]
        if any(t and abs(both - t) <= L.TOTAL_TOLERANCE * t for t in mine):
            return "left: agrees with its own record's total or the row's market_value", split
        return "over 25% off a county total: removed", None
    return "left: disagrees only with the row's market_value", split


def build(a) -> int:
    data = Path(a.data_dir)
    parcel_cache.CACHE_DIR = data / "parcel_cache"
    layers = L.layer_totals(data / "parcel_points.jsonl")
    out = Path(a.plan or data / f"value_split_fix_plan_{date.today().isoformat()}.jsonl")
    counts: Counter = Counter()
    con = ro(a.db)
    with open(out, "w") as fh:
        for lid, key, doc in con.execute(
                "select id,dedupe_key,doc from listings where instr(doc,'\"value_split\"')>0"):
            rec = json.loads(doc)
            pid, county = rec.get("parcel_id"), rec.get("county")
            cache = layer = None
            if pid and county:
                try:
                    cache = parcel_cache.lookup(county, pid, rec.get("state"))
                except (ValueError, sqlite3.Error):
                    pass
                layer = layers.get((rec.get("state"), norm_county(county), parcel_cache._norm_id(pid)))
            reason, new = decide(rec, cache, layer)
            if not reason:
                continue
            counts[reason] += 1
            if new is None and L.value_split(rec, cache, (layer,)) is not None:
                counts["  of the removed: another source would fill a passing split"] += 1
            if L.hot_warm(rec.get("raw") or {}):
                counts[reason + " [HOT/WARM]"] += 1
            if not reason.startswith("left"):
                fh.write(json.dumps({"id": lid, "key": key, "why": reason,
                                     "old": rec["raw"]["value_split"], "new": new}) + "\n")
    for k, v in sorted(counts.items()):
        print(f"{v:>9,}  {k}")
    print("dry run; plan:", out)
    return 0


def plan_batches(path):
    batch = []
    with open(path) as fh:
        for line in fh:
            batch.append(json.loads(line))
            if len(batch) >= BATCH:
                yield batch
                batch = []
    if batch:
        yield batch


def write(a) -> int:
    """Apply a plan, or with --undo put back what an apply replaced. Each batch is read, checked
    and written inside one database write transaction."""
    from foreclosure_scraper import board_db
    undoing = bool(a.undo)
    if not undoing and not a.plan:
        raise SystemExit("--apply needs --plan FILE (run the dry run first)")
    if not board_db.routes(ROOT / "docs"):
        raise SystemExit("this checkout is not database-routed; set BOARD_DB")
    total: Counter = Counter()
    log = None
    if not undoing:
        (ROOT / "data" / "undo").mkdir(parents=True, exist_ok=True)
        log = ROOT / "data" / "undo" / f"value_split_fix_{datetime.now():%Y%m%dT%H%M%S%f}.jsonl"
    u = open(log, "x") if log else None
    for batch in plan_batches(a.undo or a.plan):
        done: list = []

        def plan(conn, shared, batch=batch):
            changes = {}
            done.clear()
            for e in batch:
                r = conn.execute("select dedupe_key,doc,shared_refs from listings where id=?",
                                 (e["id"],)).fetchone()
                if not r or r[0] != e["key"]:
                    total["skipped: row gone or key changed"] += 1
                    continue
                rec = shared.inflate(json.loads(r[1]), r[2])
                raw = rec.get("raw") or {}
                expect, put = (e["new"], e["old"]) if undoing else (e["old"], e["new"])
                if raw.get("value_split") != expect:
                    total["skipped: value changed"] += 1
                    continue
                if put is None:
                    raw.pop("value_split", None)
                else:
                    raw["value_split"] = put
                changes[e["id"]] = rec
                done.append(e)
            return changes

        def keep(_changes):
            if u:
                u.writelines(json.dumps(e) + "\n" for e in done)
                u.flush()
                os.fsync(u.fileno())

        total["applied"] += board_db.transform_rows(plan, before_commit=keep)
    if u:
        u.close()
    print(dict(total))
    if log:
        print("undo file:", log)
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--plan", help="plan file to write (dry run) or apply")
    ap.add_argument("--undo", metavar="FILE")
    ap.add_argument("--db", default=str(ROOT / "board.db"), help="board to read (dry run only)")
    ap.add_argument("--data-dir", default=str(ROOT / "data"))
    a = ap.parse_args()
    return write(a) if a.apply or a.undo else build(a)


if __name__ == "__main__":
    raise SystemExit(main())
