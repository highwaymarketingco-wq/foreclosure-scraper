#!/usr/bin/env python3
"""Write the sold-at-tax-sale result from the dry-run list onto the board, row by row.

Truly sold ('over') rows get the label and leave the distressed lane (COLD, old tier kept in
tier_withheld). 'redeemable' and 'date_unknown' rows get the label only: their tier is not touched.
Rows are found by dedupe_key, never by id (ids differ between machines); a key matching anything
but exactly one row is skipped. Dry run by default. --apply writes an undo file first.

  scripts/apply_sc_tax_sale_sold.py LIST.tsv [--apply]
  scripts/apply_sc_tax_sale_sold.py --undo data/undo/FILE.jsonl --apply
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))

from foreclosure_scraper import board_db  # noqa: E402
from foreclosure_scraper.web_artifact import board_lock, patch_rows_by_id  # noqa: E402

LABELS = {"over": "sold at tax sale, redemption over", "redeemable": "sold, can still redeem",
          "date_unknown": "sold, date unknown"}


def new_stack(ds: dict, row: dict) -> dict:
    out = dict(ds)
    status, sale = row["status"], row.get("sale_date") or None
    out["sc_sold"] = {"status": status, "label": LABELS[status], "sale_date": sale,
                      "redeem_by": row.get("redeem_by") or None,
                      "redeem_by_is_approximate": bool(row.get("redeem_by"))}
    if status == "over" and out.get("lane") != "foreclosure":
        out["distress_excluded"] = "sc_tax_sale_sold"
        if out.get("tier") != "COLD":
            out["tier_withheld"] = out.get("tier")
            out["tier"] = "COLD"
    return out


def current(conn, key: str):
    hits = conn.execute("SELECT id, doc FROM listings WHERE dedupe_key=? LIMIT 2", (key,)).fetchall()
    return hits[0] if len(hits) == 1 else None


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("list", nargs="?")
    ap.add_argument("--undo")
    ap.add_argument("--apply", action="store_true")
    a = ap.parse_args()
    if a.undo:
        wanted = {r["key"]: r for r in map(json.loads, open(a.undo))}
    else:
        with open(a.list) as fh:
            wanted = {r["dedupe_key"]: r for r in csv.DictReader(fh, delimiter="\t")
                      if r["status"] in LABELS}
    n: Counter = Counter()
    with board_lock(REPO, owner="apply_sc_tax_sale_sold", wait=3600, poll=10, exclusive=bool(a.apply or a.undo)):
        conn = board_db.connect()
        patches, undo = {}, []
        for key, row in wanted.items():
            hit = current(conn, key)
            if hit is None:
                n["skipped_not_exactly_one_row"] += 1
                continue
            raw = (json.loads(hit[1]).get("raw") or {})
            ds = raw.get("distress_stack")
            if not isinstance(ds, dict):
                n["skipped_no_score"] += 1
                continue
            new = row["stack"] if a.undo else new_stack(ds, row)
            if new == ds:
                n["unchanged"] += 1
                continue
            n["restore" if a.undo else row["status"]] += 1
            if new.get("tier") != ds.get("tier"):
                n[f"tier {ds.get('tier')}->{new.get('tier')}"] += 1
            patches[hit[0]] = {"raw": {"distress_stack": new}, "_expect_key": key}
            undo.append({"key": key, "stack": ds})
        conn.close()
        print(dict(n))
        if not a.apply:
            print("DRY RUN: nothing written")
            return
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        out = REPO / "data" / "undo" / f"sc_tax_sale_sold_{stamp}.jsonl"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text("".join(json.dumps(u) + "\n" for u in undo))
        print("undo file:", out)
        print(patch_rows_by_id(patches, {}, REPO / "docs"))


if __name__ == "__main__":
    main()
