#!/usr/bin/env python3
"""R43: one county name per county on NC and SC rows.

    python scripts/fix_county_names.py                       # dry run (board.db opened mode=ro)
    python scripts/fix_county_names.py --holdout             # dry run + measured precision of the fill
    python scripts/fix_county_names.py --apply               # writes, undo file first
    python scripts/fix_county_names.py --undo data/undo/fix_county_names_<stamp>.jsonl

"X County" and miscased names become the canonical name. Blank and "Statewide" rows are filled
from the row's own parcel id, ZIP or city (scripts/backfill_missing_county.py, only when
unambiguous; raw.county_backfill says which). The rest get county None and raw.county_unknown.
Written by row id through rekey_rows_by_id, which refuses a key another row already holds.
--root reads another checkout's board and caches, for a dry run from a worktree only."""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
REPO = SCRIPTS.parent
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(REPO / "src"))

import backfill_missing_county as bmc  # noqa: E402
from foreclosure_scraper import board_db  # noqa: E402
from foreclosure_scraper.county_name import board_county  # noqa: E402
from foreclosure_scraper.models import Listing  # noqa: E402

NAME = "fix_county_names"
KEY_FIELDS = ("state", "county", "parcel_id", "street_address", "zip_code", "case_number", "source_url")


def key_of(row: dict) -> str:
    return Listing.model_construct(**{k: row.get(k) for k in KEY_FIELDS}).dedupe_key()


def build(con, evidence, holdout: bool = False):
    """(plan {id: entry}, counts). entry: key, old, new, raw (keys to set), old_raw."""
    cands, hold, counts, n_h = [], [], Counter(), 0
    cols = ",".join(f"json_extract(doc,'$.{k}')" for k in ("zip_code", "city", "parcel_id"))
    for lid, state, county, source, z, city, pid in con.execute(
            f"select id,state,county,source,{cols} from listings order by id"):
        if state not in ("NC", "SC"):
            continue
        if board_county(county, state, source) != county or county is None:
            cands.append((lid, state, county, source, z, city, pid))
            continue
        evidence.add_board_row(state, county, z, city)
        if holdout and bmc._src(source) in bmc.HOLDOUT_SOURCES and (z or city or pid):
            n_h += 1
            if n_h % 4 == 0:
                hold.append((bmc._src(source), state, z, city, pid, county))
    plan = {}
    for lid, state, county, source, z, city, pid in cands:
        key, doc = con.execute("select dedupe_key,doc from listings where id=?", (lid,)).fetchone()
        rec = json.loads(doc)
        raw = rec.get("raw") or {}
        new = board_county(county, state, source)
        if new:
            counts["renamed to the canonical name"] += 1
            add = {}
        else:
            res = evidence.resolve(state, z, city, pid)
            if res["status"] == "resolved":
                new = res["county"]
                add = {"county_backfill": {"county": new, "evidence": res["evidence"], "basis": res["note"]}}
                counts[f"filled from {res['evidence']}"] += 1
            else:
                add = {"county_unknown": f"{res['status']}: {res['note']}"[:200]}
                counts[f"unknown ({res['status']})"] += 1
        add = {k: v for k, v in add.items() if raw.get(k) != v}
        if new == county and not add:
            counts["unknown, reason already recorded"] += 1
            continue
        plan[lid] = {"key": key, "old": county, "new": new, "raw": add,
                     "old_raw": {k: raw.get(k) for k in add}, "rec": {k: rec.get(k) for k in KEY_FIELDS}}
    # the refusal rekey_rows_by_id would make, predicted
    claimed = set()
    for lid, p in list(plan.items()):
        rec = p.pop("rec")
        if p["new"] == p["old"]:
            continue
        new_key = key_of({**rec, "county": p["new"]})
        if new_key == p["key"]:
            counts["county changes, key unchanged"] += 1
            continue
        if new_key in claimed or con.execute(
                "select 1 from listings where dedupe_key=? and id<>? limit 1", (new_key, lid)).fetchone():
            counts[f"held: new key already on another row ({new_key.split(':')[0]})"] += 1
            del plan[lid]
            continue
        claimed.add(new_key)
        counts["county changes, key changes"] += 1
    if holdout:
        bmc._holdout_report(evidence, hold)
    return plan, counts


