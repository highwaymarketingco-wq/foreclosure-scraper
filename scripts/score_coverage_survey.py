#!/usr/bin/env python3
"""READ ONLY. How much of the board has a stored distress score, how much of what is stored is
out of date, and what the unscored rows would score.

The full pipeline is the only thing that scores every row and it has not run since October, so
rows landed since then carry no raw['distress_stack'] at all. The dashboard gives such a row no
tier badge, ranks it with COLD, and hides it under every "Distress" filter.

For each row this compares what is stored with a FRESH score from the real scorer
(distress_score._score_group on the row by itself). That is exact for a row alone on its parcel
and an approximation for a row that shares a parcel (a parcel's rows are scored together), so
the two are counted apart. A stored stack carries no date, so "stale" is measured two ways:
  * the stored tier or signal list differs from the fresh score;
  * the row carries an enrichment or verification stamp newer than the last full run.

    python scripts/score_coverage_survey.py [--last-run 2026-10-16] [--json out.json]
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))

from foreclosure_scraper.board_stream import iter_board_rows  # noqa: E402
from foreclosure_scraper.distress_score import _PARCEL_JUNK, _score_group, flip_outside_footprint  # noqa: E402
from foreclosure_scraper.models import Listing, ListingType, PropertyKind  # noqa: E402

BOARD = REPO / "docs" / "listings.json.gz"
_STAMP_KEYS = ("fetched_at", "checked_at", "ts", "stamped_at", "updated_at", "first_detected_at", "matched_at")
_ISO = re.compile(r"^(20\d\d-\d\d-\d\d)")


def parcel_group(rec: dict):
    pid = _PARCEL_JUNK.sub("", str(rec.get("parcel_id") or "")).lower()
    if len(pid) >= 4 and any(ch.isdigit() for ch in pid) and set(pid) != {"0"}:
        county = re.sub(r"\s+county$", "", str(rec.get("county") or "").strip(), flags=re.I).lower() or "?"
        return f"{str(rec.get('state') or '').upper()}:{county}:{pid}"
    return None


def newest_stamp(raw: dict) -> str:
    """The newest YYYY-MM-DD among the row's enrichment and verification stamps ('' if none)."""
    best = ""
    for k, v in raw.items():
        if k == "distress_stack":
            continue
        items = v if isinstance(v, list) else [v]
        for b in items:
            if isinstance(b, dict):
                for sk in _STAMP_KEYS:
                    m = _ISO.match(str(b.get(sk) or ""))
                    if m and m.group(1) > best:
                        best = m.group(1)
    return best


def hydrate(d: dict):
    fields = {k: v for k, v in d.items() if k in Listing.model_fields}
    for ef, enum in (("listing_type", ListingType), ("property_kind", PropertyKind)):
        if isinstance(fields.get(ef), str):
            try:
                fields[ef] = enum(fields[ef])
            except ValueError:
                fields.pop(ef, None)
    li = Listing.model_validate(fields)
    li.raw = d.get("raw") or {}
    return li


def fresh(rec: dict, today: date):
    li = hydrate(rec)
    if (li.raw or {}).get("sold_confirmed"):
        return {"tier": None, "signals": [], "_sold": True}
    if flip_outside_footprint(li):
        return {"tier": "COLD", "signals": []}
    return _score_group([li], {}, today)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--last-run", default="2026-10-16", help="date of the last full pipeline run")
    ap.add_argument("--as-of", default="")
    ap.add_argument("--json", default="")
    args = ap.parse_args(argv)
    sys.stdout.reconfigure(line_buffering=True)
    today = date.fromisoformat(args.as_of) if args.as_of else date.today()

    per_group: Counter = Counter()
    for rec in iter_board_rows(BOARD):
        g = parcel_group(rec)
        if g:
            per_group[g] += 1
    shared = {g for g, n in per_group.items() if n > 1}
    del per_group

    c: Counter = Counter()
    by_source = defaultdict(Counter)
    by_month = defaultdict(Counter)
    sig_unscored: Counter = Counter()
    for rec in iter_board_rows(BOARD):
        raw = rec.get("raw") if isinstance(rec.get("raw"), dict) else {}
        stored = raw.get("distress_stack") if isinstance(raw.get("distress_stack"), dict) else None
        src = str(rec.get("source") or "?")
        month = str(rec.get("first_seen") or "")[:7] or "?"
        alone = parcel_group(rec) not in shared
        c["rows"] += 1
        by_source[src]["rows"] += 1
        by_month[month]["rows"] += 1
        try:
            f = fresh(rec, today)
        except Exception:  # noqa: BLE001
            c["could not be scored"] += 1
            continue
        ft, fs = f.get("tier"), sorted(f.get("signals") or [])
        if stored is None or not stored.get("tier"):
            kind = "sold (the scorer stores nothing)" if f.get("_sold") else "unscored"
            c[f"no stored score: {kind}"] += 1
            if f.get("_sold"):
                continue
            by_source[src]["unscored"] += 1
            by_month[month]["unscored"] += 1
            c[f"unscored | fresh tier {ft}"] += 1
            c[f"unscored | fresh tier {ft} | {'alone on its parcel' if alone else 'shares a parcel'}"] += 1
            if fs:
                c["unscored | has at least one scoring signal"] += 1
                by_source[src]["unscored with a signal"] += 1
            if ft in ("HOT", "WARM"):
                by_source[src]["unscored HOT or WARM"] += 1
                by_month[month]["unscored HOT or WARM"] += 1
            for s in fs:
                sig_unscored[s] += 1
            continue
        c["has a stored score"] += 1
        c[f"stored tier {stored.get('tier')}"] += 1
        st, ss = stored.get("tier"), sorted(stored.get("signals") or [])
        where = "alone on its parcel" if alone else "shares a parcel"
        if st != ft:
            c["stale: stored tier differs from a fresh score"] += 1
            c[f"stale tier | {where}"] += 1
            c[f"stale tier | stored {st} -> fresh {ft}"] += 1
            by_source[src]["stale tier"] += 1
            by_month[month]["stale tier"] += 1
        elif ss != fs:
            c["stale: same tier, signal list differs"] += 1
            by_source[src]["stale signals"] += 1
        else:
            c["stored score matches a fresh one"] += 1
        if newest_stamp(raw) > args.last_run:
            c["has a stored score and a stamp newer than the last full run"] += 1
            by_source[src]["scored, stamped since"] += 1

    print(f"as of {today}; last full run taken as {args.last_run}. READ ONLY.")
    for k in sorted(c):
        print(f"  {k}: {c[k]:,}")
    print("unscored rows: signals a fresh score finds:", dict(sig_unscored.most_common(25)))
    cols = ("rows", "unscored", "unscored with a signal", "unscored HOT or WARM", "stale tier", "stale signals", "scored, stamped since")
    print("by source (top 40 by unscored + stale tier): " + " | ".join(cols))
    for src, d in sorted(by_source.items(), key=lambda x: -(x[1]["unscored"] + x[1]["stale tier"]))[:40]:
        print(f"  {src}: " + " | ".join(f"{d[k]:,}" for k in cols))
    print("by month first seen: rows | unscored | unscored HOT or WARM | stale tier")
    for m, d in sorted(by_month.items()):
        print(f"  {m}: {d['rows']:,} | {d['unscored']:,} | {d['unscored HOT or WARM']:,} | {d['stale tier']:,}")
    if args.json:
        Path(args.json).write_text(json.dumps({"counts": c, "by_source": by_source, "by_month": by_month,
                                               "unscored_signals": sig_unscored}, indent=1, default=dict))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
