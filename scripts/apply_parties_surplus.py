#!/usr/bin/env python3
"""Write raw['parties'] and raw['surplus'] (both internal) from strings already on the board.

Dry run by default (board.db opened mode=ro, streamed). --apply writes by row id under the board
lock, in batches, with an undo file written first. --undo FILE reverses it (dry run without --apply).
BOARD_DB overrides the database path.
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
from foreclosure_scraper import board_db  # noqa: E402
from foreclosure_scraper.parties import parties_block, surplus_block  # noqa: E402

KEYS = ("parties", "surplus")
BATCH = 5000


def _db() -> Path:
    return Path(os.environ.get("BOARD_DB") or ROOT / "board.db")


def plan_rows(counts: Counter):
    """(id, dedupe_key, {key: new block}, {key: old block or None}) for rows that would change."""
    con = sqlite3.connect(f"file:{_db()}?mode=ro", uri=True, timeout=60)
    last = 0
    while True:
        rows = con.execute("select id,dedupe_key,doc from listings where id>? order by id limit 2000",
                           (last,)).fetchall()
        if not rows:
            return
        for lid, key, doc in rows:
            rec = json.loads(doc)
            raw = rec.get("raw") if isinstance(rec.get("raw"), dict) else {}
            new, old = {}, {}
            for name, block in (("parties", parties_block(rec)), ("surplus", surplus_block(rec))):
                if block is None:
                    continue
                counts[f"{name}: rows with a block"] += 1
                if name == "parties":
                    counts[f"parties: basis {block['basis']}"] += 1
                    n = len(block["defendant"])
                    counts[f"parties: defendants per row {'3+' if n > 2 else n}"] += 1
                else:
                    counts["surplus: amount published"] += block["computed_surplus"] != "not published"
                have = raw.get(name)
                if have and {k: v for k, v in have.items() if k != "as_of"} == \
                        {k: v for k, v in block.items() if k != "as_of"}:
                    counts[f"{name}: already current"] += 1
                    continue
                new[name], old[name] = block, have
            if new:
                yield lid, key, new, old
        last = rows[-1][0]


def _write(batch: dict, note: str, counts: Counter):
    res = board_db.patch_rows_by_id(batch, {"notes": note})
    for k in ("applied", "stale", "not_found"):
        counts[f"write: {k}"] += res.get(k, 0)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--undo", metavar="FILE")
    a = ap.parse_args(argv)
    counts: Counter = Counter()
    if a.apply and _db().resolve() != (ROOT / "board.db").resolve():
        # an older checkout's export does not know these blocks are internal and would publish them
        ap.error("--apply only from the checkout that holds board.db (after this code is merged there)")
    if a.apply:
        os.environ.setdefault("BOARD_DB", str(_db()))
        from foreclosure_scraper.web_artifact import board_lock
    if a.undo:
        entries = [json.loads(line) for line in open(a.undo)]
        print(f"{len(entries):,} rows in the undo file")
        if a.apply:
            with board_lock(str(ROOT), owner="parties_surplus_undo", wait=2400, poll=10, exclusive=True):
                for i in range(0, len(entries), BATCH):
                    _write({e["id"]: {"_expect_key": e["key"], "raw": {
                        k: board_db.DELETE_RAW_FIELD if v is None else v for k, v in e["old"].items()}}
                        for e in entries[i:i + BATCH]}, "parties_surplus undo", counts)
            print(dict(counts))
        return 0
    if not a.apply:
        total = sum(1 for _ in plan_rows(counts))
    else:
        path = ROOT / "data" / "undo" / f"parties_surplus_{datetime.now():%Y%m%dT%H%M%S}.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        total, batch = 0, {}
        with board_lock(str(ROOT), owner="parties_surplus", wait=2400, poll=10, exclusive=True), open(path, "x") as undo:
            for lid, key, new, old in plan_rows(counts):
                undo.write(json.dumps({"id": lid, "key": key, "old": old}) + "\n")
                batch[lid] = {"_expect_key": key, "raw": new}
                total += 1
                if len(batch) >= BATCH:
                    undo.flush()
                    _write(batch, "parties_surplus", counts)
                    batch = {}
            undo.flush()
            if batch:
                _write(batch, "parties_surplus", counts)
        print("undo file:", path)
    for k, v in sorted(counts.items()):
        print(f"{v:>10,}  {k}")
    print(f"{total:,} rows {'written' if a.apply else 'would be written (dry run)'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
