#!/usr/bin/env python3
"""Rows whose tax verdict now binds (tax_binding.record_checks_row) and did not before. No network.

    BOARD_DB=board.db python scripts/named_parcel_rows.py                     writes the id list
    python scripts/score_board_streaming.py --only-ids data/named_parcel_ids.json --by-id [--apply]
    BOARD_DB=board.db python scripts/named_parcel_rows.py --restamp           dry run of raw.call_ready
    BOARD_DB=board.db python scripts/named_parcel_rows.py --restamp --apply
    BOARD_DB=board.db python scripts/named_parcel_rows.py --undo FILE [--apply]

The scoring pass writes the county's figures and the new tiers; --restamp then rebuilds the call
label of every listed row (run it after the scoring pass). The list holds row ids only.
"""
from __future__ import annotations

import argparse
import contextlib
import json
import sqlite3
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))
sys.path.insert(0, str(REPO / "scripts"))

import enrich_landed as el  # noqa: E402
from foreclosure_scraper import board_db  # noqa: E402
from foreclosure_scraper import call_ready as CR  # noqa: E402
from foreclosure_scraper import tax_binding as TB  # noqa: E402

NAME = "named_parcel_rows"


def newly_bound(rec: dict) -> str | None:
    """"verifier verdict" when a tax record on this row binds only through its named parcel."""
    for r in (rec.get("raw") or {}).get("verification") or []:
        if not isinstance(r, dict) or r.get("signal") != "tax_lien" \
                or r.get("verdict") not in ("confirmed", "stale", "refuted"):
            continue
        ev = r.get("evidence") if isinstance(r.get("evidence"), dict) else {}
        if not TB.verified_checks_row(rec, ev) and TB.record_checks_row(rec, r):
            return f"{r.get('verifier')} {r.get('verdict')}"
    return None


def restamp(rec: dict, counts: Counter) -> dict | None:
    raw = rec.get("raw") or {}
    old = raw.get("call_ready")
    if not isinstance(old, dict):
        return None
    new = CR.call_ready(rec, CR.today_utc())
    if new.get("error") or {k: v for k, v in new.items() if k != "as_of"} == \
            {k: v for k, v in old.items() if k != "as_of"}:
        return None
    a, b = f"{old.get('lane') or '-'}/{old.get('tier')}", f"{new.get('lane') or '-'}/{new.get('tier')}"
    counts[f"call lane/tier {a} -> {b}" if a != b else "call lane/tier unchanged"] += 1
    return {"raw": {"call_ready": new}, "raw_before": {"call_ready": old}}


def candidate_ids(ro) -> list[int]:
    q = "SELECT id FROM listings WHERE doc LIKE '%\"tax_lien\"%' AND doc LIKE '%\"verification\"%' ORDER BY id"
    return [i for (i,) in ro.execute(q)]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--restamp", action="store_true")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--ids", default=str(REPO / "data" / "named_parcel_ids.json"))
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
    lock = (board_lock(root, owner=NAME, wait=1800, poll=10, exclusive=True)
            if a.apply else contextlib.nullcontext())
    if a.undo:
        with lock:
            print(dict(el.run_undo(Path(a.undo), ro, docs, a.apply)))
        return 0

    counts: Counter = Counter()
    undo = root / "data" / "undo" / f"{NAME}_{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}.jsonl"
    found: list[int] = []
    with lock:
        ids = json.loads(Path(a.ids).read_text()) if a.restamp else candidate_ids(ro)
        for off in range(0, len(ids), 2000):
            entries = []
            for lid, key, rec in el.load_chunk(ro, ids[off:off + 2000]):
                if not a.restamp:
                    why = newly_bound(rec)
                    if why:
                        found.append(lid)
                        counts[why] += 1
                    continue
                c = restamp(rec, counts)
                if c:
                    entries.append({"id": lid, "key": key, "source_url": rec.get("source_url"),
                                    "identity": {}, "fields": {}, "before": {}, **c})
            if a.apply and a.restamp and entries:
                undo.parent.mkdir(parents=True, exist_ok=True)
                with open(undo, "a") as u:
                    u.writelines(el.undo_line(e) + "\n" for e in entries)
                counts.update(el.write_plans(entries, docs, ro))

    print(json.dumps(dict(sorted(counts.items())), indent=1))
    if not a.restamp:
        Path(a.ids).parent.mkdir(parents=True, exist_ok=True)
        Path(a.ids).write_text(json.dumps(found))
        print(f"{len(found):,} rows -> {a.ids}")
    elif a.apply:
        print("undo file:", undo if undo.exists() else "none (nothing written)")
    else:
        print("DRY RUN, nothing written")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
