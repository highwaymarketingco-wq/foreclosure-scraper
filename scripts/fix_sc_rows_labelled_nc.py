#!/usr/bin/env python3
"""Rows stored as NC that are South Carolina properties.

location_fill cleared "wrong-state" ZIPs from NC rows. For a row with an NC county or parcel
that is right: the ZIP was mistyped. For a row with NEITHER, whose own city text names a South
Carolina town and whose cleared ZIP is a South Carolina ZIP, the STATE was the wrong field.
Those rows get state SC and their ZIP back. Rows whose city text names no town are left.

Dry run by default. --apply re-keys by row id (state is an identity field) under the board
lock, with an undo file; --undo FILE [--apply] puts the rows back.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from collections import Counter
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))

from foreclosure_scraper import board_db  # noqa: E402
from foreclosure_scraper.web_artifact import board_lock, rekey_rows_by_id  # noqa: E402

UNDO_DIR = REPO / "data" / "undo"
MARK = "state_correction"
#: SC towns on the NC line or the coast that the NC lien list carries
SC_TOWNS = re.compile(r"\b(myrtle beach|fort mill|tega cay|lake wylie|indian land|rock hill|clover|york|"
                      r"lancaster|fort lawn|aynor|longs|little river|conway|surfside beach|murrells inlet|"
                      r"pawleys island)\b\s*$", re.I)


def town(city) -> str:
    """The SC town the city text ends with (its last line), or ''."""
    lines = str(city or "").strip().splitlines()
    m = SC_TOWNS.search(lines[-1].strip()) if lines else None
    return m.group(1).title() if m else ""


def plan_row(d: dict) -> tuple[dict | None, str]:
    """(change, why) for one stored record."""
    raw = d.get("raw") if isinstance(d.get("raw"), dict) else {}
    fill = raw.get("location_fill") if isinstance(raw.get("location_fill"), dict) else {}
    zp = str((fill.get("removed_zip") or {}).get("zip") or "")
    if d.get("state") != "NC" or not zp.startswith("29"):
        return None, ""
    if str(d.get("county") or "").strip() or str(d.get("parcel_id") or "").strip():
        return None, "left: has an NC county or parcel (the ZIP was the wrong field)"
    if not town(d.get("city")):
        return None, "left: city text names no SC town"
    rest = {k: v for k, v in fill.items() if k != "removed_zip"}
    return {"state": "SC", "zip_code": zp,
            "raw": {"location_fill": rest or board_db.DELETE_RAW_FIELD,
                    MARK: {"from": "NC", "why": "SC town and SC ZIP on the record; no NC county or parcel"}}}, "move to SC"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--undo", default="")
    ap.add_argument("--plan-out", default="")
    args = ap.parse_args(argv)
    conn = board_db.connect_ro(board_db.db_path())
    shared = board_db._Shared(conn)
    changes, undo_rows, c = {}, [], Counter()
    if args.undo:
        want = {json.loads(x)["id"]: json.loads(x) for x in Path(args.undo).read_text().splitlines() if x.strip()}
        for lid, u in want.items():
            row = conn.execute("SELECT dedupe_key FROM listings WHERE id=?", (lid,)).fetchone()
            if row:
                changes[lid] = {"_expect_key": row[0], "state": "NC", "zip_code": None,
                                "raw": {"location_fill": u["location_fill"], MARK: board_db.DELETE_RAW_FIELD}}
        c["undo"] = len(changes)
    else:
        q = "SELECT id, dedupe_key, doc, shared_refs FROM listings WHERE state='NC' AND doc LIKE '%removed_zip%'"
        for lid, key, doc, refs in conn.execute(q):
            d = shared.inflate(json.loads(doc), refs)
            change, why = plan_row(d)
            if why:
                c[why] += 1
            if change:
                changes[lid] = dict(change, _expect_key=key)
                undo_rows.append({"id": lid, "location_fill": d["raw"]["location_fill"]})
    for k in sorted(c):
        print(f"  {k}: {c[k]:,}")
    if args.plan_out:
        Path(args.plan_out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.plan_out).write_text("".join(json.dumps({"id": i}) + "\n" for i in changes))
    if not args.apply or not changes:
        print("DRY RUN: nothing written.")
        return 0
    if not args.undo:
        UNDO_DIR.mkdir(parents=True, exist_ok=True)
        path = UNDO_DIR / f"fix_sc_rows_labelled_nc_{time.strftime('%Y%m%dT%H%M%S')}.jsonl"
        path.write_text("".join(json.dumps(u) + "\n" for u in undo_rows))
        print(f"undo file: {path}")
    with board_lock(REPO, owner="fix_sc_rows", wait=1800, poll=10, exclusive=True):
        res = rekey_rows_by_id(changes, {MARK: f"{len(changes)} ids"}, docs_dir=REPO / "docs")
    print({k: res[k] for k in ("changes", "applied", "stale", "not_found", "unchanged", "collisions")})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
