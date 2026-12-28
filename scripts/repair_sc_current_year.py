#!/usr/bin/env python3
"""Take South Carolina bills that were not late yet out of stored tax verdicts and rows
(sc_current_year). The sold-at-tax-sale fact stays; only year lists and amounts change.

Board rows (default) and, with --ledger, the tax_lien verification ledger. Dry run by default:
counts only, nothing written. --apply writes by row id under the board lock (run it through
scripts/with_board_lock.sh), undo file first, then reads back. --undo FILE puts the old values
back (dry run unless --apply). No request is made to any county.

  BOARD_DB=/path/board.db scripts/repair_sc_current_year.py              # dry run, board
  scripts/repair_sc_current_year.py --ledger                             # dry run, ledger
  scripts/with_board_lock.sh sc_current_year --wait 900 -- .venv/bin/python scripts/repair_sc_current_year.py --apply
  .venv/bin/python scripts/repair_sc_current_year.py --ledger --apply    # with no sweep running
  ... --undo data/undo/<file>.jsonl --apply      (add --ledger for a ledger undo file)

Not recomputed here: scores, tiers and ranks (the next scoring pass reads the repaired values).
"""
from __future__ import annotations

import argparse
import copy
import json
import sqlite3
import sys
from collections import Counter
from datetime import date, datetime
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))

from foreclosure_scraper import board_db  # noqa: E402
from foreclosure_scraper import sc_current_year as C  # noqa: E402
from foreclosure_scraper import tax_binding as TB  # noqa: E402
from foreclosure_scraper.board_db import DELETE_RAW_FIELD  # noqa: E402

BATCH = 2000
ROLL_SOURCE = "counties_sc.qpaybill_delinquent_roll"
_ABSENT = object()


def _fix_verified_owed(row: dict, raw: dict, records: list, today: date, n: Counter) -> None:
    """raw.tax_owed written from a county check that listed a bill not late when read."""
    to = raw.get("tax_owed")
    kind, trimmed = C.clean_stored_owed(to, today)
    if kind == "same":
        return
    if kind == "gone":
        C.drop_stored_owed(raw)
        n["balance removed (it was only the not-late bill)"] += 1
        return
    from foreclosure_scraper.enrichment_amount_owed import _tax_owed_promotion
    from foreclosure_scraper.enrichment_tax_owed import BIG_TAX_BALANCE
    rec = next((r for r in records if isinstance(r, dict) and r.get("signal") == "tax_lien"
                and r.get("verdict") == "confirmed" and r.get("checked_at") == to.get("checked_at")),
               None)
    view = dict(row, raw=raw)
    new = TB.verified_tax_owed(view, rec) if rec is not None else None
    if new is None:
        raw["tax_owed"] = trimmed
        n["balance years trimmed, amount left (no matching check on the row)"] += 1
        return
    had_note = "tax_county_check" in raw
    TB._apply_verified(view, raw, new, rec, _tax_owed_promotion, BIG_TAX_BALANCE)
    ao = raw.get("amount_owed")
    if isinstance(ao, dict) and ao.get("source") == "tax_owed" \
            and ao.get("value") != new["balance"]:
        raw.pop("amount_owed", None)
    if had_note:
        raw["tax_county_check"] = TB.county_check_note(rec)
    n["balance and years recomputed"] += 1


def _fix_roll_blocks(raw: dict, today: date, n: Counter) -> None:
    """The qPayBill roll's own block and the multi-year block made from it."""
    q = raw.get("qpaybill_roll")
    if isinstance(q, dict):
        kept, early = C.split_years(q.get("years_unpaid"), today)
        if early:
            every = sorted({str(y) for y in [*(q.get("all_unpaid_years") or []),
                                             *(q.get("years_unpaid") or [])]})
            raw["qpaybill_roll"] = dict(q, years_unpaid=kept, all_unpaid_years=every,
                                        years_delinquent=len(kept), is_two_year_plus=len(kept) >= 2)
            n["roll block years trimmed"] += 1
    m = raw.get("multi_year_delinquent_tax")
    if isinstance(m, dict) and m.get("source") == ROLL_SOURCE:
        kept, early = C.split_years(m.get("years"), today)
        if early:
            out = dict(m, years=kept, years_delinquent=len(kept))
            if kept:
                out.update(first_year=min(kept), latest_year=max(kept), year=max(kept))
            raw["multi_year_delinquent_tax"] = out
            n["multi-year block years trimmed"] += 1


