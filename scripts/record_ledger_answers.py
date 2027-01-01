#!/usr/bin/env python3
"""Record county answers already read (a ledger file holding just those entries) into the
verification ledger. No network. Dry run by default; --apply writes, with an undo file. The usual
hand-off commits the ledger; this script does not.

  python scripts/record_ledger_answers.py --answers FILE                 # dry run
  python scripts/record_ledger_answers.py --answers FILE --apply
  python scripts/record_ledger_answers.py --apply --undo FILE
"""
from __future__ import annotations

import argparse
import fcntl
import json
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
from foreclosure_scraper.verification import ledger as L  # noqa: E402

RUN_LOCK = ROOT / "logs" / ".verification_sweep.lock"   # the sweep's and the recheck's own


def _say(entry) -> str:
    latest = (entry or {}).get("latest") or {}
    return f"{latest.get('verdict') or 'none'} {str(latest.get('checked_at') or '')[:10]}".strip()


def record(directory: Path, answers: "L.Ledger", apply: bool) -> tuple[list, dict]:
    """[(old, new)] per answer and {key: entry before (None: absent)} of what changes."""
    led = L.Ledger.load(answers.signal, directory)
    before = {k: json.loads(json.dumps(led.rows[k])) if k in led.rows else None for k in answers.rows}
    led.merge_from(answers)
    changes = [(_say(before[k]), _say(led.rows.get(k))) for k in answers.rows]
    undo = {k: v for k, v in before.items() if led.rows.get(k) != v}
    if apply and undo:
        led.save()
    return changes, undo


def restore(directory: Path, signal: str, entries: dict) -> None:
    led = L.Ledger.load(signal, directory)
    for key, entry in entries.items():
        if entry is None:
            led.rows.pop(key, None)
        else:
            led.rows[key] = entry
    led.save()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--answers", help="ledger file with the entries to record")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--undo", metavar="FILE")
    ap.add_argument("--ledger-dir", help="default docs/handoff/verification")
    a = ap.parse_args()
    if bool(a.answers) == bool(a.undo):
        ap.error("give --answers FILE or --undo FILE")
    if a.undo and not a.apply:
        ap.error("--undo writes: add --apply")
    directory = Path(a.ledger_dir) if a.ledger_dir else L.ledger_dir()
    RUN_LOCK.parent.mkdir(parents=True, exist_ok=True)
    with open(RUN_LOCK, "a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            print("a verification sweep or recheck is running: try again when it ends")
            return 1
        if a.undo:
            saved = json.loads(Path(a.undo).read_text())
            restore(directory, saved["signal"], saved["entries"])
            print("restored", len(saved["entries"]))
            return 0
        answers = L.Ledger.load_file(Path(a.answers))
        changes, undo = record(directory, answers, False)
        for old, new in changes:
            print(f"  {old:>22} -> {new}")
        print(f"{len(undo)} of {len(changes)} entries change")
        if not a.apply:
            print("dry run")
        elif undo:
            path = ROOT / "data" / "undo" / f"ledger_answers_{datetime.now():%Y%m%dT%H%M%S}.json"
            path.parent.mkdir(parents=True, exist_ok=True)
            with open(path, "x") as f:
                json.dump({"signal": answers.signal, "entries": undo}, f)
            record(directory, answers, True)
            print("undo file:", path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
