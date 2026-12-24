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


def cleared(raw: dict, today: date, shared: tuple[int, int], roll: dict | None = None) -> dict:
    """{raw key: new value or DELETE_RAW_FIELD} for one proven row. `roll` (--roll-backed): the
    roll row that states the bill; the note then goes in raw.tax_owed_removed."""
    after = copy.deepcopy(raw)
    to = after.pop("tax_owed")
    T.drop_derived_tax(after, drop_owed=True)
    gone = sorted(k for k in raw if k not in after)
    removed = {"date": today.isoformat(), "balance": to.get("balance"), "year": to.get("year"), "keys": gone,
               "why": f"the withdrawn parcel's bill, on {shared[0]} rows of {shared[1]} owners"}
    out = {k: DELETE_RAW_FIELD for k in gone}
    if roll is None:
        note = dict(after[NOTE])
        note["tax_removed"] = removed
        out[NOTE] = note
    elif roll.get("registry"):
        removed["why"] = (f"no source: a lien-agent filing states no tax amount and nothing on the row states "
                          f"this one; the same figure sat on {shared[0]} registry rows of {shared[1]} owners")
        removed["removed_balance"] = removed.pop("balance")
        removed["removed_year"] = removed.pop("year")
        out[ROLL_NOTE] = removed
    else:
        removed["why"] = (f"another parcel's bill: the county roll states it for parcel {roll['parcel']} "
                          f"(board row {roll['id']}); it sat on {shared[0]} rows of {shared[1]} other owners")
        # A top-level block named *tax* with a "balance" key is read back as the row's own tax by
        # enrichment_tax_owed's generic scan, so this note never uses that key (or "year").
        removed["removed_balance"] = removed.pop("balance")
        removed["removed_year"] = removed.pop("year")
        out[ROLL_NOTE] = removed
    return out


ROLL_NOTE = "tax_owed_removed"


def roll_backed(conn, spec: str):
    """--roll-backed 'ST,County,balance,roll row id': (roll, {id: (key, row)}, {id: why left}).
    The roll row must state the balance in a block of its own; a row is proven when it carries the
    same balance with nothing on it stating it, on another parcel and under another owner."""
    st, county, bal, rid = [x.strip() for x in spec.split(",")]
    bal = round(float(bal), 2)
    rk, rst, rco, rsrc, rpid, rdoc = conn.execute(
        "select dedupe_key, state, county, source, parcel_id, doc from listings where id=?", (int(rid),)).fetchone()
    rrow = json.loads(rdoc)
    if (rst, rco) != (st, county) or not rpid or not stated_elsewhere(rrow.get("raw") or {}, bal):
        raise SystemExit(f"REFUSED: row {rid} is not a {county} row with a parcel whose own blocks state {bal}")
    roll = {"id": int(rid), "parcel": rpid, "owner": owner_key(rrow)}
    ok, left = {}, {}
    for i, key, src, pid, doc in conn.execute(
            "select id, dedupe_key, source, parcel_id, doc from listings where state=? and county=? and "
            "json_extract(doc,'$.raw.tax_owed.balance')=?", (st, county, bal)):
        row = json.loads(doc)
        for k, v in (("state", st), ("county", county), ("source", src), ("parcel_id", pid)):
            row.setdefault(k, v)
        raw = row.get("raw") or {}; to = raw.get("tax_owed") or {}
        if i == roll["id"]:
            continue
        if to.get("basis") != "own_record" or to.get("kind") not in T._PROPERTY_OWED_KINDS:
            left[i] = "balance is not an own-record property-tax balance"
        elif T._owed_backed(raw) or stated_elsewhere(raw, bal) or stated_elsewhere({k: v for k, v in row.items() if k != "raw"}, bal):
            left[i] = "a block on the row states the balance"
        elif pid and T.same_id(T.norm_id(pid), T.norm_id(rpid)):
            left[i] = "same parcel as the roll row"
        elif owner_key(row) and owner_key(row) == roll["owner"]:
            left[i] = "same owner as the roll row"
        else:
            ok[i] = (key, row)
    owners = {owner_key(r) for _, r in ok.values() if owner_key(r)}
    if len(ok) < MIN_ROWS or len(owners) < MIN_OWNERS:
        left.update({i: f"balance shared by {len(ok)} row(s) of {len(owners)} owner(s): too few to prove" for i in ok})
        ok = {}
    return roll, ok, left, (len(ok), len(owners))