def repair_row(row: dict, today: date, n: Counter) -> dict:
    """The raw keys to change on one stored row: {key: new value, or DELETE_RAW_FIELD}. {} when
    the row is not South Carolina or holds nothing to repair. `row` is not modified."""
    if str(row.get("state") or "").upper() != "SC" or not isinstance(row.get("raw"), dict):
        return {}
    old = row["raw"]
    raw = copy.deepcopy(old)
    records = raw.get("verification")
    if isinstance(records, list):
        new = [C.clean_record(r, today) for r in records]
        for a, b in zip(records, new):
            if a is not b:
                n["verdict evidence trimmed"] += 1
                if a.get("verdict") != b.get("verdict"):
                    n[f"verdict confirmed -> unconfirmed ({b['evidence'].get('reason')})"] += 1
                note = raw.get("tax_county_check")
                if isinstance(note, dict) and note.get("checked_at") == b.get("checked_at"):
                    if b.get("verdict") == "confirmed":
                        raw["tax_county_check"] = TB.county_check_note(b)
                    else:
                        raw.pop("tax_county_check")
        raw["verification"] = records = new
    _fix_verified_owed(row, raw, records if isinstance(records, list) else [], today, n)
    _fix_roll_blocks(raw, today, n)
    changes = {k: v for k, v in raw.items() if old.get(k, _ABSENT) != v}
    changes.update({k: DELETE_RAW_FIELD for k in old if k not in raw})
    return changes


def undo_entry(row: dict, changes: dict) -> dict:
    """What puts `row` back: the old values, and the keys the repair adds."""
    old = row.get("raw") or {}
    return {"raw": {k: old[k] for k in changes if k in old},
            "absent": [k for k in changes if k not in old]}


def undo_patch(u: dict) -> dict:
    return {"_expect_key": u["key"],
            "raw": {**u["raw"], **{k: DELETE_RAW_FIELD for k in u.get("absent") or []}}}


def plan_board(conn, today: date):
    n = Counter(); plan: dict = {}; undo: list = []
    last = 0
    while True:
        rows = conn.execute("select id, dedupe_key, county, source, doc from listings "
                            "where id > ? and state='SC' order by id limit 4000", (last,)).fetchall()
        if not rows:
            return n, plan, undo
        last = rows[-1][0]
        for i, key, county, source, doc in rows:
            row = json.loads(doc)
            row.setdefault("state", "SC"); row.setdefault("county", county)
            row.setdefault("source", source)
            changes = repair_row(row, today, n)
            if not changes:
                continue
            n["rows to write"] += 1
            plan[i] = {"_expect_key": key, "raw": changes}
            undo.append({"id": i, "key": key, **undo_entry(row, changes)})


def _write_undo(name: str, entries: list) -> Path | None:
    up = REPO / "data/undo" / f"{name}_{datetime.now():%Y%m%dT%H%M%S}_{len(entries)}.jsonl"
    up.parent.mkdir(parents=True, exist_ok=True)
    with open(up, "x") as fh:
        for u in entries:
            fh.write(json.dumps(u) + "\n")
    with open(up) as fh:
        if sum(1 for _ in fh) != len(entries):
            print("undo file is short, nothing written")
            return None
    print("undo written:", up)
    return up