def apply(plan: dict, undo_path: Path, root: Path) -> None:
    from foreclosure_scraper.web_artifact import (board_lock, patch_rows_by_id, rekey_rows_by_id)
    undo_path.parent.mkdir(parents=True, exist_ok=True)
    with board_lock(str(root), owner=NAME, wait=2400, poll=10, exclusive=True), open(undo_path, "x") as u:
        rekey, patch = {}, {}
        for lid, p in plan.items():
            u.write(json.dumps({"id": int(lid), "old": p["old"], "new": p["new"], "old_raw": p["old_raw"]}) + "\n")
            entry = {"_expect_key": p["key"], "raw": p["raw"]}
            if p["new"] != p["old"]:
                rekey[lid] = {**entry, "county": p["new"]}
            else:
                patch[lid] = entry
        u.flush()
        docs = str(root / "docs")
        res = rekey_rows_by_id(rekey, {"notes": NAME}, docs, allow_same_key=True)
        print("rekey:", {k: v for k, v in res.items() if k != "collision_ids"})
        res = patch_rows_by_id(patch, {"notes": NAME}, docs)
        print("patch:", res)


def undo(undo_path: str, root: Path) -> None:
    from foreclosure_scraper.web_artifact import (board_lock, patch_rows_by_id, rekey_rows_by_id)
    with board_lock(str(root), owner=NAME + "_undo", wait=2400, poll=10, exclusive=True):
        con = board_db.connect_ro(root / "board.db")
        rekey, patch = {}, {}
        for line in open(undo_path):
            e = json.loads(line)
            r = con.execute("select dedupe_key,county from listings where id=?", (e["id"],)).fetchone()
            if not r or r[1] != e["new"]:
                continue        # never applied, or changed since
            raw = {k: (board_db.DELETE_RAW_FIELD if v is None else v) for k, v in e["old_raw"].items()}
            if e["new"] != e["old"]:
                rekey[e["id"]] = {"_expect_key": r[0], "county": e["old"], "raw": raw}
            else:
                patch[e["id"]] = {"_expect_key": r[0], "raw": raw}
        docs = str(root / "docs")
        res = rekey_rows_by_id(rekey, {"notes": NAME + " undo"}, docs, allow_same_key=True)
        print("rekey:", {k: v for k, v in res.items() if k != "collision_ids"})
        print("patch:", patch_rows_by_id(patch, {"notes": NAME + " undo"}, docs))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--undo", metavar="FILE")
    ap.add_argument("--holdout", action="store_true")
    ap.add_argument("--root", type=Path, default=REPO)
    a = ap.parse_args()
    if (a.apply or a.undo) and a.root.resolve() != REPO:
        raise SystemExit("--root is for dry runs; --apply and --undo run from the checkout that owns the board")
    if a.undo:
        undo(a.undo, REPO)
        return 0
    bmc.CACHE_DIR = a.root / "data" / "parcel_cache"
    ev = bmc.Evidence()
    ev.build_from_caches()
    if not ev.caches:
        raise SystemExit(f"no parcel caches under {bmc.CACHE_DIR}")
    plan, counts = build(board_db.connect_ro(a.root / "board.db"), ev, a.holdout)
    print()
    for k, v in sorted(counts.items()):
        print(f"{v:>8,}  {k}")
    print(f"{len(plan):,} rows would be written")
    if a.apply:
        path = REPO / "data" / "undo" / f"{NAME}_{datetime.now():%Y%m%dT%H%M%S}.jsonl"
        apply(plan, path, REPO)
        print("undo file:", path)
    else:
        print("dry run: board not written")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