def registry_unsourced(conn, spec: str, ledger=None):
    """--registry-unsourced 'ST,County,balance': ({id: (key, row)}, {id: why left}, (rows, owners)).
    Lien-agent registry rows (a construction notice: the filing cannot state a tax amount) that
    carry this balance as their own record with nothing on the row stating it, while the same
    figure sits on rows of several other owners. A row the county has answered for (a decisive
    tax answer in the verification ledger) is left."""
    st, county, bal = [x.strip() for x in spec.split(",")]
    bal = round(float(bal), 2)
    ok, left = {}, {}
    for i, key, src, pid, doc in conn.execute(
            "select id, dedupe_key, source, parcel_id, doc from listings where state=? and county=? and "
            "json_extract(doc,'$.raw.tax_owed.balance')=?", (st, county, bal)):
        row = json.loads(doc)
        for k, v in (("state", st), ("county", county), ("source", src), ("parcel_id", pid)):
            row.setdefault(k, v)
        raw = row.get("raw") or {}; to = raw.get("tax_owed") or {}
        if "liensnc" not in str(src) or not isinstance(raw.get("liensnc"), dict):
            left[i] = "not a lien-agent registry row"
        elif to.get("basis") != "own_record" or to.get("kind") not in T._PROPERTY_OWED_KINDS:
            left[i] = "balance is not an own-record property-tax balance"
        elif T._owed_backed(raw) or stated_elsewhere(raw, bal) or stated_elsewhere({k: v for k, v in row.items() if k != "raw"}, bal):
            left[i] = "a block on the row states the balance"
        elif ledger is not None and ((ledger.find_row(row)[1] or {}).get("latest") or {}).get("verdict") in ("confirmed", "stale", "refuted"):
            left[i] = "the county has answered for this row (verification ledger)"
        else:
            ok[i] = (key, row)
    owners = {owner_key(r) for _, r in ok.values() if owner_key(r)}
    if len(ok) < MIN_ROWS or len(owners) < REGISTRY_MIN_OWNERS:
        left.update({i: f"balance shared by {len(ok)} row(s) of {len(owners)} owner(s): too few to prove" for i in ok})
        ok = {}
    return ok, left, (len(ok), len(owners))


#: --registry-unsourced: one owner filing several notices can carry one real bill on every row,
#: so the figure must sit on rows of at least this many different owners
REGISTRY_MIN_OWNERS = 5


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
    ap.add_argument("--roll-backed", action="append", default=[], metavar="ST,County,balance,roll_row_id",
                    help="instead of the withdrawn-parcel scan: clear this balance from rows that carry it "
                         "while the named roll row states it for another parcel and owner (repeatable)")
    ap.add_argument("--registry-unsourced", action="append", default=[], metavar="ST,County,balance",
                    help="instead: clear this balance from lien-agent registry rows that carry it with "
                         "nothing stating it, when rows of 5+ owners share it (repeatable)")
    args = ap.parse_args()
    today = date.fromisoformat(args.today) if args.today else date.today()
    ro = sqlite3.connect(f"file:{board_db.db_path()}?mode=ro", uri=True)
    groups = defaultdict(list); rows = {}; left = {}; rolls = {}
    if args.registry_unsourced:
        from foreclosure_scraper.verification import ledger as L
        led = L.Ledger.load("tax_lien", strict=False)
        ok = set()
        for spec in args.registry_unsourced:
            good, bad, shared = registry_unsourced(ro, spec, led)
            g = (spec.split(",")[0].strip(), spec.split(",")[1].strip().lower(), "none (registry rows)", round(float(spec.split(",")[2]), 2))
            rolls[g] = {"registry": True}
            for i, (key, row) in good.items():
                groups[g].append((i, owner_key(row))); rows[i] = (key, row, g); ok.add(i)
            for i, why in bad.items():
                left[i] = why; rows[i] = ("", {"county": g[1], "source": ""}, None)
    elif args.roll_backed:
        ok = set()
        for spec in args.roll_backed:
            roll, good, bad, shared = roll_backed(ro, spec)
            g = ("", roll["parcel"].split()[0], f"roll row {roll['id']}", spec.split(",")[2].strip())
            g = (spec.split(",")[0].strip(), spec.split(",")[1].strip().lower(), roll["parcel"], round(float(spec.split(",")[2]), 2))
            rolls[g] = roll
            for i, (key, row) in good.items():
                groups[g].append((i, owner_key(row))); rows[i] = (key, row, g); ok.add(i)
            for i, why in bad.items():
                left[i] = why; rows[i] = ("", {"county": g[1], "source": ""}, None)
    else:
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
        patch = cleared(row["raw"], today, (len(members), len({o for _, o in members if o})), rolls.get(g))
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
            n["block " + k + (" (note added)" if k in (NOTE, ROLL_NOTE) else " removed")] += 1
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
    up = REPO / "data/undo" / f"borrowed_{'registry' if args.registry_unsourced else 'roll_backed' if args.roll_backed else 'fallback'}_tax_undo_{today.isoformat()}_{len(plan)}.jsonl"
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
        noted = isinstance(raw.get(ROLL_NOTE), dict) if ROLL_NOTE in plan[i]["raw"] else isinstance((raw.get(NOTE) or {}).get("tax_removed"), dict)
        v["stored as planned" if gone and noted else "DIFFERENT"] += 1
    print("read back:", dict(v))
    return 0 if not v["DIFFERENT"] and not (r.get("stale") or r.get("not_found")) else 1


if __name__ == "__main__":
    raise SystemExit(main())
