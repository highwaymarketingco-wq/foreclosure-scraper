#!/usr/bin/env python3
"""Take payer names out of board rows already written, and build raw['payment_history'] for them.

Rows from the NC Wildfire tax blocks (payment_history.PAYER_BLOCKS, some list-shaped) stored the
payer's name in raw, which is published. This replaces each name with a category against the owner, keeps the
names in the private store, and adds the publishable payment series and taxing units.

    python scripts/scrub_payer_names_board.py                     # dry run, read only
    scripts/with_board_lock.sh <python> scripts/scrub_payer_names_board.py --apply
    scripts/with_board_lock.sh <python> scripts/scrub_payer_names_board.py --restore data/undo/<file>

Writes by row id with the row's expected key. The undo file (git-ignored, holds names) is
written and checked before anything is patched.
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

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))

from foreclosure_scraper import board_db  # noqa: E402
from foreclosure_scraper import payment_history as ph  # noqa: E402


def history_of(raw: dict) -> dict | None:
    """The publishable payment_history of a row from its stored Wildfire block."""
    for k in ph.PAYER_BLOCKS:
        blk = raw.get(k)
        if not isinstance(blk, dict):
            continue
        pays = [{"paid_on": p.get("date"), "amount": p.get("amount"), "paid_by": p.get("payer")}
                for p in blk.get("payments") or [] if isinstance(p, dict)]
        if not pays and blk.get("last_payment_date"):
            pays = [{"paid_on": blk["last_payment_date"], "amount": blk.get("last_payment_amount"),
                     "paid_by": blk.get("last_payment_payer")}]
        units = [u for d in blk.get("years_detail") or []
                 for u in ph.unit_totals(d.get("line_items") or [], d.get("year"))]
        out = ph.public_block(pays, owner=blk.get("owner"), units=units,
                              plan_texts=blk.get("flags") or [])
        if out:
            return out
    return None


def plan_rows(db: Path) -> tuple[dict, list, Counter]:
    """({id: patch}, [undo records], counts). Reads `db` read only, one row at a time."""
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    # every row that may hold a name (any block, any depth) or has a block to build history from
    terms = [f'%"{k}"%' for k in dict.fromkeys((*ph.PAYER_BLOCKS, *ph.PAYER_NAME_KEYS))]
    where = " OR ".join("doc LIKE ?" for _ in terms)
    patches, undo, n = {}, [], Counter()
    try:
        for lid, key, doc in conn.execute(f"SELECT id, dedupe_key, doc FROM listings WHERE {where}",
                                          terms):
            raw = (json.loads(doc).get("raw") or {})
            n["rows read"] += 1
            patch: dict = {}
            if ph.has_payer_names(raw):
                scrubbed = ph.scrub_payer_names(raw, store=False)
                # a key the scrub removed outright is deleted by the patch
                patch.update({k: scrubbed.get(k, board_db.DELETE_RAW_FIELD)
                              for k in {*raw, *scrubbed} if scrubbed.get(k) != raw.get(k)})
                n["rows with payer names to remove"] += 1
            if not raw.get("payment_history"):
                hist = history_of(raw)
                if hist:
                    patch["payment_history"] = hist
                    n["rows gaining payment_history"] += 1
                    n["  with a last payment date"] += bool(hist["last_payment_date"])
                    n["  with taxing units"] += bool(hist.get("taxing_units"))
                    n["  with a published payment plan"] += hist["payment_plan"] != ph.NOT_PUBLISHED
                    n[f"  payer vs owner: {hist['payer_vs_owner']}"] += 1
            if patch:
                patches[lid] = {"_expect_key": key, "raw": patch}
                undo.append({"id": lid, "key": key, "before": {k: raw.get(k) for k in patch}})
    finally:
        conn.close()
    return patches, undo, n


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", help="board database (default: the routed board, else ./board.db)")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--restore", help="undo file written by --apply")
    args = ap.parse_args()
    db = Path(args.db or board_db.db_path() or REPO / "board.db")

    if args.restore:
        from foreclosure_scraper.web_artifact import patch_rows_by_id
        back = {}
        for line in open(args.restore, encoding="utf-8"):
            u = json.loads(line)
            back[u["id"]] = {"_expect_key": u["key"], "raw": {
                k: (board_db.DELETE_RAW_FIELD if v is None else v) for k, v in u["before"].items()}}
        print(patch_rows_by_id(back, {"payer_names_restore": f"{len(back)} ids"}, docs_dir=REPO / "docs"))
        return 0

    patches, undo, n = plan_rows(db)
    for k, v in n.items():
        print(f"{k}: {v}")
    print("rows to patch:", len(patches))
    if not args.apply:
        print("dry run; nothing written")
        return 0
    if not patches:
        return 0

    from foreclosure_scraper.web_artifact import patch_rows_by_id
    up = REPO / "data" / "undo" / f"payer_names_undo_{datetime.now():%Y-%m-%d_%H%M%S}.jsonl"
    up.parent.mkdir(parents=True, exist_ok=True)
    with os.fdopen(os.open(up, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as fh:
        for u in undo:
            fh.write(json.dumps(u, default=str) + "\n")
    if sum(1 for _ in open(up, encoding="utf-8")) != len(undo):
        print("undo file is short, nothing written")
        return 2
    print("undo written:", up)
    for u in undo:                      # names into the private store before they leave the row
        ph.scrub_payer_names({k: v for k, v in u["before"].items() if v is not None})
    print(patch_rows_by_id(patches, {"payer_names_scrub": f"{len(patches)} ids"}, docs_dir=REPO / "docs"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
