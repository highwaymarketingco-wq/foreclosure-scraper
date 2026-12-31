"""The short lead view, the private record fields, and the state-law table.

  python scripts/lead_view.py view --county Buncombe --state NC --tier HOT --top 10 [--layups]
  python scripts/lead_view.py view --key <dedupe_key>
  python scripts/lead_view.py grade --key K --grade B --reason "..." --grader NAME
  python scripts/lead_view.py set --key K [--occupancy vacant --how "drive-by"] [--willing no]
        [--probate none_found] [--disposition said_no --revisit 2027-03-01]
  python scripts/lead_view.py contact --key K --person NAME --method call --outcome "no answer"
  python scripts/lead_view.py contact [--key K] [--person NAME] [--number N] --do-not-contact
  python scripts/lead_view.py law [--state NC]

The board is read through a read-only board.db connection and never written. Records go to
data/lead_records.json (private, gitignored). Views hold names: keep output under data/.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))

from foreclosure_scraper import board_db, lead_records, lead_view, state_law  # noqa: E402
from foreclosure_scraper.quiet_title.layups import ledger_scan, pin10  # noqa: E402
from foreclosure_scraper.quiet_title.model import EASTERN, utc_now  # noqa: E402


def select_rows(db: Path, *, keys=None, county=None, state=None):
    """(dedupe_key, row) from board.db, read only, one chunk at a time."""
    conn = board_db.connect_ro(db)
    try:
        shared = board_db._Shared(conn)
        if keys:
            marks = ",".join("?" * len(keys))
            cur = conn.execute(f"SELECT dedupe_key, doc, shared_refs FROM listings WHERE dedupe_key IN ({marks})",
                               list(keys))
        else:
            cur = conn.execute("SELECT dedupe_key, doc, shared_refs FROM listings WHERE county=? AND state=?",
                               (county, state))
        while chunk := cur.fetchmany(500):
            for key, doc, refs in chunk:
                yield key, shared.inflate(json.loads(doc), refs)
    finally:
        conn.close()


def key_problem(db: Path, key: str) -> str | None:
    """Why `key` cannot carry a private record. Looks at every board row under it."""
    if not key or key.startswith("url:"):
        return lead_records.shared_key_reason(key, ())
    return lead_records.shared_key_reason(key, (row for _, row in select_rows(db, keys=[key])))


def _score(row: dict) -> float:
    return float(((row.get("raw") or {}).get("distress_stack") or {}).get("score") or 0)


def cmd_view(a, today) -> int:
    records = lead_records.load(a.records)
    scan = None
    if a.layups:
        if not (a.county and a.state):
            print("--layups needs --county and --state", file=sys.stderr)
            return 2
        scan = ledger_scan(county=a.county, state=a.state, today=today, ledger_dir=Path(a.ledger_dir))
    picked = []
    for key, row in select_rows(a.db, keys=a.key, county=a.county, state=a.state):
        if scan:
            scan.add_row(row)
        if a.key or not a.tier or ((row.get("raw") or {}).get("distress_stack") or {}).get("tier") == a.tier:
            picked.append((key, row))
    layups = {pin10(c.pin): i for i, c in enumerate(scan.candidates(), 1)} if scan else {}
    picked.sort(key=lambda kr: -_score(kr[1]))
    blocked = lead_records.suppressed(records)
    for key, row in picked[: a.top]:
        rank = layups.get(pin10(row.get("parcel_id"))) if scan else None
        layup = None
        if scan:
            layup = f"yes, rank {rank} in the county (rules R1-R5)" if rank else "no (does not pass R1-R5)"
        print(f"key: {key}")
        problem = key_problem(a.db, key)
        rec = lead_records.default_record() if problem else lead_records.get(records, key)
        print(lead_view.render(row, rec, today, layup=layup, suppressed=blocked,
                               record_note=problem if key in records else None))
        print("-" * 72)
    print(f"[{min(len(picked), a.top)} of {len(picked)} rows]", file=sys.stderr)
    return 0 if picked else 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", type=Path, default=REPO / "board.db")
    ap.add_argument("--records", type=Path, default=lead_records.DEFAULT_PATH)
    ap.add_argument("--ledger-dir", default=str(REPO / "docs" / "handoff" / "verification"))
    sub = ap.add_subparsers(dest="cmd", required=True)
    v = sub.add_parser("view")
    v.add_argument("--key", action="append")
    v.add_argument("--county")
    v.add_argument("--state")
    v.add_argument("--tier", choices=["HOT", "WARM", "COLD"])
    v.add_argument("--top", type=int, default=10)
    v.add_argument("--layups", action="store_true")
    g = sub.add_parser("grade")
    s = sub.add_parser("set")
    c = sub.add_parser("contact")
    for p in (g, s):
        p.add_argument("--key", required=True)
    c.add_argument("--key")
    g.add_argument("--grade", required=True, choices=lead_records.GRADES)
    g.add_argument("--reason", required=True)
    g.add_argument("--grader", required=True)
    s.add_argument("--occupancy", choices=lead_records.OCCUPANCY)
    s.add_argument("--how")
    s.add_argument("--willing", choices=lead_records.WILLING)
    s.add_argument("--probate", choices=lead_records.PROBATE_STATUS)
    s.add_argument("--disposition", choices=lead_records.DISPOSITIONS)
    s.add_argument("--revisit")
    c.add_argument("--person")
    c.add_argument("--number")
    c.add_argument("--method")
    c.add_argument("--outcome")
    c.add_argument("--do-not-contact", action="store_true")
    law = sub.add_parser("law")
    law.add_argument("--state", choices=["NC", "SC"])
    a = ap.parse_args(argv)
    today = utc_now().astimezone(EASTERN).date()

    if a.cmd == "law":
        print(state_law.render(state_law.load_state_law(), a.state))
        return 0
    if a.cmd == "view":
        if not a.key and not (a.county and a.state):
            ap.error("view needs --key, or --county and --state")
        return cmd_view(a, today)
    if a.cmd == "contact" and a.do_not_contact:
        # holds for the person or number on every lead, so no key is needed and none can block it
        try:
            lead_records.suppress(a.records, person=a.person, number=a.number)
        except ValueError as exc:
            print(exc, file=sys.stderr)
            return 2
        if not a.key or key_problem(a.db, a.key) or not a.person:
            print("saved")
            return 0
    if a.cmd == "contact" and not (a.key and a.person):
        ap.error("contact needs --key and --person")
    if not any(True for _ in select_rows(a.db, keys=[a.key])):
        print("no board row has that key", file=sys.stderr)
        return 1
    problem = key_problem(a.db, a.key)
    if problem:
        print(f"not saved: {problem}", file=sys.stderr)
        return 2
    try:
        with lead_records.editing(a.key, a.records) as rec:
            if a.cmd == "grade":
                lead_records.set_grade(rec, a.grade, a.reason, a.grader, today)
            elif a.cmd == "set":
                if a.occupancy:
                    lead_records.set_field(rec, "occupancy", a.occupancy, how=a.how, on=today)
                if a.willing:
                    lead_records.set_field(rec, "willing_to_sell", a.willing)
                if a.probate:
                    lead_records.set_field(rec, "probate_status", a.probate)
                if a.disposition:
                    lead_records.set_disposition(rec, a.disposition, a.revisit)
            elif a.do_not_contact:
                lead_records.mark_do_not_contact(rec, a.person)
            else:
                if a.number and lead_records.number_key(a.number) in lead_records.suppressed(
                        lead_records.load(a.records))["numbers"]:
                    raise ValueError("this number is marked do-not-contact")
                lead_records.log_contact(rec, a.person, a.method or "unknown", a.outcome or "unknown", today,
                                         blocked=lead_records.suppressed(lead_records.load(a.records))["persons"])
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 2
    print("saved")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
