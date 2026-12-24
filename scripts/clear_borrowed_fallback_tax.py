#!/usr/bin/env python3
"""Take another parcel's tax bill off rows that were once snapped to a geocoder fallback point.

enrichment_prior_correction withdrew the parcel a row had been given at a shared point (a county
seat or centroid: raw.parcel_withdrawn_fallback_point), but the tax balance looked up BY that
parcel stayed behind as raw.tax_owed, so one parcel's bill sits on many unrelated owners' rows.

A row is cleared only when every one of these holds (proven()):
  - the row carries parcel_withdrawn_fallback_point naming the withdrawn parcel;
  - raw.tax_owed is a property-tax balance marked own_record (the label enrich_tax_owed gives
    any balance it reads or carries forward, under the row's own source);
  - nothing on the row outside the pipeline's own computed blocks states that balance: it is
    carried forward, with no source record behind it;
  - the row's parcel id today is not the withdrawn parcel;
  - the same balance for the same withdrawn parcel sits on 3 or more such rows naming 2 or more
    different owners.
Everything else that has a withdrawn parcel and a tax balance is listed, not touched.

Cleared: raw.tax_owed and what was derived from it (tax_binding.drop_derived_tax). The row, its
county and its keys stay. What was removed is noted inside parcel_withdrawn_fallback_point as
tax_removed. Scores and tiers are not recomputed here. Dry run by default; --apply writes by row
id (run it through scripts/with_board_lock.sh), undo file first (one line per row and block), then
reads back.

  scripts/clear_borrowed_fallback_tax.py
  scripts/with_board_lock.sh borrowed_tax --wait 900 -- .venv/bin/python scripts/clear_borrowed_fallback_tax.py --apply
"""
from __future__ import annotations

import argparse
import copy
import json
import re
import sqlite3
import sys
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))

from foreclosure_scraper import board_db  # noqa: E402
from foreclosure_scraper import tax_binding as T  # noqa: E402
from foreclosure_scraper.board_db import DELETE_RAW_FIELD  # noqa: E402

NOTE = "parcel_withdrawn_fallback_point"
MIN_ROWS, MIN_OWNERS = 3, 2
#: raw keys the pipeline computes FROM tax_owed (or from the scores built on it): the balance
#: showing up inside one of these is not a source stating it
COMPUTED = frozenset({"tax_owed", "amount_owed", "fullmer", "calc", "equity", "derived_signals", "distress_stack",
                      "signal_stack", "corroboration", "outreach", "call_ready", "data_quality", "strategy_fit",
                      "intent_score", "grade", NOTE, *T.DERIVED_AGING_KEYS})


def stated_elsewhere(raw: dict, bal: float) -> bool:
    """Any value anywhere on the row, outside what the pipeline computes, equals the balance."""
    def walk(o) -> bool:
        if isinstance(o, dict):
            return any(walk(v) for v in o.values())
        if isinstance(o, list):
            return any(walk(v) for v in o)
        if isinstance(o, bool) or o is None:
            return False
        try:
            return round(float(str(o).replace("$", "").replace(",", "")), 2) == bal
        except ValueError:
            return False
    return any(walk(v) for k, v in raw.items() if k not in COMPUTED)


def owner_key(row: dict) -> str:
    return re.sub(r"[^a-z0-9]", "", str(row.get("owner_name") or row.get("defendant") or "").lower())


def candidate(row: dict):
    """(group key, None) for a row that may carry a withdrawn parcel's bill, else (None, why not);
    (None, None) for a row this script has nothing to say about."""
    raw = row.get("raw") if isinstance(row.get("raw"), dict) else {}
    fb, to = raw.get(NOTE), raw.get("tax_owed")
    if not isinstance(fb, dict) or not fb.get("parcel_id") or not isinstance(to, dict):
        return None, None
    if not isinstance(to.get("balance"), (int, float)):
        return None, None
    # enrich_tax_owed stamps every balance it reads or carries forward as own_record under the
    # ROW's source, so a court or registry row's label says nothing about where the bill came from
    if to.get("basis") != "own_record" or to.get("kind") not in T._PROPERTY_OWED_KINDS:
        return None, "balance is not an own-record property-tax balance"
    if T._owed_backed(raw) or stated_elsewhere(raw, round(float(to["balance"]), 2)) \
            or stated_elsewhere({k: v for k, v in row.items() if k != "raw"}, round(float(to["balance"]), 2)):
        return None, "a block on the row states the balance"
    pid = T.norm_id(row.get("parcel_id"))
    if pid and T.same_id(pid, T.norm_id(fb["parcel_id"])):
        return None, "the row's parcel is the withdrawn parcel"
    return (str(row.get("state") or ""), T.county_key(row.get("county")), str(fb["parcel_id"]),
            round(float(to["balance"]), 2)), None


def proven(groups: dict) -> tuple[set, dict]:
    """groups: key -> [(id, owner key)]. Returns (ids proven, id -> why not for the rest)."""
    ok, no = set(), {}
    for members in groups.values():
        owners = {o for _, o in members if o}
        if len(members) >= MIN_ROWS and len(owners) >= MIN_OWNERS:
            ok.update(i for i, _ in members)
        else:
            why = f"balance shared by {len(members)} row(s) of {len(owners)} owner(s): too few to prove"
            no.update({i: why for i, _ in members})
    return ok, no


