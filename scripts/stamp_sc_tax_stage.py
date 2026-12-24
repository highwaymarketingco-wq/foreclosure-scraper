#!/usr/bin/env python3
"""Store each South Carolina tax row's stage as raw.sc_tax_stage (sc_tax_stage.stage_block).

Additive: no score, tier or other field changes. Dry run by default; --apply writes by row id
under the board lock (run it through scripts/with_board_lock.sh), undo file first, then reads
back. A re-run rewrites only rows whose stage moved (the as-of day alone is not a change) and
takes the block off a row that no longer gets a stage. Run on each machine against its own
rows: row keys are shared by many SC tax rows, so stamps are never carried between machines
by key.

Charleston sale-list rows need the tax verification verdict ("stale" = taken off the list
before the sale). It is read from this machine's tax ledger, or from --verdicts FILE (a JSON
map of ledger key to [verdict, checked_at]) on a machine whose ledger is not the full one;
--write-verdicts FILE writes that map from this machine's ledger.

  scripts/stamp_sc_tax_stage.py                      # dry run, counts by stage and by reason
  scripts/with_board_lock.sh sc_tax_stage --wait 900 -- .venv/bin/python scripts/stamp_sc_tax_stage.py --apply
"""
from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
from collections import Counter
from datetime import date
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))

from foreclosure_scraper import board_db  # noqa: E402
from foreclosure_scraper import sc_tax_stage as S  # noqa: E402
from foreclosure_scraper.board_db import DELETE_RAW_FIELD  # noqa: E402

BATCH = 2000


def ledger_verdicts() -> dict:
    from foreclosure_scraper.verification.ledger import Ledger
    led = Ledger.load("tax_lien", REPO / "docs/handoff/verification", strict=False)
    out = {}
    for k, e in led.rows.items():
        la = e.get("latest") or {}
        for kk in {k, *(e.get("keys") or [])}:
            if ":SC:charleston:" in kk:
                out[kk] = [la.get("verdict"), la.get("checked_at")]
    return out


def verdict_for(verdicts: dict, key: str, parcel) -> str | None:
    pin = re.sub(r"[^0-9a-z]", "", str(parcel or "").lower())
    v = verdicts.get(key) or verdicts.get("parcel:SC:charleston:" + pin)
    return v[0] if v else None


def plan_rows(conn, verdicts: dict, today: date):
    """Yields (id, key, stored block, new block or None, reason) for every SC tax-type row."""
    last = 0
    while True:
        rows = conn.execute("select id, dedupe_key, county, source, doc from listings "
                            "where id > ? and state='SC' order by id limit 4000", (last,)).fetchall()
        if not rows:
            return
        last = rows[-1][0]
        for i, key, county, source, doc in rows:
            row = json.loads(doc)
            if row.get("listing_type") not in S.TAX_TYPES:
                continue
            row.setdefault("state", "SC"); row.setdefault("county", county); row.setdefault("source", source)
            raw = row.get("raw") if isinstance(row.get("raw"), dict) else {}
            v = verdict_for(verdicts, key, row.get("parcel_id")) if "charleston_delinquent_tax" in raw else None
            blk, why = S.stage_block(row, today, sale_list_verdict=v)
            yield i, key, raw.get("sc_tax_stage"), blk, why


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--today", help="YYYY-MM-DD (default today)")
    ap.add_argument("--verdicts", help="JSON map of Charleston ledger keys to [verdict, checked_at]")
    ap.add_argument("--write-verdicts", help="write that map from this machine's ledger and exit")
    args = ap.parse_args()
    today = date.fromisoformat(args.today) if args.today else date.today()
    if args.write_verdicts:
        v = ledger_verdicts(); Path(args.write_verdicts).write_text(json.dumps(v)); print("wrote", len(v), "keys"); return 0
    verdicts = json.loads(Path(args.verdicts).read_text()) if args.verdicts else ledger_verdicts()
    ro = sqlite3.connect(f"file:{board_db.db_path()}?mode=ro", uri=True)
    n = Counter(); plan = {}; undo = []
    for i, key, stored, blk, why in plan_rows(ro, verdicts, today):
        n["stage " + blk["stage"] if blk else "no stage: " + why] += 1
        if blk is None and stored is None or blk is not None and S.same_stage(stored, blk):
            continue
        n["to write: " + ("set" if blk else "take the old block off")] += 1
        plan[i] = {"_expect_key": key, "raw": {"sc_tax_stage": blk if blk else DELETE_RAW_FIELD}}
        undo.append({"id": i, "key": key, "raw": {"sc_tax_stage": stored}})
    print(("APPLY" if args.apply else "DRY RUN"), "as of", today, "| charleston verdict keys", len(verdicts), "| rows to write", len(plan))
    for k, v in sorted(n.items()):
        print(f"  {v:8,d}  {k}")
    if not args.apply or not plan:
        return 0
    from foreclosure_scraper.web_artifact import patch_rows_by_id
    up = REPO / "data/undo" / f"sc_tax_stage_stamp_undo_{today.isoformat()}_{len(plan)}.jsonl"
    up.parent.mkdir(parents=True, exist_ok=True)
    if up.exists():
        print("undo file exists, refusing:", up); return 2
    with open(up, "w") as fh:
        for u in undo:
            fh.write(json.dumps(u) + "\n")
    if sum(1 for _ in open(up)) != len(plan):
        print("undo file is short, nothing written"); return 2
    print("undo written:", up)
    ids = sorted(plan); tot = Counter()
    for a in range(0, len(ids), BATCH):
        part = {i: plan[i] for i in ids[a:a + BATCH]}
        r = patch_rows_by_id(part, {"sc_tax_stage_stamp": f"{len(part)} ids"}, docs_dir=REPO / "docs")
        for k in ("applied", "stale", "not_found"):
            tot[k] += int(r.get(k) or 0)
        if tot["stale"] + tot["not_found"] > 50:
            print("STOP: stale or missing ids", dict(tot)); return 1
    print("patched:", dict(tot))
    conn = board_db.connect(); conn.execute("PRAGMA wal_checkpoint(TRUNCATE)"); conn.close()
    ro2 = sqlite3.connect(f"file:{board_db.db_path()}?mode=ro", uri=True); v = Counter()
    for a in range(0, len(ids), 900):
        part = ids[a:a + 900]
        for i, st in ro2.execute("select id, json_extract(doc,'$.raw.sc_tax_stage.stage') from listings where id in (%s)"
                                 % ",".join("?" * len(part)), part):
            want = plan[i]["raw"]["sc_tax_stage"]
            v["stored as planned" if st == (want.get("stage") if isinstance(want, dict) else None) else "DIFFERENT"] += 1
    print("read back:", dict(v))
    return 0 if not v["DIFFERENT"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
