#!/usr/bin/env python3
"""Correct the stored balance on Greenwood corebtpay rows where the same bill was summed more
than once (reader defect fixed 2026-12-22, distinct_bills()).

For each such row: the block's bills are reduced to the distinct ones, total_due is their sum,
and every amount on the row that equalled the old (overstated) total is set to the true total
(raw.tax_owed.balance and its other amount keys, raw.multi_year_delinquent_tax totals). Nothing
else on the row is touched, no row is added or removed, and the row's type is not changed.

Dry run by default. --apply saves through patch_existing_rows() (board lock held only around
each save) and first writes an undo file: one JSON line per row with the blocks as they were.

    python scripts/fix_greenwood_corebtpay_balance.py
    python scripts/fix_greenwood_corebtpay_balance.py --apply --allow-large
"""
from __future__ import annotations

import argparse
import copy
import json
import os
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))

from foreclosure_scraper.board_stream import iter_board_rows  # noqa: E402
from foreclosure_scraper.models import Listing  # noqa: E402
from foreclosure_scraper.patch_identity import _APPEND_SIG_FIELDS, unpatchable_keys  # noqa: E402
from foreclosure_scraper.scrapers.counties_sc.greenwood_corebtpay_delinquent_tax import (  # noqa: E402
    SLUG, distinct_bills,
)
from foreclosure_scraper.web_artifact import (  # noqa: E402
    board_lock, board_patch_size_state, patch_existing_rows,
)

BLOCK = "greenwood_corebtpay_delinquent_tax"
_AMOUNT_BLOCKS = ("tax_owed", "multi_year_delinquent_tax")


def corrected(raw: dict) -> tuple[dict, dict] | None:
    """({raw key: new block}, {raw key: old block}) for a row whose balance repeats a bill, else None."""
    blk = raw.get(BLOCK)
    if not isinstance(blk, dict) or not isinstance(blk.get("bills"), list):
        return None
    bills = blk["bills"]
    uniq = distinct_bills(bills, year_key="year", status_key="status")
    if len(uniq) == len(bills):
        return None
    old_total = blk.get("total_due")
    new_total = round(sum(b.get("amount") or 0 for b in uniq), 2) or None
    new: dict = {BLOCK: {**blk, "bills": uniq, "total_due": new_total,
                         "balance_corrected": {"at": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
                                               "was": old_total, "bills_listed": len(bills),
                                               "bills_distinct": len(uniq)}}}
    old: dict = {BLOCK: blk}
    for name in _AMOUNT_BLOCKS:
        b = raw.get(name)
        if not isinstance(b, dict):
            continue
        nb = {k: (new_total if (isinstance(v, (int, float)) and not isinstance(v, bool)
                                and old_total and abs(v - old_total) < 0.005) else v)
              for k, v in b.items()}
        if nb != b:
            new[name], old[name] = nb, b
    return new, old


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--allow-large", action="store_true")
    ap.add_argument("--batch", type=int, default=5000)
    ap.add_argument("--undo", default=str(REPO / "data" / "undo" / "greenwood_corebtpay_balance_2026-12-22.jsonl"))
    args = ap.parse_args(argv)
    sys.stdout.reconfigure(line_buffering=True)
    docs = REPO / "docs"
    stats: Counter = Counter()
    counts: Counter = Counter()
    todo: dict[str, tuple[dict, dict]] = {}
    over = 0.0
    for rec in iter_board_rows(docs / "listings.json.gz"):
        try:
            key = Listing.model_construct(**{k: rec.get(k) for k in _APPEND_SIG_FIELDS}).dedupe_key()
        except Exception:  # noqa: BLE001
            continue
        counts[key] += 1
        if str(rec.get("source") or "") != SLUG:
            continue
        stats["rows"] += 1
        raw = rec.get("raw") if isinstance(rec.get("raw"), dict) else {}
        got = corrected(raw)
        if got is None:
            continue
        stats["rows with a repeated bill"] += 1
        over += (got[1][BLOCK].get("total_due") or 0) - (got[0][BLOCK].get("total_due") or 0)
        todo[key] = got
    bad = unpatchable_keys(counts)
    stats["left out: key shared with another row"] = sum(1 for k in todo if k in bad)
    todo = {k: v for k, v in todo.items() if k not in bad}
    print(f"{dict(stats)}; to correct: {len(todo):,}; overstated by ${over:,.2f} in total")
    if not args.apply:
        print("DRY RUN: nothing written.")
        return 0
    size = board_patch_size_state(docs)
    if not size["ok"] and not args.allow_large:
        print(f"REFUSING: {size['reason']}. Re-run with --allow-large.")
        return 1
    if args.allow_large:
        os.environ["BOARD_PATCH_ALLOW_LARGE"] = "1"
    undo = Path(args.undo)
    undo.parent.mkdir(parents=True, exist_ok=True)
    with undo.open("w") as fh:
        for k, (_new, old) in todo.items():
            fh.write(json.dumps({"key": k, "raw": old}, default=str) + "\n")
    print(f"undo file: {undo} ({len(todo):,} rows)")
    keys = list(todo)
    applied = 0
    for i in range(0, len(keys), args.batch):
        patches = {k: {"raw": copy.deepcopy(todo[k][0])} for k in keys[i:i + args.batch]}
        with board_lock(REPO, owner="fix_greenwood_corebtpay_balance", wait=1800, poll=10, exclusive=True):
            r = patch_existing_rows(patches, {"fix_greenwood_corebtpay_balance": len(patches)}, docs_dir=docs)
        applied += r.get("applied", 0)
        print(f"  saved {applied:,} of {len(keys):,}")
    print(f"done: {applied:,} rows corrected")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
