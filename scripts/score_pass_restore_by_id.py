#!/usr/bin/env python3
"""Put back the stored score of rows the scoring pass promoted to HOT although their parcel
carries a hold reason, where a write by key could not separate them from a sibling row.

The pass wrote these because the hold then judged each row alone; the doubt sat on the parcel's
other row, which shared the key and had a different stored score (docs/reports/
read_records_and_credit_2026-12-22.md). web_artifact.patch_rows_by_id() writes one row by its
database id, so each promoted row can now get its own stored score back.

A row qualifies when ALL hold: it is HOT now; the pass's tier-moves file shows it moved to HOT
from another tier; its parcel group has a hold reason today (score_board_streaming.hot_block_
reasons, judged per parcel); and exactly one undo entry for its key matches the tier and score
it had before. Dry run by default; --apply writes, under the board lock.

  scripts/score_pass_restore_by_id.py --undo FILE [FILE ...] --moves FILE [FILE ...] [--apply]
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))
sys.path.insert(0, str(REPO / "scripts"))

import score_board_streaming as sbs  # noqa: E402
from foreclosure_scraper import board_db  # noqa: E402
from foreclosure_scraper.web_artifact import board_lock, patch_rows_by_id  # noqa: E402


def pick_old(olds: list, tier, score):
    """The one undo entry matching the row's earlier tier and score, else None."""
    hits = [o for o in olds if ((o or {}).get("tier") if isinstance(o, dict) else None) == tier
            and ((o or {}).get("score") if isinstance(o, dict) else None) == score]
    return hits[0] if len(hits) == 1 or (hits and all(h == hits[0] for h in hits)) else None


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--undo", nargs="+", required=True)
    ap.add_argument("--moves", nargs="+", required=True)
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args(argv)
    today = date.today()
    moved = {}                                   # id -> (from tier, old score): first move to HOT
    for f in args.moves:
        for line in open(f):
            m = json.loads(line)
            if m.get("to") == "HOT" and m.get("from") != "HOT":
                moved.setdefault(m["id"], (m.get("from"), (m.get("old") or {}).get("score")))
    olds, seen = defaultdict(list), set()
    for f in args.undo:                          # the earliest file that has a key holds its stored scores
        mine = set()
        for line in open(f):
            u = json.loads(line)
            if u["key"] in seen:
                continue
            mine.add(u["key"])
            olds[u["key"]].append((u.get("raw") or {}).get("distress_stack"))
        seen |= mine
    conn = board_db.connect()
    shared = board_db._Shared(conn)
    groups, key_of, per_key, suspicious = sbs.plan(conn)
    group_of = {lid: g for g in groups for lid in g}
    c, patches = Counter(), {}
    for lid, (was, old_score) in moved.items():
        if lid not in group_of:
            continue
        recs = dict(sbs.read_batch(conn, shared, group_of[lid]))
        now = (recs[lid].get("raw") or {}).get("distress_stack") or {}
        if now.get("tier") != "HOT":
            c["not HOT now (already put back or changed since)"] += 1
            continue
        why = None
        for x in group_of[lid]:
            li = sbs.hydrate(recs[x])
            blocks = sbs.hot_block_reasons(li, (recs[x].get("raw") or {}).get("distress_stack"), today) if li else []
            if blocks:
                why = blocks[0]
                break
        if not why:
            c["HOT, no hold reason on the parcel: left"] += 1
            continue
        old = pick_old(olds.get(key_of[lid], []), was, old_score)
        if old is None and was is not None:
            c["hold reason, but no single undo entry matches its earlier tier and score: left"] += 1
            continue
        c[f"to restore ({why}): HOT -> {was}"] += 1
        patches[lid] = {"_expect_key": key_of[lid],
                        "raw": {"distress_stack": old if old is not None else board_db.DELETE_RAW_FIELD}}
    for k in sorted(c):
        print(f"  {k}: {c[k]:,}")
    print("  row ids:", sorted(patches))
    if not args.apply:
        print("DRY RUN: nothing written.")
        return 0
    summary = {}
    with board_lock(REPO, owner="score_pass_restore_by_id", wait=1800, poll=10):
        res = patch_rows_by_id(patches, summary)
    print("written:", {k: res.get(k) for k in ("patches", "applied", "stale", "not_found", "written")})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
