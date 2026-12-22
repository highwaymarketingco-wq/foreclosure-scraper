#!/usr/bin/env python3
"""Put back the stored score on rows the first whole-board scoring run (before the two "held"
rules existed) should not have replaced: see score_board_streaming.held_reason.

Reads that run's undo file. For each row whose key is unique on the board, compares the score
it had before with the score it has now; where held_reason applies, patches the old score back
(the verdict list the run attached is kept). Dry run unless --apply.

    python scripts/score_pass_restore_held.py data/undo/score_board_streaming_<stamp>.jsonl [--apply]
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from datetime import date
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))
sys.path.insert(0, str(REPO / "scripts"))

from foreclosure_scraper import board_db  # noqa: E402
from foreclosure_scraper.web_artifact import board_lock, patch_existing_rows  # noqa: E402
from score_board_streaming import held_reason  # noqa: E402


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("undo")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--as-of", default="")
    args = ap.parse_args(argv)
    today = date.fromisoformat(args.as_of) if args.as_of else date.today()
    conn = board_db.connect()
    c: Counter = Counter()
    patches = {}
    for line in open(args.undo):
        u = json.loads(line)
        key, old = u["key"], (u.get("raw") or {}).get("distress_stack")
        c["rows in the undo file"] += 1
        rows = conn.execute("SELECT doc FROM listings WHERE dedupe_key=?", (key,)).fetchall()
        if len(rows) != 1:
            c["skipped: key not unique on the board"] += 1
            continue
        raw = json.loads(rows[0][0]).get("raw") or {}
        now = raw.get("distress_stack")
        why = held_reason(old, now, raw.get("verification"), today)
        if not why:
            continue
        c["to restore: " + why] += 1
        c[f"to restore | tier now {(now or {}).get('tier')} -> back to {(old or {}).get('tier')}"] += 1
        patches[key] = {"raw": {"distress_stack": old}}
    for k in sorted(c):
        print(f"  {k}: {c[k]:,}")
    if not args.apply:
        print("DRY RUN: nothing written.")
        return 0
    keys = list(patches)
    done = 0
    for i in range(0, len(keys), 5000):
        with board_lock(REPO, owner="score_pass_restore_held", wait=1800, poll=10):
            res = patch_existing_rows({k: patches[k] for k in keys[i:i + 5000]},
                                      {"score_pass_restore_held": "restore"}, docs_dir=REPO / "docs")
        done += int(res.get("applied") or 0)
    print(f"restored: {done:,} rows")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