def cleared(raw: dict, today: date, shared: tuple[int, int]) -> dict:
    """{raw key: new value or DELETE_RAW_FIELD} for one proven row."""
    after = copy.deepcopy(raw)
    to = after.pop("tax_owed")
    T.drop_derived_tax(after, drop_owed=True)
    gone = sorted(k for k in raw if k not in after)
    note = dict(after[NOTE])
    note["tax_removed"] = {"date": today.isoformat(), "balance": to.get("balance"), "year": to.get("year"),
                           "keys": gone, "why": f"the withdrawn parcel's bill, on {shared[0]} rows of {shared[1]} owners"}
    out = {k: DELETE_RAW_FIELD for k in gone}
    out[NOTE] = note
    return out


def scan(conn):
    last = 0
    while True:
        rows = conn.execute("select id, dedupe_key, state, county, source, parcel_id, doc from listings "
                            "where id > ? and doc like ? order by id limit 4000", (last, f'%"{NOTE}"%')).fetchall()
        if not rows:
            return
        last = rows[-1][0]
        for i, key, st, co, src, pid, doc in rows:
            row = json.loads(doc)
            for k, v in (("state", st), ("county", co), ("source", src), ("parcel_id", pid)):
                row.setdefault(k, v)
            yield i, key, row


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--today", help="YYYY-MM-DD (default today)")
    ap.add_argument("--list", action="store_true", help="print the ids left alone, with the reason")
    args = ap.parse_args()
    today = date.fromisoformat(args.today) if args.today else date.today()
    ro = sqlite3.connect(f"file:{board_db.db_path()}?mode=ro", uri=True)
    groups = defaultdict(list); rows = {}; left = {}
    for i, key, row in scan(ro):
        g, why = candidate(row)
        if g is None:
            if why:
                left[i] = why; rows[i] = (key, row, None)
            continue
        groups[g].append((i, owner_key(row))); rows[i] = (key, row, g)
    ok, no = proven(groups); left.update(no)
    n = Counter(); plan = {}; undo = []
    for i in sorted(ok):
        key, row, g = rows[i]
        members = groups[g]
        patch = cleared(row["raw"], today, (len(members), len({o for _, o in members if o})))
        plan[i] = {"_expect_key": key, "raw": patch}
        for k in patch:
            undo.append({"id": i, "key": key, "block": k, "before": row["raw"].get(k)})
        ds = row["raw"].get("distress_stack") or {}
        sig = sorted({str(s.get("signal") if isinstance(s, dict) else s) for s in (ds.get("signals") or [])})
        n[f"county {g[1]} parcel {g[2]} balance {g[3]}: {len(members)} rows, {len({o for _, o in members if o})} owners"] += 1
        n["tier now " + str(ds.get("tier"))] += 1
        n["scored signals now: " + (", ".join(sig) or "none")] += 1
        n["source " + str(row.get("source")).split(".")[-1]] += 1
        for k in patch:
            n["block " + k + (" (note added)" if k == NOTE else " removed")] += 1
    print(("APPLY" if args.apply else "DRY RUN"), "as of", today, "| rows proven", len(plan), "| left alone", len(left))
    for k, v in sorted(n.items()):
        print(f"  {v:6,d}  {k}")
    for why, c in Counter(left.values()).most_common():
        print(f"  left: {c:6,d}  {why}")
    if args.list:
        for i in sorted(left):
            key, row, _ = rows[i]
            print("   ", i, row.get("county"), str(row.get("source")).split(".")[-1], "|", left[i])
    if not args.apply or not plan:
        return 0
    from foreclosure_scraper.web_artifact import patch_rows_by_id
    up = REPO / "data/undo" / f"borrowed_fallback_tax_undo_{today.isoformat()}_{len(plan)}.jsonl"
    up.parent.mkdir(parents=True, exist_ok=True)
    if up.exists():
        print("undo file exists, refusing:", up); return 2
    with open(up, "w") as fh:
        for u in undo:
            fh.write(json.dumps(u, default=str) + "\n")
    if sum(1 for _ in open(up)) != len(undo):
        print("undo file is short, nothing written"); return 2
    print("undo written:", up, "| lines", len(undo))
    r = patch_rows_by_id(plan, {"borrowed_fallback_tax": f"{len(plan)} ids"}, docs_dir=REPO / "docs")
    print("patched:", {k: r.get(k) for k in ("applied", "stale", "not_found")})
    conn = board_db.connect(); conn.execute("PRAGMA wal_checkpoint(TRUNCATE)"); conn.close()
    ro2 = sqlite3.connect(f"file:{board_db.db_path()}?mode=ro", uri=True); v = Counter()
    for i in sorted(plan):
        raw = json.loads(ro2.execute("select doc from listings where id=?", (i,)).fetchone()[0]).get("raw") or {}
        gone = all(k not in raw for k, val in plan[i]["raw"].items() if val is DELETE_RAW_FIELD)
        v["stored as planned" if gone and isinstance((raw.get(NOTE) or {}).get("tax_removed"), dict) else "DIFFERENT"] += 1
    print("read back:", dict(v))
    return 0 if not v["DIFFERENT"] and not (r.get("stale") or r.get("not_found")) else 1


if __name__ == "__main__":
    raise SystemExit(main())
