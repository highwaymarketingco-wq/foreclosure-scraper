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
import score_board_streaming as sbs  # noqa: E402


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("undo")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--as-of", default="")
    args = ap.parse_args(argv)
    today = date.fromisoformat(args.as_of) if args.as_of else date.today()
    conn = board_db.connect()
    shared = board_db._Shared(conn)
    groups, key_of, per_key, suspicious = sbs.plan(conn)
    group_of = {lid: g for g in groups for lid in g}
    id_of = {k: lid for lid, k in key_of.items() if per_key[k] == 1}
    c: Counter = Counter()
    patches = {}
    ids_of = {}
    for lid_, k_ in key_of.items():
        if per_key[k_] > 1:
            ids_of.setdefault(k_, []).append(lid_)
    by_key = {}
    for line in open(args.undo):
        u = json.loads(line)
        by_key.setdefault(u["key"], []).append((u.get("raw") or {}).get("distress_stack"))
        c["rows in the undo file"] += 1

    def reason(lid, old):
        recs = dict(sbs.read_batch(conn, shared, group_of[lid]))
        raw = recs[lid].get("raw") or {}
        now = raw.get("distress_stack")
        why = sbs.held_reason(old, now, raw.get("verification"), today)
        if not why and isinstance(now, dict) and now.get("tier") in ("WARM", "HOT") \
                and "incarceration" in (now.get("signals") or []):
            order = list(group_of[lid])
            lis = [sbs.hydrate(recs[x]) for x in order]
            if all(lis):
                stored = [((recs[x].get("raw") or {}).get("distress_stack") or {}).get("tier") if x != lid
                          else ((old or {}).get("tier") if isinstance(old, dict) else None) for x in order]
                if order.index(lid) in sbs.name_only_dependent(lis, stored, today, suspicious):
                    why = sbs.NAME_ONLY_HOLD
        if not why and isinstance(now, dict) and now.get("tier") == "HOT" and (old or {}).get("tier") != "HOT":
            for x in group_of[lid]:                    # judged per parcel, as in the pass
                li = sbs.hydrate(recs[x])
                blocks = sbs.hot_block_reasons(li, (recs[x].get("raw") or {}).get("distress_stack"), today) if li is not None else []
                if blocks:
                    why = sbs.HOT_HOLD + blocks[0]
                    break
        return why, now

    for key, olds in by_key.items():
        lids = [id_of[key]] if key in id_of else ids_of.get(key, [])
        if not lids:
            continue
        if len(lids) > 1 and not (len(olds) == len(lids) and all(o == olds[0] for o in olds)):
            # these rows cannot each get their own stored score back through a write by key
            n = sum(1 for o in olds if any(reason(lid, o)[0] for lid in lids))    # one stored score per row
            real = [o for o in olds if isinstance(o, dict)]
            if n and len(olds) == len(lids) and real and all(o == real[0] for o in real) and real[0].get("tier") != "HOT":
                # Every row that had a score had the same one, and it was not HOT: the key goes
                # back to it. A sibling that had no score gets the parcel's stored score too
                # (the scorer gives every row of a parcel one score anyway).
                c["to restore: rows sharing a key, back to the one stored score their parcel had"] += len(lids)
                c["  of those, rows that had no stored score and take their sibling's"] += len(olds) - len(real)
                patches[key] = {"raw": {"distress_stack": real[0]}}
            elif n:
                c["CANNOT restore (rows share a key and had different stored scores): rows with a hold reason"] += n
                c["  of those, on a key where one row was already HOT in the stored scores"] += n * any(
                    isinstance(o, dict) and o.get("tier") == "HOT" for o in olds)
            continue
        got = [reason(lid, olds[0]) for lid in lids]
        if not all(w for w, _ in got):
            if len(lids) > 1 and any(w for w, _ in got):
                c["skipped: rows sharing a key, only some of them to restore"] += len(lids)
            continue
        old = olds[0]
        for why, now in got:
            c["to restore: " + why] += 1
            c[f"to restore | tier now {(now or {}).get('tier')} -> back to {(old or {}).get('tier') if isinstance(old, dict) else None}"] += 1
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
