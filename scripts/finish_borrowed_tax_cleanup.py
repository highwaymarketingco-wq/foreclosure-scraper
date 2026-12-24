#!/usr/bin/env python3
"""Second half of scripts/clear_borrowed_fallback_tax.py: take the borrowed balance out of the
fields that were computed from it, on the same rows. Dry run by default; --apply writes by row id
(run it through scripts/with_board_lock.sh), undo file first, then reads back.

Rows: the ids in --undo (the first pass's undo file) plus --extra-id rows of the same groups whose
copy also sat in judgment_amount (their tax_owed, judgment_amount and the amount_owed built from
it are removed here, with the note the first pass leaves).

Per row, only where the removed balance is still what the field holds:
  fullmer      tax_arrears and years_delinquent set to null, their points and flags taken out,
               rank lowered by exactly those points (rank is the sum of `why`; a row where it is
               not is left and counted);
  call_ready   rank lowered by the points call_ready.rank gave for that balance and its year
               (skipped where the county check, not the balance, fed the rank);
  equity       removed where payoff_source is amount_owed:tax_owed, with the lien_to_value
               derived from that payoff;
  note         the tax_removed wording for --unsourced balances (a balance some other parcel's
               own record states, so "the withdrawn parcel's bill" is not established).
--signal-stack (run AFTER the score write): recorded_debt leaves signal_stack where the row's
distress_stack no longer has it.

calc (max bid lowered by the debt) is NOT touched: it is listed, a valuation re-run rebuilds it.
"""
from __future__ import annotations

import argparse
import copy
import json
import sqlite3
import sys
from collections import Counter
from datetime import date
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))

from foreclosure_scraper import board_db  # noqa: E402
from foreclosure_scraper import tax_binding as T  # noqa: E402
from foreclosure_scraper.board_db import DELETE_RAW_FIELD  # noqa: E402

NOTE = "parcel_withdrawn_fallback_point"
FULLMER_WHY = ("arrears_stated", "delinq_early", "delinq_ripe")
FULLMER_FLAGS = ("tax_arrears_known", "delinquent_1yr_early", "delinquent_2yr_plus")
UNSOURCED_WHY = "borrowed balance, source not established"


def arrears_points(total) -> int:
    """call_ready.rank's points for an unconfirmed fullmer.tax_arrears."""
    from foreclosure_scraper.fullmer_rank import ARREARS_PRODUCTION_FILTER
    t = float(total or 0)
    return 15 if t >= ARREARS_PRODUCTION_FILTER else 10 if t >= 5000 else 6 if t >= 1000 else 3 if t >= 500 else 0


def years_points(years, state) -> int:
    from foreclosure_scraper.fullmer_rank import delinq_ripeness_points
    if not isinstance(years, (int, float)) or not years:
        return 0
    return delinq_ripeness_points(float(min(years, 4)), state) if years >= 2 else 8


def fix_fullmer(fm: dict, bal: float):
    """(new fullmer, why not) for a fullmer block that still holds the balance."""
    if not isinstance(fm, dict) or not isinstance(fm.get("tax_arrears"), (int, float)) \
            or round(float(fm["tax_arrears"]), 2) != bal:
        return None, None
    return _strip(fm)


def _strip(fm: dict):
    why = fm.get("why") if isinstance(fm.get("why"), dict) else {}
    if fm.get("rank") != min(100, sum(why.values())):      # fullmer_rank caps the rank at 100
        return None, "fullmer rank is not the sum of its points"
    out = copy.deepcopy(fm)
    out["tax_arrears"] = None
    out["years_delinquent"] = None
    if "two_year_plus" in out:
        out["two_year_plus"] = False
    out["why"] = {k: v for k, v in why.items() if k not in FULLMER_WHY}
    out["flags"] = [f for f in (fm.get("flags") or []) if f not in FULLMER_FLAGS]
    out["rank"] = min(100, sum(out["why"].values()))
    return out, None


def fix_fullmer_residual(fm: dict, raw: dict):
    """A fullmer block this script already took the balance out of, which still holds the points,
    flag or two-year mark of the borrowed bill's years. Left alone when the row has a two-year
    record of its own (raw.two_year_delinquent) or a tax balance again."""
    if not isinstance(fm, dict) or fm.get("tax_arrears") is not None or fm.get("years_delinquent") is not None:
        return None, None
    why = fm.get("why") if isinstance(fm.get("why"), dict) else {}
    if not (set(why) & set(FULLMER_WHY) or set(fm.get("flags") or []) & set(FULLMER_FLAGS) or fm.get("two_year_plus")):
        return None, None
    tyd = raw.get("two_year_delinquent")
    if isinstance(raw.get("tax_owed"), dict) or (isinstance(tyd, dict) and tyd.get("is_two_year_plus")):
        return None, "delinquency points kept: the row has a tax record of its own"
    return _strip(fm)


