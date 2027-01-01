#!/usr/bin/env python3
"""Restamp raw.call_ready where it states a tax figure the county check did not publish.

The old reader took a missing figure as $0 or 0 years. York's check publishes no amount (now
"amount unknown"); Charleston's publishes `total_due` and no tax years, and Pickens publishes no
tax years (now "years unknown"). Only raw.call_ready changes, and only where today's rules read the
amount or years as unpublished and the stored block still says "under $25", "no late year", or
states another amount or year count. No network.

    BOARD_DB=board.db python scripts/relabel_unknown_tax_amounts.py                 dry run, saves the plan
    BOARD_DB=board.db python scripts/relabel_unknown_tax_amounts.py --apply
    BOARD_DB=board.db python scripts/relabel_unknown_tax_amounts.py --undo FILE [--apply]

The plan holds row ids and a hash of each row's key, nothing else.
"""
from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import sqlite3
import sys
from collections import Counter
from datetime import date, datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))
sys.path.insert(0, str(REPO / "scripts"))

import enrich_landed as el  # noqa: E402
from foreclosure_scraper import board_db  # noqa: E402
from foreclosure_scraper import call_ready as CR  # noqa: E402

NAME = "relabel_unknown_tax_amounts"
OLD = ("tax_balance_de_minimis", "tax_no_late_years")
FACTS = ("total_delinquent", "years_delinquent")
NEW = ("tax_amount_unknown", "tax_years_unknown")


def key_hash(key: str) -> str:
    return hashlib.sha1(key.encode()).hexdigest()[:16]


def change(rec: dict, counts: Counter, today: date) -> dict | None:
    """{raw, raw_before} for one row as it stands, or None."""
    raw = rec.get("raw") or {}
    old = raw.get("call_ready")
    if not isinstance(old, dict):
        return None
    labelled = any(u in OLD for u in old.get("unmet") or [])
    facts = old.get("facts") or {}
    if not labelled and not any(k in facts for k in FACTS):
        return None
    status = CR.tax_fact(rec, today)["status"]
    if status not in NEW:
        return None
    new = CR.call_ready(rec, today)
    stated = new.get("facts") or {}
    if not labelled and all(facts.get(k) == stated.get(k) for k in FACTS):
        return None
    if new.get("error") or (labelled and status not in (new.get("unmet") or [])):
        counts["left: restamp did not carry the tax status"] += 1
        return None
    county = rec.get("county")
    warm = (raw.get("distress_stack") or {}).get("tier")
    counts[f"{county} (distress tier {warm}): {status}"] += 1
    for f in ("tier", "lane", "rank"):
        if old.get(f) != new.get(f):
            counts[f"call_ready {f} changed {old.get(f)} -> {new.get(f)}" if f != "rank"
                   else "call_ready rank changed"] += 1
    other = lambda b: sorted(u for u in b.get("unmet") or [] if u not in OLD + NEW)  # noqa: E731
    if other(old) != other(new):
        counts["other unmet codes changed too (restamp with today's data)"] += 1
    return {"raw": {"call_ready": new}, "raw_before": {"call_ready": old}}


def candidate_ids(ro) -> list[int]:
    q = "SELECT id FROM listings WHERE doc LIKE '%\"call_ready\"%' AND doc LIKE '%\"tax_verdict\"%' ORDER BY id"
    return [i for (i,) in ro.execute(q)]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--plan", default=str(REPO / "data" / f"{NAME}_plan.json"))
    ap.add_argument("--undo", default="", help="an undo file to put back")
    a = ap.parse_args(argv)
    db = board_db.db_path()
    if not db or not Path(db).exists():
        print("REFUSED: set BOARD_DB to the board database")
        return 2
    root = Path(db).resolve().parent
    docs = root / "docs"
    if a.apply and not board_db.routes(docs):      # routes() opens read-write; a dry run must not
        print(f"REFUSED: {db} is not the database of {docs}")
        return 2
    ro = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=60)
    from foreclosure_scraper.web_artifact import board_lock
    lock = board_lock(root, owner=NAME) if a.apply else contextlib.nullcontext()

    if a.undo:
        with lock:
            print(dict(el.run_undo(Path(a.undo), ro, docs, a.apply)))
        return 0

    counts: Counter = Counter()
    today = CR.today_utc()
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    undo = root / "data" / "undo" / f"{NAME}_{stamp}.jsonl"
    planned: dict = {}
    if a.apply:
        planned = dict(json.loads(Path(a.plan).read_text())["rows"])
    rows_out = []
    with lock:
        ids = sorted(planned) if a.apply else candidate_ids(ro)
        for off in range(0, len(ids), 2000):
            entries = []
            for lid, key, rec in el.load_chunk(ro, ids[off:off + 2000]):
                if a.apply and planned[lid] != key_hash(key):
                    counts["skipped: row changed key since the plan"] += 1
                    continue
                c = change(rec, counts, today)
                if c:
                    entries.append({"id": lid, "key": key, "source_url": rec.get("source_url"),
                                    "identity": {}, "fields": {}, "before": {}, **c})
                    rows_out.append([lid, key_hash(key)])
            if a.apply and entries:
                undo.parent.mkdir(parents=True, exist_ok=True)
                with open(undo, "a") as u:
                    u.writelines(el.undo_line(e) + "\n" for e in entries)
                counts.update(el.write_plans(entries, docs, ro))

    counts["rows with a change"] = len(rows_out)
    print("APPLIED" if a.apply else "DRY RUN, nothing written",
          json.dumps(dict(sorted(counts.items())), indent=1))
    if a.apply:
        print("undo file:", undo if undo.exists() else "none (nothing written)")
    elif rows_out:                          # a dry run after an apply keeps the applied plan
        Path(a.plan).parent.mkdir(parents=True, exist_ok=True)
        Path(a.plan).write_text(json.dumps({"made": stamp, "rows": rows_out}))
        print("plan:", a.plan)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
