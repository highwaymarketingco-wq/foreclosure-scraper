#!/usr/bin/env python3
"""A county tax balance filed under a state lien registry's name (2026-12-30).

A DEW or SC Revenue lien row merged with a county delinquent roll kept the registry as the source
of its raw['tax_owed'], so the county's balance was not counted as property tax. Where a county
tax block on the row states an amount, tax_owed is rebuilt from it (enrich_tax_owed, the same
code the pipeline runs): county balance, county source, its own years. The lien amount stays in
judgment_amount and the lien's block. A row whose county record states no amount is left alone.

Dry run by default. --apply writes by row id with an undo file; --undo FILE [--apply] restores.
Rescore the ids from --ids-out afterwards.
"""
from __future__ import annotations

import argparse
import copy
import json
import sys
import time
from collections import Counter
from datetime import date
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))

from foreclosure_scraper import board_db  # noqa: E402
from foreclosure_scraper.enrichment_tax_owed import enrich_tax_owed  # noqa: E402
from foreclosure_scraper.models import Listing  # noqa: E402
from foreclosure_scraper.state_lien import SOURCES, county_balance  # noqa: E402
from foreclosure_scraper.web_artifact import board_lock, patch_rows_by_id  # noqa: E402

UNDO_DIR = REPO / "data" / "undo"


def change(row: dict, today: date) -> tuple[dict, dict]:
    """(new tax_owed, old tax_owed) as raw patches; empty when nothing moves."""
    raw = row.get("raw") if isinstance(row.get("raw"), dict) else {}
    if not county_balance(raw):
        return {}, {}
    li = Listing.model_validate(copy.deepcopy(row))
    enrich_tax_owed([li], today)
    new, old = li.raw.get("tax_owed"), raw.get("tax_owed")
    if not new or new == old:
        return {}, {}
    return {"tax_owed": new}, {"tax_owed": old if old is not None else board_db.DELETE_RAW_FIELD}


def write(patches: dict) -> int:
    with board_lock(REPO, owner="fix_merged_county_balance", wait=1800, poll=10, exclusive=True):
        res = patch_rows_by_id(patches, {"fix_merged_county_balance": f"{len(patches)} ids"}, docs_dir=REPO / "docs")
    return int(res.get("applied") or 0)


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
            patches[u["id"]] = {"raw": u["old"], "_expect_key": u["key"]}
        print(f"RESTORED: {write(patches):,}" if args.apply else f"DRY RUN: {len(patches):,} rows.")
        return 0
    conn = board_db.connect_ro(board_db.db_path())
    shared = board_db._Shared(conn)
    patches, undo, c, today = {}, [], Counter(), date.today()
    for lid, key, doc, refs in conn.execute(
            f"SELECT id, dedupe_key, doc, shared_refs FROM listings WHERE source IN ({','.join('?' * len(SOURCES))})",
            SOURCES):
        row = shared.inflate(json.loads(doc), refs)
        new, old = change(row, today)
        if not new:
            continue
        patches[lid] = {"raw": new, "_expect_key": key}
        undo.append({"id": lid, "key": key, "old": old})
        was = (row["raw"].get("tax_owed") or {}).get("balance")
        same = was is not None and abs(float(was) - new["tax_owed"]["balance"]) < 0.01
        c["balance already the county's" if same else "balance changes to the county's"] += 1
        c[f"years late {new['tax_owed'].get('years_delinquent')}"] += 1
    print(f"{len(patches):,} rows: {dict(c)}")
    if args.ids_out:
        Path(args.ids_out).write_text(json.dumps(sorted(patches)))
    if not args.apply:
        print("DRY RUN: nothing written.")
        return 0
    UNDO_DIR.mkdir(parents=True, exist_ok=True)
    path = UNDO_DIR / f"fix_merged_county_balance_{time.strftime('%Y%m%dT%H%M%S')}.jsonl"
    path.write_text("".join(json.dumps(u, default=str) + "\n" for u in undo))
    print(f"undo file: {path}")
    print(f"APPLIED: {write(patches):,} rows.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
