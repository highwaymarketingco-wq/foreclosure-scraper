#!/usr/bin/env python3
"""SC DEW liens are not delinquent property tax (2026-12-30).

sc_dew_lien_registry rows were typed tax_lien and most carry raw['tax_owed'] of kind
delinquent_tax. A DEW lien is a state agency's lien on an employer or claimant: still a distress
signal (docs/DPA_LEAD_RULES.md: registry liens get their own category, still scored), never a
county property-tax bill. This retypes them state_lien and relabels the balance
state_tax_lien. No row is removed and no amount changes.

--source adds another registry (the SC Department of Revenue ones) if the owner wants them
treated the same way.

Dry run by default. --apply writes by row id with an undo file; --undo FILE [--apply] restores.
Rescore the ids from --ids-out afterwards.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from collections import Counter
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))

from foreclosure_scraper import board_db  # noqa: E402
from foreclosure_scraper.web_artifact import board_lock, patch_rows_by_id  # noqa: E402

UNDO_DIR = REPO / "data" / "undo"
DEW = "counties_sc.sc_dew_lien_registry"


def change(row: dict) -> tuple[dict, dict]:
    """(patch, old values) for one row dict of a named source; empty when already right."""
    new, old = {}, {}
    if row.get("listing_type") in ("tax_lien", "tax_bill_not_due", "tax_one_year_late"):
        new["listing_type"], old["listing_type"] = "state_lien", row["listing_type"]
    to = (row.get("raw") or {}).get("tax_owed")
    if isinstance(to, dict) and to.get("kind") == "delinquent_tax":
        fixed = {k: v for k, v in to.items() if k not in ("year", "years_delinquent", "delinquent_years")}
        fixed["kind"] = "state_tax_lien"
        new["raw"], old["raw"] = {"tax_owed": fixed}, {"tax_owed": to}
    return new, old


def write(patches: dict) -> int:
    done, items = 0, list(patches.items())
    for i in range(0, len(items), 5000):
        chunk = dict(items[i:i + 5000])
        with board_lock(REPO, owner="relabel_state_liens", wait=1800, poll=10):
            res = patch_rows_by_id(chunk, {"relabel_state_liens": f"{len(chunk)} ids"}, docs_dir=REPO / "docs")
        done += int(res.get("applied") or 0)
    return done


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--undo", default="")
    ap.add_argument("--ids-out", default="")
    ap.add_argument("--source", action="append", default=[], help="another source to treat the same way")
    args = ap.parse_args(argv)
    if args.undo:
        patches = {}
        for line in Path(args.undo).read_text().splitlines():
            u = json.loads(line)
            patches[u["id"]] = {**u["old"], "_expect_key": u["key"]}
        print(f"RESTORED: {write(patches):,}" if args.apply else f"DRY RUN: {len(patches):,} rows.")
        return 0
    sources = [DEW, *args.source]
    conn = board_db.connect_ro(board_db.db_path())
    shared = board_db._Shared(conn)
    patches, undo, c = {}, [], Counter()
    for lid, key, doc, refs in conn.execute(
            f"SELECT id, dedupe_key, doc, shared_refs FROM listings WHERE source IN ({','.join('?' * len(sources))})",
            sources):
        row = shared.inflate(json.loads(doc), refs)
        new, old = change(row)
        if not new:
            continue
        patches[lid] = {**new, "_expect_key": key}
        undo.append({"id": lid, "key": key, "old": old})
        c.update(new.keys())
        c["tier " + str(((row.get("raw") or {}).get("distress_stack") or {}).get("tier"))] += 1
    print(f"{len(patches):,} rows from {sources}: {dict(c)}")
    if args.ids_out:
        Path(args.ids_out).write_text(json.dumps(sorted(patches)))
    if not args.apply:
        print("DRY RUN: nothing written.")
        return 0
    UNDO_DIR.mkdir(parents=True, exist_ok=True)
    path = UNDO_DIR / f"relabel_state_liens_{time.strftime('%Y%m%dT%H%M%S')}.jsonl"
    path.write_text("".join(json.dumps(u, default=str) + "\n" for u in undo))
    print(f"undo file: {path}")
    print(f"APPLIED: {write(patches):,} rows.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
