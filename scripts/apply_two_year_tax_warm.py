#!/usr/bin/env python3
"""Owner decision 2026-12-24 ("D"): write the approval stamp raw['tax_two_year_warm'] on a checked
list of row ids, so distress_score's two-year tax floor applies to them (and to no other row).

  --stamp IDS.json [--apply]      this board: the stamp, by row id, undo first. Scoring is a
                                  separate step (scripts/score_board_streaming.py over those rows).
  --exclude REASONS.json [--apply]  the rows the list check removed ({id: reason}): the mark
                                  raw['tax_two_year_excluded'], by row id, undo first. Such a row
                                  never takes the floor, not even through its parcel's shared tier.
  --export IDS.json OUT.jsonl     after scoring here: each row's key, stamp and stored stack
  --import IN.jsonl [--apply]     another machine whose scorer does not have the rule: the stamp
                                  and the exported stack, by row id, undo first. A scoring pass on
                                  that machine would drop the tier again.
  --undo UNDO.jsonl [--apply]     put back what --stamp or --import replaced

IDS.json for --export may hold more ids than were stamped (other rows on the same parcels, which
share the parcel's tier): a row without the stamp exports its stack only.
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from collections import Counter
from datetime import date
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))

from foreclosure_scraper import board_db  # noqa: E402
from foreclosure_scraper.board_db import DELETE_RAW_FIELD  # noqa: E402

STAMP = "tax_two_year_warm"
EXCLUDED = "tax_two_year_excluded"
STACK = "distress_stack"


def rows(ro, ids):
    for i in ids:
        r = ro.execute("select dedupe_key, doc from listings where id=?", (i,)).fetchone()
        yield i, (r[0] if r else None), (json.loads(r[1]) if r else None)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--stamp", default="")
    ap.add_argument("--exclude", default="")
    ap.add_argument("--export", nargs=2, default=None, metavar=("IDS", "OUT"))
    ap.add_argument("--import", dest="imp", default="")
    ap.add_argument("--undo", default="")
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args(argv)
    today = date.today().isoformat()
    ro = sqlite3.connect(f"file:{board_db.db_path()}?mode=ro", uri=True)
    plan, undo, n = {}, [], Counter()

    if args.export:
        ids = json.load(open(args.export[0]))
        with open(args.export[1], "w") as fh:
            for i, key, d in rows(ro, ids):
                raw = (d or {}).get("raw") or {}
                if d is None or not isinstance(raw.get(STACK), dict):
                    n["no row or no stack"] += 1
                    continue
                what = "stamped" if STAMP in raw else ("removed at list check" if EXCLUDED in raw else "parcel-mate")
                n[f"exported, tier {raw[STACK].get('tier')}, {what}"] += 1
                fh.write(json.dumps({"id": i, "key": key, STAMP: raw.get(STAMP), EXCLUDED: raw.get(EXCLUDED),
                                     STACK: raw[STACK]}, default=str) + "\n")
        print(dict(n))
        return 0

    if args.stamp:
        kind = "stamp"
        for i, key, d in rows(ro, json.load(open(args.stamp))):
            raw = (d or {}).get("raw") or {}
            if d is None:
                n["row not on this board"] += 1
            elif isinstance(raw.get(STAMP), dict):
                n["already stamped"] += 1
            else:
                if isinstance(raw.get(EXCLUDED), dict):
                    n["REFUSED: row was removed at the list check"] += 1
                    continue
                plan[i] = {"_expect_key": key, "raw": {STAMP: {"approved": today, "decision": "owner 2026-12-24 (D)"}}}
                undo.append({"id": i, "key": key, "before": {}, "after": plan[i]["raw"]})
                n["to stamp"] += 1
    elif args.exclude:
        kind = "exclude"
        why = {int(k): v for k, v in json.load(open(args.exclude)).items()}
        for i, key, d in rows(ro, sorted(why)):
            raw = (d or {}).get("raw") or {}
            if d is None:
                n["row not on this board"] += 1
            elif isinstance(raw.get(STAMP), dict):
                n["REFUSED: row carries the approval stamp"] += 1
            elif isinstance(raw.get(EXCLUDED), dict):
                n["already marked"] += 1
            else:
                plan[i] = {"_expect_key": key, "raw": {EXCLUDED: {"reason": why[i], "at": today,
                                                                  "decision": "list check 2026-12-24 (D)"}}}
                undo.append({"id": i, "key": key, "before": {}, "after": plan[i]["raw"]})
                n[f"to mark: {why[i]}"] += 1
    elif args.imp:
        kind = "import"
        for line in open(args.imp):
            u = json.loads(line)
            r = ro.execute("select dedupe_key, doc from listings where id=?", (u["id"],)).fetchone()
            if not r or r[0] != u["key"]:
                n["left: " + ("row not on this board" if not r else "its key differs here")] += 1
                continue
            raw = json.loads(r[1]).get("raw") or {}
            new = {STACK: u[STACK]}
            if u.get(EXCLUDED) and "tier_floor_withheld" not in u[STACK]:
                new = {}            # a removed row that was not rescored: its mark only, its stack stays
            rank = {"COLD": 0, "WARM": 1, "HOT": 2}
            was = (raw.get(STACK) or {}).get("tier")
            if STACK in new and rank.get(was, 0) > rank.get(new[STACK].get("tier"), 0):
                # this board already shows the row higher, for reasons of its own: the import
                # is there to carry the floor over, not to lower anything
                new = {}
                n[f"tier kept: this board has {was}, exported {u[STACK].get('tier')}"] += 1
            for k in (STAMP, EXCLUDED):
                if u.get(k):
                    new[k] = u[k]
            new = {k: v for k, v in new.items() if raw.get(k) != v}
            if not new:
                n["already as exported"] += 1
                continue
            plan[u["id"]] = {"_expect_key": u["key"], "raw": new}
            undo.append({"id": u["id"], "key": u["key"], "before": {k: raw[k] for k in new if k in raw},
                         "after": new})
            n[f"to write: tier {(raw.get(STACK) or {}).get('tier') or '-'} -> "
              f"{new[STACK].get('tier') if STACK in new else 'unchanged (mark only)'}"] += 1
    elif args.undo:
        kind = "undo"
        for line in open(args.undo):
            u = json.loads(line)
            r = ro.execute("select dedupe_key, doc from listings where id=?", (u["id"],)).fetchone()
            raw = (json.loads(r[1]).get("raw") or {}) if r else {}
            keys = list(u.get("after") or {STAMP: 1})
            if not r or r[0] != u["key"] or any(k in u.get("after", {}) and raw.get(k) != u["after"][k] for k in keys):
                n["left: row gone, re-keyed or changed since"] += 1
                continue
            plan[u["id"]] = {"_expect_key": u["key"],
                             "raw": {k: (u["before"][k] if k in u["before"] else DELETE_RAW_FIELD) for k in keys}}
            n["put back"] += 1
    else:
        ap.error("one of --stamp, --exclude, --export, --import, --undo")

    print(("APPLY" if args.apply else "DRY RUN"), kind, "| rows to write", len(plan))
    for k, v in sorted(n.items(), key=lambda x: -x[1]):
        print(f"  {v:6d}  {k}")
    if not args.apply or not plan:
        return 0
    from foreclosure_scraper.web_artifact import patch_rows_by_id
    if kind != "undo":
        up = REPO / "data" / "undo" / f"tax_two_year_warm_{kind}_undo_{today}_{len(plan)}.jsonl"
        if up.exists():
            print("REFUSED: undo file exists:", up)
            return 2
        up.parent.mkdir(parents=True, exist_ok=True)
        with open(up, "w") as fh:
            for u in undo:
                fh.write(json.dumps(u, default=str) + "\n")
        print("undo written:", up, "| lines", len(undo))
    res = patch_rows_by_id(plan, {STAMP: f"{len(plan)} ids ({kind})"}, docs_dir=REPO / "docs")
    print("patched:", {k: res.get(k) for k in ("applied", "stale", "not_found")})
    conn = board_db.connect()
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    conn.close()
    ro2 = sqlite3.connect(f"file:{board_db.db_path()}?mode=ro", uri=True)
    v = Counter()
    for i, p in plan.items():
        raw = json.loads(ro2.execute("select doc from listings where id=?", (i,)).fetchone()[0]).get("raw") or {}
        ok = all((k not in raw) if val is DELETE_RAW_FIELD else (raw.get(k) == val) for k, val in p["raw"].items())
        v["stored as planned" if ok else "DIFFERENT"] += 1
    print("read back:", dict(v))
    return 0 if not v.get("DIFFERENT") else 3


if __name__ == "__main__":
    raise SystemExit(main())
