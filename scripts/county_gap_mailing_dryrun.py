#!/usr/bin/env python3
"""DRY RUN (t_337425b2): would filling owner mailing from the open county layer lift a
zero-HOT/WARM county's rows to WARM?  Read-only: board.db opened mode=ro, rows pulled per
county through ix_listings_county (never the whole board), enrichment runs in memory,
nothing is written to the board.  Output: counts only, data/county_gap_dryrun.json.

    .venv/bin/python scripts/county_gap_mailing_dryrun.py NC:Alexander SC:Hampton ... [--max N]

For each county: tier histogram before (re-scored in memory, so both sides use the same
scorer), `is_target` / `is_reachable` counts, how many rows got a mailing, how many absentee,
and the tier histogram after.  No owner names or addresses are printed or stored.
"""
from __future__ import annotations

import asyncio
import collections
import json
import sqlite3
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from foreclosure_scraper import enrichment_owner_mailing as eom  # noqa: E402
from foreclosure_scraper.distress_score import score_board  # noqa: E402
from foreclosure_scraper.models import Listing, ListingType, PropertyKind  # noqa: E402


def hydrate(d: dict):
    f = {k: v for k, v in d.items() if k in Listing.model_fields}
    for name, enum in (("listing_type", ListingType), ("property_kind", PropertyKind)):
        if isinstance(f.get(name), str):
            try:
                f[name] = enum(f[name])
            except ValueError:
                f.pop(name, None)
    try:
        li = Listing.model_validate(f)
    except Exception:
        return None
    li.raw = d.get("raw") or {}
    return li


def tiers(rows):
    c = collections.Counter()
    for li in rows:
        c[((li.raw or {}).get("distress_stack") or {}).get("tier")] += 1
    return dict(c)


def load_county(db, state, county, cap):
    out = []
    for (doc,) in db.execute("select doc from listings where state=? and county=?", (state, county)):
        d = json.loads(doc)
        if not ((d.get("raw") or {}).get("distress_stack") or {}).get("signals"):
            continue  # only rows with a scored signal can change tier through a mailing
        li = hydrate(d)
        if li is not None:
            out.append(li)
        if cap and len(out) >= cap:
            break
    return out


def run_county(db, state, county, cap):
    rows = load_county(db, state, county, cap)
    res = {"state": state, "county": county, "rows": len(rows)}
    score_board(rows, previous_path=Path("/nonexistent"), today=date.today(), leave_scored_sources=())
    res["tier_before_rescore"] = tiers(rows)
    targets = [li for li in rows if eom.is_target(li)]
    res["is_target"] = len(targets)
    res["reachable"] = sum(1 for li in rows if eom.is_reachable(li))
    stats = asyncio.run(eom.enrich_owner_mailing(rows, max_concurrency=2))
    res["enrich_stats"] = stats
    got = [li for li in rows if eom.has_mailing(li)]
    res["rows_with_mailing"] = len(got)
    score_board(rows, previous_path=Path("/nonexistent"), today=date.today(), leave_scored_sources=())
    res["tier_after"] = tiers(rows)
    ab = collections.Counter()
    for li in rows:
        ds = (li.raw or {}).get("distress_stack") or {}
        if ds.get("tier") in ("HOT", "WARM"):
            ab[(tuple(ds.get("signals") or [])[:2], ds.get("absentee"))] += 1
    diag = collections.Counter()
    for li in rows:
        om = (li.raw or {}).get("owner_mailing")
        if isinstance(om, dict) and om.get("absentee"):
            ds = (li.raw or {}).get("distress_stack") or {}
            diag[(tuple(ds.get("signals") or [])[:2], ds.get("score"), ds.get("absentee"), ds.get("non_attribute"),
                  ds.get("contactable"), ds.get("absentee_unknown"), ds.get("tier"))] += 1
    res["absentee_row_diag"] = [f"{k}={v}" for k, v in diag.most_common(8)]
    res["promoted_by_signal"] = {f"{k[0]}|absentee={k[1]}": v for k, v in ab.most_common(8)}
    return res


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    cap = int(sys.argv[sys.argv.index("--max") + 1]) if "--max" in sys.argv else 0
    args = [a for a in args if ":" in a]
    db = sqlite3.connect(f"file:{ROOT / 'board.db'}?mode=ro", uri=True, timeout=60)
    out = []
    for a in args:
        st, co = a.split(":", 1)
        r = run_county(db, st, co, cap)
        print(json.dumps(r, default=str), flush=True)
        out.append(r)
    (ROOT / "data/county_gap_dryrun.json").write_text(json.dumps(out, default=str, indent=1))


if __name__ == "__main__":
    main()