def write_board(plan: dict, docs: Path) -> int:
    from foreclosure_scraper.web_artifact import patch_rows_by_id
    ids = sorted(plan); tot = Counter()
    for a in range(0, len(ids), BATCH):
        part = {i: plan[i] for i in ids[a:a + BATCH]}
        r = patch_rows_by_id(part, {"sc_current_year": f"{len(part)} ids"}, docs_dir=docs)
        for k in ("applied", "stale", "not_found"):
            tot[k] += int(r.get(k) or 0)
        if tot["stale"] + tot["not_found"] > 50:
            print("STOP: stale or missing ids", dict(tot))
            return 1
    print("patched:", dict(tot))
    ro = sqlite3.connect(f"file:{board_db.db_path()}?mode=ro", uri=True); v = Counter()
    for a in range(0, len(ids), 900):
        part = ids[a:a + 900]
        for i, doc in ro.execute("select id, doc from listings where id in (%s)"
                                 % ",".join("?" * len(part)), part):
            raw = json.loads(doc).get("raw") or {}
            ok = all(k not in raw if x is DELETE_RAW_FIELD else raw.get(k) == x
                     for k, x in plan[i]["raw"].items())
            v["stored as planned" if ok else "DIFFERENT"] += 1
    print("read back:", dict(v))
    return 0 if not v["DIFFERENT"] else 1


def ledger_run(directory: Path, today: date, apply: bool, undo_file: str | None) -> int:
    from foreclosure_scraper.verification.ledger import Ledger
    led = Ledger.load("tax_lien", directory, strict=apply)
    n = Counter(); undo = []
    if undo_file:
        for line in open(undo_file):
            u = json.loads(line)
            e = led.rows.get(u["key"])
            if e is None or (e.get("latest") or {}).get("checked_at") != u["latest"].get("checked_at"):
                n["skipped (checked again since, or gone)"] += 1
                continue
            e["latest"] = u["latest"]
            n["entries to restore"] += 1
    else:
        for key, e in led.rows.items():
            lat = e.get("latest")
            new = C.clean_record(lat, today)
            if new is lat:
                continue
            n["entries to write"] += 1
            if new.get("verdict") != lat.get("verdict"):
                n[f"verdict confirmed -> unconfirmed ({new['evidence'].get('reason')})"] += 1
            undo.append({"key": key, "latest": lat})
            e["latest"] = new
    print(("APPLY" if apply else "DRY RUN"), "ledger", directory, "| entries", len(led.rows))
    for k, v in sorted(n.items()):
        print(f"  {v:8,d}  {k}")
    if not apply or not (n["entries to write"] or n["entries to restore"]):
        return 0
    if undo and _write_undo("sc_current_year_ledger_undo", undo) is None:
        return 2
    led.save()
    print("ledger saved")
    return 0


def main(argv: list | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--undo", help="undo file written by an --apply run")
    ap.add_argument("--ledger", action="store_true", help="the tax_lien ledger instead of the board")
    ap.add_argument("--ledger-dir", default=str(REPO / "docs/handoff/verification"))
    ap.add_argument("--docs", default=str(REPO / "docs"), help="the docs dir the database serves")
    ap.add_argument("--today", help="YYYY-MM-DD (default today)")
    args = ap.parse_args(argv)
    today = date.fromisoformat(args.today) if args.today else date.today()
    if args.ledger:
        return ledger_run(Path(args.ledger_dir), today, args.apply, args.undo)
    if board_db.db_path() is None or not board_db.db_path().exists():
        print("no board database: set BOARD_DB")
        return 2
    if args.undo:
        with open(args.undo) as fh:
            entries = [json.loads(x) for x in fh]
        plan = {u["id"]: undo_patch(u) for u in entries}
        print(("APPLY" if args.apply else "DRY RUN"), "undo | rows to restore", len(plan))
        return write_board(plan, Path(args.docs)) if args.apply and plan else 0
    ro = sqlite3.connect(f"file:{board_db.db_path()}?mode=ro", uri=True)
    n, plan, undo = plan_board(ro, today)
    ro.close()
    print(("APPLY" if args.apply else "DRY RUN"), "board, as of", today)
    for k, v in sorted(n.items()):
        print(f"  {v:8,d}  {k}")
    if not args.apply or not plan:
        return 0
    if _write_undo("sc_current_year_undo", undo) is None:
        return 2
    return write_board(plan, Path(args.docs))


if __name__ == "__main__":
    raise SystemExit(main())
