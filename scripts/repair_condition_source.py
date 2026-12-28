#!/usr/bin/env python3
"""R41: remove property-condition values nobody observed (database board only).

  (no flag)          dry run: board opened read-only, streamed; prints counts, writes nothing
  --apply            write, by row id, undo lines on disk before each batch
  --undo FILE [--apply]   put back what --apply replaced (rows changed since are left alone)

For every row carrying raw['condition_tier'] / ['condition_source'], the value is re-derived
from the evidence on the row (condition_evidence.observed_condition): a HIGH/MEDIUM photo
grade, a distressed assessor condition, or wording about the structure in the listing text.
  evidence found   -> that tier, with its source
  no evidence      -> both keys removed (unknown)
Nested comparable-sale copies (raw['foreclosure_sold_comps']) that carry a tier with no
source have it set to null. --apply also writes the ids of changed rows that hold a
calc or strategy_fit, for scripts/recompute_valuation_streaming.py --ids-file.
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
from foreclosure_scraper.condition_evidence import observed_condition  # noqa: E402

KEYS = ("condition_tier", "condition_source")
NESTED = "foreclosure_sold_comps"


def _clean_nested(payload):
    """(payload with unsourced tiers nulled, number nulled)."""
    n = 0

    def walk(x):
        nonlocal n
        if isinstance(x, list):
            return [walk(i) for i in x]
        if isinstance(x, dict):
            d = {k: walk(v) for k, v in x.items()}
            if d.get("condition_tier") and not d.get("condition_source"):
                d["condition_tier"] = None
                n += 1
            return d
        return x

    return walk(payload), n


def plan_row(doc: dict) -> tuple[dict, list[str]]:
    """(raw patch, what it does) for one stored row; ({}, []) when nothing to change."""
    raw = doc.get("raw")
    if not isinstance(raw, dict):
        return {}, []
    patch: dict = {}
    what: list[str] = []
    cur = tuple(raw.get(k) for k in KEYS)
    if any(cur):
        new = observed_condition(doc.get("description"), raw)
        if new != cur:
            for k, old, val in zip(KEYS, cur, new):
                if val != old:
                    patch[k] = DELETE_RAW_FIELD if val is None else val
            had = f"source={cur[1] or 'none'}"
            if new[0] is None:
                what.append(f"cleared to unknown ({had})")
            elif new[0] == cur[0]:
                what.append(f"same tier, source now {new[1]} ({had})")
            else:
                what.append(f"tier replaced by evidenced value from {new[1]} ({had})")
        else:
            what.append(f"kept, evidenced ({cur[1]})")
    if raw.get(NESTED):
        cleaned, n = _clean_nested(raw[NESTED])
        if n:
            patch[NESTED] = cleaned
            what.append("nested comp tiers nulled (rows)")
    return patch, what


def scan(db: Path, chunk: int = 2000):
    """Yield chunks of (id, dedupe_key, doc) through short read-only queries."""
    ro = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    last = 0
    while True:
        rows = ro.execute("select id, dedupe_key, doc from listings where id>? order by id limit ?",
                          (last, chunk)).fetchall()
        if not rows:
            break
        last = rows[-1][0]
        yield [(i, k, json.loads(d)) for i, k, d in rows]
    ro.close()


def _write(plan: dict, docs: Path, totals: Counter) -> None:
    from foreclosure_scraper.web_artifact import board_lock, patch_rows_by_id
    with board_lock(REPO, owner="repair_condition_source", wait=1800, poll=10):
        res = patch_rows_by_id(plan, {"repair_condition_source": f"{len(plan)} ids"}, docs_dir=docs)
    for k in ("applied", "stale", "not_found"):
        totals[k] += res.get(k, 0)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--undo", default="")
    ap.add_argument("--db", default="", help="board database (default: the configured one)")
    ap.add_argument("--docs-dir", default=str(REPO / "docs"))
    ap.add_argument("--batch", type=int, default=5000)
    ap.add_argument("--out-dir", default=str(REPO / "data" / "undo"))
    args = ap.parse_args(argv)
    db = Path(args.db) if args.db else board_db.db_path()
    if db is None or not db.exists():
        print("REFUSED: no board database (set BOARD_DB or --db)")
        return 2
    docs = Path(args.docs_dir)
    if args.apply:
        if board_db.db_path() is None or board_db.db_path().resolve() != db.resolve():
            print("REFUSED: --apply needs BOARD_DB set to the database being read")
            return 2
    if args.undo:
        return _undo(args, db, docs)

    out = Path(args.out_dir)
    stamp = f"{date.today().isoformat()}"
    undo_path = out / f"condition_source_undo_{stamp}.jsonl"
    ids_path = out / f"condition_source_changed_ids_{stamp}.txt"
    if args.apply:
        if undo_path.exists():
            print("REFUSED: undo file exists:", undo_path)
            return 2
        out.mkdir(parents=True, exist_ok=True)

    n, n_hw, totals = Counter(), Counter(), Counter()
    changed = recompute = 0
    for rows in scan(db):
        plan, undo, ids = {}, [], []
        for lid, key, doc in rows:
            patch, what = plan_row(doc)
            raw = doc.get("raw") or {}
            hw = (raw.get("distress_stack") or {}).get("tier") in ("HOT", "WARM")
            for w in what:
                n[w] += 1
                n_hw[w] += hw
            if not patch:
                continue
            changed += 1
            plan[lid] = {"_expect_key": key, "raw": patch}
            undo.append({"id": lid, "key": key,
                         "before": {k: raw[k] for k in patch if k in raw},
                         "after": {k: (None if v is DELETE_RAW_FIELD else v) for k, v in patch.items()}})
            if raw.get("calc") or raw.get("strategy_fit"):
                recompute += 1
                ids.append(lid)
        if args.apply and plan:
            with open(undo_path, "a") as fh:
                fh.writelines(json.dumps(u, default=str) + "\n" for u in undo)
            with open(ids_path, "a") as fh:
                fh.writelines(f"{i}\n" for i in ids)
            items = list(plan.items())
            for i in range(0, len(items), args.batch):
                _write(dict(items[i:i + args.batch]), docs, totals)

    print("APPLY" if args.apply else "DRY RUN", "| rows to change", changed,
          "| of which need calc recompute", recompute)
    for k, v in n.most_common():
        print(f"  {v:8d}  (HOT/WARM {n_hw[k]:6d})  {k}")
    if args.apply:
        print("written:", dict(totals), "| undo:", undo_path, "| ids:", ids_path)
        return 0 if not (totals["stale"] or totals["not_found"]) else 3
    return 0


def _undo(args, db: Path, docs: Path) -> int:
    ro = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    plan, n, totals = {}, Counter(), Counter()
    with open(args.undo) as fh:
        for line in fh:
            u = json.loads(line)
            r = ro.execute("select dedupe_key, doc from listings where id=?", (u["id"],)).fetchone()
            raw = (json.loads(r[1]).get("raw") or {}) if r else {}
            if not r or r[0] != u["key"] or any(raw.get(k) != v for k, v in u["after"].items()):
                n["left: row gone, re-keyed or changed since"] += 1
                continue
            plan[u["id"]] = {"_expect_key": u["key"],
                             "raw": {k: u["before"].get(k, DELETE_RAW_FIELD) for k in u["after"]}}
            n["put back"] += 1
            if args.apply and len(plan) >= args.batch:
                _write(plan, docs, totals)
                plan = {}
    if args.apply and plan:
        _write(plan, docs, totals)
    print("APPLY" if args.apply else "DRY RUN", "undo |", dict(n), dict(totals))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
