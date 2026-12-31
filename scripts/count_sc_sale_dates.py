#!/usr/bin/env python3
"""Scoreboard count for R8: SC tax-sale rows with a sale date, marked 'no published date', or
neither, and with or without an SC tax stage. Read only.

A date counts wherever it is held: the row's sale_date, raw.sc_tax_stage.sale_date, or a
raw.sc_county_sale list entry. The county lists never write the row's own sale_date (a past date
there demotes the lead), so counting that field alone misses them.

    python scripts/count_sc_sale_dates.py [--board board.db] [--json]
"""
from __future__ import annotations

import argparse
import json
import sqlite3
from collections import Counter
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]


def date_state(row: dict) -> str:
    """'dated', 'no published date' or 'not looked at' for one SC tax-sale row."""
    raw = row.get("raw") or {}
    county = raw.get("sc_county_sale") or {}
    stage = raw.get("sc_tax_stage") or {}
    if row.get("sale_date") or stage.get("sale_date") \
            or any(e.get("sale_date") for e in county.get("sales") or [] if isinstance(e, dict)):
        return "dated"
    return "no published date" if county.get("date_status") == "no published date" else "not looked at"


def count(conn) -> dict:
    n: Counter = Counter()
    q = ("select doc from listings where state='SC' and json_extract(doc,'$.listing_type')='tax_sale'")
    for (doc,) in conn.execute(q):
        row = json.loads(doc)
        n["rows"] += 1
        n[date_state(row)] += 1
        n["with a stage" if (row.get("raw") or {}).get("sc_tax_stage") else "no stage"] += 1
    return {k: n[k] for k in ("rows", "dated", "no published date", "not looked at",
                              "with a stage", "no stage")}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--board", default=str(REPO / "board.db"))
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    got = count(sqlite3.connect(f"file:{a.board}?mode=ro", uri=True, timeout=60))
    if a.json:
        print(json.dumps(got))
    else:
        print(f"SC tax sale rows {got['rows']:,}: {got['dated']:,} with a sale date, "
              f"{got['no published date']:,} marked 'no published date', "
              f"{got['not looked at']:,} neither; {got['no stage']:,} have no SC tax stage.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
