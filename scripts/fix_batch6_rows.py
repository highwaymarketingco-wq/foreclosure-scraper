#!/usr/bin/env python3
"""Two stored values of the 2026-12-30 fixes that no scoring pass can correct.

  lanes    R2: a row labelled unscored (listed for sale, bank owned, duplicate) still carries the
           lane scores and shortlist flag stamped before the label. They are removed.
  street   R25: a street address read out of "Delinquent tax of $1.12 owed by NAME" (the cents and
           the name). It is emptied; the row keeps its parcel and its description.

Dry run by default. --apply writes by row id under the board lock with an undo file; --undo FILE
[--apply] puts the old values back. The street is an identity field, so it is written with
rekey_rows_by_id (the key changes only on a row keyed by that address, and never onto another
row's key).
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))

from foreclosure_scraper import board_db  # noqa: E402
from foreclosure_scraper.distress_score import unscored_category  # noqa: E402
from foreclosure_scraper.models import Listing  # noqa: E402
from foreclosure_scraper.web_artifact import board_lock, patch_rows_by_id, rekey_rows_by_id  # noqa: E402

UNDO_DIR = REPO / "data" / "undo"


def bogus_street(row: dict) -> bool:
    street = str(row.get("street_address") or "")
    return bool(re.search(r"\bowed\s+by\b", street, re.I))


def stale_lanes(row: dict) -> bool:
    raw = row.get("raw") if isinstance(row.get("raw"), dict) else {}
    if "lane_scores" not in raw:
        return False
    try:
        return bool(unscored_category(Listing.model_validate(row)))
    except Exception:  # noqa: BLE001  a row the model cannot read is left alone
        return False


def scan():
    conn = board_db.connect_ro(board_db.db_path())
    shared = board_db._Shared(conn)
    lanes, streets = {}, {}
    q = ("SELECT id, dedupe_key, doc, shared_refs FROM listings "
         "WHERE doc LIKE '%lane_scores%' OR doc LIKE '%owed by%'")
    for lid, key, doc, refs in conn.execute(q):
        row = shared.inflate(json.loads(doc), refs)
        if stale_lanes(row):
            lanes[lid] = (key, row["raw"]["lane_scores"])
        if bogus_street(row):
            streets[lid] = (key, row["street_address"])
    return lanes, streets


def write(lanes: dict, streets: dict) -> None:
    """lanes: id -> (key, value or None to delete). streets: id -> (key, value)."""
    with board_lock(REPO, owner="fix_batch6_rows", wait=1800, poll=10, exclusive=True):
        if lanes:
            res = patch_rows_by_id(
                {i: {"_expect_key": k, "raw": {"lane_scores": board_db.DELETE_RAW_FIELD if v is None else v}}
                 for i, (k, v) in lanes.items()},
                {"fix_batch6_rows": f"{len(lanes)} ids"}, docs_dir=REPO / "docs")
            print(f"lanes written: {res.get('applied')}")
        if streets:                                    # after lanes: a re-key changes the key
            res = rekey_rows_by_id(
                {i: {"_expect_key": k, "street_address": v} for i, (k, v) in streets.items()},
                {"fix_batch6_rows": f"{len(streets)} ids"}, docs_dir=REPO / "docs", allow_same_key=True)
            print(f"streets written: {res.get('applied')}; key already another row's: "
                  f"{res.get('collision_ids')}; stale: {res.get('stale')}")


def current_keys(ids) -> dict:
    conn = board_db.connect_ro(board_db.db_path())
    return {i: r[0] for i in ids
            if (r := conn.execute("SELECT dedupe_key FROM listings WHERE id = ?", (i,)).fetchone())}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--undo", default="")
    ap.add_argument("--ids-out", default="")
    args = ap.parse_args(argv)
    if args.undo:
        u = [json.loads(x) for x in Path(args.undo).read_text().splitlines() if x.strip()]
        keys = current_keys([x["id"] for x in u])          # a re-keyed row has a new key
        lanes = {x["id"]: (keys[x["id"]], x["lane_scores"]) for x in u if "lane_scores" in x and x["id"] in keys}
        streets = {x["id"]: (keys[x["id"]], x["street_address"]) for x in u
                   if "street_address" in x and x["id"] in keys}
        print(f"undo: {len(lanes):,} lane blocks, {len(streets):,} streets")
        if args.apply:
            write(lanes, streets)
        else:
            print("DRY RUN: nothing written.")
        return 0
    lanes, streets = scan()
    print(f"lane scores to remove: {len(lanes):,}\nstreets to empty: {len(streets):,}")
    if args.ids_out:
        ids = sorted(set(lanes) | set(streets))
        Path(args.ids_out).write_text(json.dumps(ids))
    if not args.apply:
        print("DRY RUN: nothing written.")
        return 0
    UNDO_DIR.mkdir(parents=True, exist_ok=True)
    path = UNDO_DIR / f"fix_batch6_rows_{time.strftime('%Y%m%dT%H%M%S')}.jsonl"
    path.write_text("".join(
        [json.dumps({"id": i, "lane_scores": v}) + "\n" for i, (_k, v) in lanes.items()]
        + [json.dumps({"id": i, "street_address": v}) + "\n" for i, (_k, v) in streets.items()]))
    print(f"undo file: {path}")
    write({i: (k, None) for i, (k, _v) in lanes.items()}, {i: (k, None) for i, (k, _v) in streets.items()})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
