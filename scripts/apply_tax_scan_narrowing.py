#!/usr/bin/env python3
"""Apply the narrowed tax scan to the board (owner decision 2026-12-24).

enrichment_tax_owed no longer treats a source as a tax source because its name contains "lien",
and no longer re-stamps a balance carried forward with no tax block on a row whose source is not
a tax source. This script does to the stored rows what the next enrichment run would: every row
holding an own_record balance is put through the real reader (enrichment_tax_owed._extract_via);
where it now returns nothing, the balance and what was derived from it leave the row through the
same function the pipeline uses (drop_unbacked_tax), with the note raw.tax_owed_removed.

Kept and counted, not touched: a row the tax ledger's latest verdict confirms (the county site
agreed it is delinquent), and a row the reader would re-stamp with a different figure.

Dry run by default. --apply writes by row id (run under scripts/with_board_lock.sh), undo first
in the format scripts/finish_borrowed_tax_cleanup.py reads, so the derived fields (fullmer,
equity, lien_to_value) and signal_stack follow with that script:

  scripts/apply_tax_scan_narrowing.py [--ids-out FILE] [--ids FILE] [--apply]
  scripts/finish_borrowed_tax_cleanup.py --undo data/undo/tax_scan_narrowing_undo_<date>_<n>.jsonl --apply
  (score write by row id)
  scripts/finish_borrowed_tax_cleanup.py --undo <same> --signal-stack --apply
"""
from __future__ import annotations

import argparse
import copy
import json
import sqlite3
import sys
import types
from collections import Counter
from datetime import date
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))


def judge(row: dict, ledger_verdict: str = ""):
    """('drop' | 'keep' | 'same', why, patch) for one row dict (source, raw, judgment_amount)."""
    from foreclosure_scraper import enrichment_tax_owed as E
    raw = row.get("raw") if isinstance(row.get("raw"), dict) else {}
    to = raw.get("tax_owed")
    if not isinstance(to, dict) or to.get("basis") != "own_record" or not E._money(to.get("balance")):
        return "same", "no own_record balance", None
    li = types.SimpleNamespace(raw=raw, source=row.get("source") or "", judgment_amount=row.get("judgment_amount"))
    bal, _kind, _year, _via = E._extract_via(li)
    if bal is not None:
        if abs(bal - E._money(to["balance"])) < 0.005:
            return "same", "still read", None
        return "keep", "a tax block on the row states another figure (next enrichment re-stamps it)", None
    if ledger_verdict == "confirmed":
        return "keep", "county site confirmed the row delinquent (ledger)", None
    return "drop", "nothing on the row states it and the source is not a tax source", None


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--ids", default="")
    ap.add_argument("--ids-out", default="")
    args = ap.parse_args(argv)
    from foreclosure_scraper import board_db
    from foreclosure_scraper import enrichment_tax_owed as E
    from foreclosure_scraper.board_db import DELETE_RAW_FIELD
    from foreclosure_scraper.verification import ledger as _ledger
    led = _ledger.Ledger.load("tax_lien", strict=False)
    today = date.today()
    only = {int(x) for x in json.load(open(args.ids))} if args.ids else None
    conn = board_db.connect()
    shared = board_db._Shared(conn)
    plan, undo, n, by = {}, [], Counter(), Counter()
    q = ("select id, dedupe_key, source, state, county, parcel_id, doc, shared_refs from listings "
         "where json_extract(doc,'$.raw.tax_owed.basis')='own_record'")
    for i, key, src, st, co, pid, doc, refs in conn.execute(q):
        if only is not None and i not in only:
            continue
        if E.is_tax_source(src):
            n["tax source: carried balances stay"] += 1
            continue
        row = shared.inflate(json.loads(doc), refs)
        row.update(source=src, state=st, county=co, parcel_id=pid)
        act, why, _ = judge(row)
        if act == "drop":
            _k, e = led.find_row(row)
            act, why, _ = judge(row, str(((e or {}).get("latest") or {}).get("verdict") or ""))
        if act == "same":
            n["non-tax source: " + why] += 1
            continue
        raw = row["raw"]
        tier = (raw.get("distress_stack") or {}).get("tier") if isinstance(raw.get("distress_stack"), dict) else None
        n[f"{act}: {why}"] += 1
        by[(act, str(src).split(".")[-1], str(tier))] += 1
        if act != "drop":
            continue
        after = copy.deepcopy(raw)
        gone = E.drop_unbacked_tax(after, today)
        patch = {k: DELETE_RAW_FIELD for k in gone}
        patch[E.UNBACKED_NOTE] = after[E.UNBACKED_NOTE]
        plan[i] = {"_expect_key": key, "raw": patch}
        for k in patch:
            undo.append({"id": i, "key": key, "block": k, "before": raw.get(k)})
    conn.close()
    print(("APPLY" if args.apply else "DRY RUN"), "| rows to write", len(plan))
    for k, v in sorted(n.items()):
        print(f"  {v:6d}  {k}")
    print("action | source | stored tier:")
    for k, v in sorted(by.items(), key=lambda x: (x[0][0], -x[1])):
        print(f"  {v:6d}  " + " | ".join(k))
    if args.ids_out:
        json.dump(sorted(plan), open(args.ids_out, "w"))
    if not args.apply or not plan:
        return 0
    from foreclosure_scraper.web_artifact import patch_rows_by_id
    up = REPO / "data" / "undo" / f"tax_scan_narrowing_undo_{today.isoformat()}_{len(plan)}.jsonl"
    if up.exists():
        print("REFUSED: undo file exists:", up)
        return 2
    up.parent.mkdir(parents=True, exist_ok=True)
    with open(up, "w") as fh:
        for u in undo:
            fh.write(json.dumps(u, default=str) + "\n")
    assert sum(1 for _ in open(up)) == len(undo)
    print("undo written:", up, "| lines", len(undo))
    res = patch_rows_by_id(plan, {"tax_scan_narrowing": f"{len(plan)} ids"}, docs_dir=REPO / "docs")
    print("patched:", {k: res.get(k) for k in ("applied", "stale", "not_found")})
    conn = board_db.connect()
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    conn.close()
    ro = sqlite3.connect(f"file:{board_db.db_path()}?mode=ro", uri=True)
    v = Counter()
    for i, p in plan.items():
        raw = json.loads(ro.execute("select doc from listings where id=?", (i,)).fetchone()[0]).get("raw") or {}
        ok = all((k not in raw) if val is DELETE_RAW_FIELD else (raw.get(k) == val) for k, val in p["raw"].items())
        v["stored as planned" if ok else "DIFFERENT"] += 1
    print("read back:", dict(v))
    return 0 if not v.get("DIFFERENT") else 3


if __name__ == "__main__":
    raise SystemExit(main())
