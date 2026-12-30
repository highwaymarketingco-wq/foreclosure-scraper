#!/usr/bin/env python3
"""State agency liens are not delinquent property tax (2026-12-30).

SC DEW and SC Department of Revenue lien rows were typed tax_lien, many with raw['tax_owed'] of
kind delinquent_tax. Each is a state lien on a person: still a distress signal
(docs/DPA_LEAD_RULES.md: registry liens get their own category, still scored), never a county
property-tax bill. This retypes them state_lien and relabels the balance state_tax_lien. A row
merged with a county tax roll keeps its type; its balance is relabelled only when it is the
lien's own figure and the roll states none. No row is removed and no amount changes.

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
from foreclosure_scraper.state_lien import SOURCES, county_tax_present, owes_the_lien  # noqa: E402
from foreclosure_scraper.web_artifact import board_lock, patch_rows_by_id  # noqa: E402

UNDO_DIR = REPO / "data" / "undo"
DEW = SOURCES[0]


def change(row: dict) -> tuple[dict, dict]:
    """(patch, old values) for one registry row dict; empty when already right or merged with a
    county tax roll."""
    new, old = {}, {}
    merged = county_tax_present(row.get("raw"), row.get("source"))
    if merged and not owes_the_lien(row.get("raw"), row.get("source"), row.get("judgment_amount")):
        return new, old
    # a merged row keeps its tax type (the county roll's signal); only the lien's balance is renamed
    if not merged and row.get("listing_type") in ("tax_lien", "tax_bill_not_due", "tax_one_year_late"):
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
    args = ap.parse_args(argv)
    if args.undo:
        patches = {}
        for line in Path(args.undo).read_text().splitlines():
            u = json.loads(line)
            patches[u["id"]] = {**u["old"], "_expect_key": u["key"]}
        print(f"RESTORED: {write(patches):,}" if args.apply else f"DRY RUN: {len(patches):,} rows.")
        return 0
    sources = list(SOURCES)
    conn = board_db.connect_ro(board_db.db_path())
    shared = board_db._Shared(conn)
    patches, undo, c = {}, [], Counter()
    for lid, key, doc, refs in conn.execute(
            f"SELECT id, dedupe_key, doc, shared_refs FROM listings WHERE source IN ({','.join('?' * len(sources))})",
            sources):
        row = shared.inflate(json.loads(doc), refs)
        new, old = change(row)
        if county_tax_present(row.get("raw"), row.get("source")):
            c["merged with a county tax roll (type kept)"] += 1
        if not new:
            continue
        patches[lid] = {**new, "_expect_key": key}
        undo.append({"id": lid, "key": key, "old": old})
        c.update(new.keys())
        c["tier " + str(((row.get("raw") or {}).get("distress_stack") or {}).get("tier"))] += 1
    print(f"{len(patches):,} registry rows: {dict(c)}")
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