def fix_call_ready(cr: dict, fm_old: dict, state) -> dict | None:
    if not isinstance(cr, dict) or not isinstance(cr.get("rank"), int):
        return None
    if (cr.get("facts") or {}).get("tax_verdict") == "confirmed":
        return None
    drop = arrears_points(fm_old.get("tax_arrears")) + years_points(fm_old.get("years_delinquent"), state)
    if not drop:
        return None
    out = copy.deepcopy(cr)
    out["rank"] = max(0, cr["rank"] - drop)
    return out


def fix_signal_stack(ss: dict, ds: dict) -> dict | None:
    from foreclosure_scraper.enrichment_lead_signals import _category_of
    if not isinstance(ss, dict) or "recorded_debt" not in (ss.get("signals") or []):
        return None
    if "recorded_debt" in ((ds or {}).get("signals") or []):
        return None
    out = copy.deepcopy(ss)
    out["signals"] = [s for s in ss["signals"] if s != "recorded_debt"]
    still = {_category_of(s) for s in out["signals"]}
    out["categories"] = [c for c in (ss.get("categories") or []) if c in still]
    out["count"] = min(int(ss.get("count") or 0), len(out["categories"]))
    return out


def fix_roll_note(note):
    """raw.tax_owed_removed written with "balance" / "year" keys: enrichment_tax_owed's generic scan
    reads a *tax* block's "balance" as the row's own balance and would stamp it again. Same note,
    keys renamed; None when there is nothing to rename."""
    if not isinstance(note, dict) or not ({"balance", "year"} & set(note)):
        return None
    return {{"balance": "removed_balance", "year": "removed_year"}.get(k, k): v for k, v in note.items()}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--undo", required=True, help="the first pass's undo file (ids and the balance removed)")
    ap.add_argument("--extra-id", type=int, action="append", default=[])
    ap.add_argument("--unsourced", type=float, action="append", default=[])
    ap.add_argument("--signal-stack", action="store_true")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--today")
    args = ap.parse_args()
    today = date.fromisoformat(args.today) if args.today else date.today()
    bal = {}
    for line in open(args.undo):
        u = json.loads(line)
        if u["block"] == "tax_owed":
            bal[u["id"]] = round(float(u["before"]["balance"]), 2)
    ro = sqlite3.connect(f"file:{board_db.db_path()}?mode=ro", uri=True)
    n = Counter(); plan = {}; undo = []; calc_ids = []
    for i in sorted(set(bal) | set(args.extra_id)):
        if args.signal_stack:
            bal.setdefault(i, 0.0)
        key, st, doc = ro.execute("select dedupe_key, state, doc from listings where id=?", (i,)).fetchone()
        row = json.loads(doc); raw = row.get("raw") or {}
        patch: dict = {}; top: dict = {}
        if args.signal_stack:
            ss = fix_signal_stack(raw.get("signal_stack"), raw.get("distress_stack"))
            if ss is not None:
                patch["signal_stack"] = ss; n["signal_stack: recorded_debt taken out"] += 1
        else:
            if i in args.extra_id and i not in bal:
                to = raw.get("tax_owed"); fb = raw.get(NOTE)
                if not (isinstance(to, dict) and isinstance(fb, dict) and to.get("basis") == "own_record"):
                    print("REFUSED extra id", i, "has no own-record balance on a withdrawn parcel"); return 2
                b = round(float(to["balance"]), 2)
                peers = sum(1 for j, v in bal.items() if v == b)
                if peers < 3 or row.get("judgment_amount") is None or round(float(row["judgment_amount"]), 2) != b:
                    print("REFUSED extra id", i, "is not a judgment_amount copy of a cleared group's balance"); return 2
                bal[i] = b
                after = copy.deepcopy(raw); after.pop("tax_owed"); T.drop_derived_tax(after, drop_owed=True)
                ao = after.get("amount_owed")
                if isinstance(ao, dict) and isinstance(ao.get("value"), (int, float)) and round(float(ao["value"]), 2) == b:
                    after.pop("amount_owed")
                gone = sorted(k for k in raw if k not in after)
                for k in gone:
                    patch[k] = DELETE_RAW_FIELD
                note = dict(fb)
                note["tax_removed"] = {"date": today.isoformat(), "balance": b, "year": to.get("year"),
                                       "keys": gone + ["judgment_amount"],
                                       "why": f"the withdrawn parcel's bill, also copied into judgment_amount; on {peers + 1} rows"}
                patch[NOTE] = note; top["judgment_amount"] = None
                n["extra row: balance, its amount_owed and judgment_amount removed"] += 1
            b = bal[i]
            fb = patch.get(NOTE) or raw.get(NOTE)
            if b in [round(x, 2) for x in args.unsourced] and isinstance(fb, dict) and isinstance(fb.get("tax_removed"), dict) \
                    and not str(fb["tax_removed"].get("why", "")).startswith(UNSOURCED_WHY):
                note = copy.deepcopy(fb)
                tail = str(note["tax_removed"].get("why", "")).split(",", 1)
                note["tax_removed"]["why"] = UNSOURCED_WHY + ("," + tail[1] if len(tail) > 1 else "")
                patch[NOTE] = note; n["note reworded: source not established"] += 1
            fm_old = raw.get("fullmer") if isinstance(raw.get("fullmer"), dict) else {}
            fm, why = fix_fullmer(fm_old, b)
            if why:
                n["left: " + why] += 1
            if fm is None and not why:
                fm, why = fix_fullmer_residual(fm_old, raw)
                if why:
                    n["left: " + why] += 1
                if fm is not None:
                    patch["fullmer"] = fm; n["fullmer: leftover years points, flag and two-year mark taken out"] += 1
            elif fm is not None:
                patch["fullmer"] = fm; n["fullmer: balance, its years, points and flags taken out"] += 1
                cr = fix_call_ready(raw.get("call_ready"), fm_old, st)
                if cr is not None:
                    patch["call_ready"] = cr; n[f"call_ready rank lowered by {raw['call_ready']['rank'] - cr['rank']}"] += 1
            eq = raw.get("equity")
            if isinstance(eq, dict) and eq.get("payoff_source") == "amount_owed:tax_owed":
                patch["equity"] = DELETE_RAW_FIELD; n["equity removed (payoff was the borrowed balance)"] += 1
                dsig = raw.get("derived_signals")
                if isinstance(dsig, dict) and "lien_to_value" in dsig:
                    rest = {k: v for k, v in dsig.items() if k != "lien_to_value"}
                    patch["derived_signals"] = rest if rest else DELETE_RAW_FIELD
                    n["lien_to_value removed"] += 1
            if any("actual debt (Delinquent property tax owed)" in str(x) for x in ((raw.get("calc") or {}).get("notes") or [])):
                calc_ids.append(i)
        if not args.signal_stack:
            nt = fix_roll_note(raw.get("tax_owed_removed"))
            if nt is not None:
                patch["tax_owed_removed"] = nt; n["note keys renamed (balance and year would be read back as the row's own tax)"] += 1
        if not patch and not top:
            continue
        plan[i] = {"_expect_key": key, "raw": patch, **top}
        for k in patch:
            undo.append({"id": i, "key": key, "block": k, "before": raw.get(k)})
        for k in top:
            undo.append({"id": i, "key": key, "block": "TOP:" + k, "before": row.get(k)})
    print(("APPLY" if args.apply else "DRY RUN"), "| rows read", len(bal), "| rows to write", len(plan))
    for k, v in sorted(n.items()):
        print(f"  {v:6,d}  {k}")
    if calc_ids:
        print(f"  calc lowered a max bid by the borrowed debt, NOT changed here: {len(calc_ids)} rows: {calc_ids}")
    if not args.apply or not plan:
        return 0
    from foreclosure_scraper.web_artifact import patch_rows_by_id
    tag = "signal_stack" if args.signal_stack else "derived"
    up = REPO / "data/undo" / f"borrowed_fallback_tax_{tag}_undo_{today.isoformat()}_{len(plan)}.jsonl"
    if up.exists():
        print("undo file exists, refusing:", up); return 2
    with open(up, "w") as fh:
        for u in undo:
            fh.write(json.dumps(u, default=str) + "\n")
    if sum(1 for _ in open(up)) != len(undo):
        print("undo file is short, nothing written"); return 2
    print("undo written:", up, "| lines", len(undo))
    r = patch_rows_by_id(plan, {f"borrowed_fallback_tax_{tag}": f"{len(plan)} ids"}, docs_dir=REPO / "docs")
    print("patched:", {k: r.get(k) for k in ("applied", "stale", "not_found")})
    conn = board_db.connect(); conn.execute("PRAGMA wal_checkpoint(TRUNCATE)"); conn.close()
    ro2 = sqlite3.connect(f"file:{board_db.db_path()}?mode=ro", uri=True); v = Counter()
    for i, p in plan.items():
        row = json.loads(ro2.execute("select doc from listings where id=?", (i,)).fetchone()[0]); raw = row.get("raw") or {}
        ok = all((k not in raw) if val is DELETE_RAW_FIELD else (raw.get(k) == val) for k, val in p["raw"].items())
        ok = ok and all(row.get(k) == val for k, val in p.items() if k not in ("_expect_key", "raw"))
        v["stored as planned" if ok else "DIFFERENT"] += 1
    print("read back:", dict(v))
    return 0 if not v["DIFFERENT"] and not (r.get("stale") or r.get("not_found")) else 1


if __name__ == "__main__":
    raise SystemExit(main())
