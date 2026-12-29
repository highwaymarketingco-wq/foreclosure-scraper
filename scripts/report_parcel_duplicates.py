#!/usr/bin/env python
"""Read-only report of rows that share a parcel, by cause (burndown item R19).

    python scripts/report_parcel_duplicates.py [--db PATH] [--json OUT]

Opens the board database read only. Prints counts only, never a name or an address.
"""
from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from foreclosure_scraper import parcel_view  # noqa: E402
from foreclosure_scraper.models import _normalize_parcel  # noqa: E402
from foreclosure_scraper.placeholder_twins import real_house_no  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
_NONWORD = re.compile(r"[^A-Z0-9]+")


def _rows(db: Path):
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        yield from conn.execute("SELECT state, county, parcel_id, doc FROM listings")
    finally:
        conn.close()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--db", type=Path, default=ROOT / "board.db")
    ap.add_argument("--json", type=Path, help="also write the counts here")
    args = ap.parse_args(argv)

    totals: Counter = Counter()
    groups: dict = defaultdict(list)  # loose key -> one small tuple per row
    for state, county, pid, doc in _rows(args.db):
        totals["rows"] += 1
        norm = _normalize_parcel(str(pid or "").strip())
        if not norm:
            totals["rows_without_parcel"] += 1
            continue
        rec = json.loads(doc)
        raw = rec.get("raw") or {}
        cty = str(county or "").strip().lower()
        street = rec.get("street_address")
        key = parcel_view.key_for(state, county, pid, street, raw)
        lines = parcel_view.tax_lines(rec)
        groups[(state, cty, norm)].append((
            key, real_house_no(street), street, str(rec.get("source") or ""), str(pid).strip(),
            _NONWORD.sub("", str(rec.get("owner_name") or "").upper()),
            (raw.get("distress_stack") or {}).get("tier") or "",
            str(rec.get("listing_type") or ""),
            tuple(x["year"] for x in lines)))

    valid = parcel_view.groupable_keys((r[0], r[2]) for g in groups.values() for r in g)

    cause: dict = defaultdict(Counter)

    def add(name, rows):
        c = cause[name]
        c["groups"] += 1
        c["extra_rows"] += len(rows) - 1
        hw = sum(1 for r in rows if r[6] in ("HOT", "WARM"))
        c["extra_hot_warm_rows"] += max(0, hw - 1)

    for members in groups.values():
        if len(members) < 2:
            continue
        add("ALL same normalized parcel id", members)
        bykey = defaultdict(list)
        for r in members:
            bykey[r[0]].append(r)
        if None in bykey and len(bykey[None]) > 1:
            add("not grouped: id too short/repeated/fallback point", bykey[None])
        if len([k for k in bykey if k]) > 1:
            add("not grouped across units", members)
        for key, rows in bykey.items():
            if key is None or len(rows) < 2:
                continue
            if key not in valid:
                add("not grouped: 2+ different house numbers", rows)
                continue
            add("GROUPED in the view", rows)
            sources = {r[3] for r in rows}
            if len(sources) > 1:
                add("cause: different sources", rows)
            else:
                add("cause: one source repeats the parcel", rows)
                if len({r[8] for r in rows}) > 1:
                    add("  one source: different tax years", rows)
                elif len({(r[2], r[5]) for r in rows}) == 1:
                    add("  one source: same address and owner", rows)
                else:
                    add("  one source: owner or address differs", rows)
            if len({r[4] for r in rows}) > 1:
                add("flag: parcel id written differently", rows)
            if len({r[5] for r in rows if r[5]}) > 1:
                add("flag: owner names differ", rows)
            if len({r[7] for r in rows}) > 1:
                add("flag: different listing types", rows)
            if sum(1 for r in rows if r[8]) > 1:
                add("flag: tax years on 2+ rows", rows)

    print(f"rows {totals['rows']:,}  without a parcel id {totals['rows_without_parcel']:,}")
    print(f"{'cause':52s} {'groups':>8s} {'extra':>8s} {'extra HW':>9s}")
    for name, c in cause.items():
        print(f"{name:52s} {c['groups']:8,d} {c['extra_rows']:8,d} {c['extra_hot_warm_rows']:9,d}")
    if args.json:
        args.json.write_text(json.dumps({"totals": totals, "causes": cause}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
