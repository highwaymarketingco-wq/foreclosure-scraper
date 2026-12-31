#!/usr/bin/env python3
"""Retype for-sale listings stored as tax_sale or lis_pendens from their own wording (dry run
by default).

national.distressed reads MLS descriptions. "Acquired through a tax sale" made a row a tax_sale
and "estate sale"/"probate" made it a lis_pendens; neither is a pending sale or a filing. Such
rows become distressed. A row is HELD when something besides the listing text is on it: a case
number, a sale date, or another source merged into it.

  python scripts/retype_listing_wording.py            # dry run, board opened read only
  python scripts/retype_listing_wording.py --apply
  python scripts/retype_listing_wording.py --undo data/undo/retype_listing_wording_<ts>.jsonl [--apply]
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))

from foreclosure_scraper import board_db  # noqa: E402

SOURCE = "national.distressed"
FROM = ("tax_sale", "lis_pendens")


def held_because(rec: dict) -> list[str]:
    why = [f for f in ("case_number", "sale_date") if rec.get(f)]
    seen = rec.get("also_seen_in") or (rec.get("raw") or {}).get("also_seen_in") or []
    if any(isinstance(a, dict) and a.get("source") != SOURCE for a in seen):
        why.append("another source on the row")
    return why


def plan(conn, counts: Counter, held: list) -> list[dict]:
    out = []
    for lid, key, doc in conn.execute(
            "select id,dedupe_key,doc from listings where source=? order by id", (SOURCE,)):
        d = json.loads(doc)
        kind = d.get("listing_type")
        block = (d.get("raw") or {}).get("distressed")
        if kind not in FROM or not isinstance(block, dict) or not block.get("matched_keywords"):
            continue
        why = held_because(d)
        if why:
            counts["held: " + ", ".join(why)] += 1
            held.append({"id": lid, "why": why})
            continue
        counts[f"retype {kind} -> distressed"] += 1
        out.append({"id": lid, "key": key, "old": kind, "new": "distressed"})
    return out


def _write(entries: list, field: str, expect: str, ro) -> dict:
    """Patch listing_type by row id, only where the row still has the value this run expects."""
    patches = {}
    for e in entries:
        got = ro.execute("select dedupe_key,doc from listings where id=?", (e["id"],)).fetchone()
        if got and got[0] == e["key"] and json.loads(got[1]).get("listing_type") == e[expect]:
            patches[e["id"]] = {"_expect_key": e["key"], "listing_type": e[field]}
    stats = board_db.patch_rows_by_id(patches, {"notes": "retype listing wording"}) if patches else {}
    return {"asked": len(entries), "changed_since": len(entries) - len(patches),
            "applied": stats.get("applied", 0)}


def _lock():
    from foreclosure_scraper.web_artifact import board_lock
    return board_lock(REPO, owner="retype_listing_wording.py", wait=600.0, exclusive=True)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--undo", default="")
    args = ap.parse_args(argv)
    if not os.environ.get(board_db.ENV):
        print(f"set {board_db.ENV}", file=sys.stderr)
        return 2
    if args.apply and not board_db.routes(REPO / "docs"):
        print("docs/ is not bound to this database; run from the main checkout", file=sys.stderr)
        return 2
    if args.undo:
        entries = [json.loads(line) for line in Path(args.undo).read_text().splitlines() if line]
        if not args.apply:
            print(f"would put back {len(entries)} row(s) (dry run)")
            return 0
        with _lock():
            ro = board_db.connect_ro()
            print(json.dumps(_write(entries, "old", "new", ro)))
            ro.close()
        return 0

    counts: Counter = Counter()
    held: list = []
    if not args.apply:
        ro = board_db.connect_ro()
        out = plan(ro, counts, held)
        ro.close()
        path = REPO / "data" / "retype_listing_wording_plan.json"
        path.parent.mkdir(exist_ok=True)
        path.write_text(json.dumps({"held": held, "retype": [{k: e[k] for k in ("id", "old", "new")} for e in out]},
                                   indent=1))
        for k, n in sorted(counts.items()):
            print(f"{n:6d}  {k}")
        print(f"{len(out):6d}  rows to write\ndry run; plan in {path}")
        return 0

    undo = REPO / "data" / "undo" / f"retype_listing_wording_{datetime.now():%Y%m%dT%H%M%S}.jsonl"
    undo.parent.mkdir(parents=True, exist_ok=True)
    with _lock():
        ro = board_db.connect_ro()
        out = plan(ro, counts, held)
        if out:
            undo.write_text("".join(json.dumps(e) + "\n" for e in out))
        got = _write(out, "new", "old", ro)
        ro.close()
    print(json.dumps(got) + (f"\nundo: {undo}" if out else ""))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
