"""Private per-lead record fields: the things only a person can fill (rules 8, 9, 50, 62, 72).

Grade with a written reason, revisit date, occupancy, willingness to sell, probate status and a
contact log with a cap. Every field defaults to "unknown" or empty; nothing is derived or guessed.

Kept in data/lead_records.json (gitignored), keyed on the board's dedupe_key, and NEVER written
into the board: the board is published and this holds names and call notes. A row with no entry
reads as default_record().
"""
from __future__ import annotations

import copy
import fcntl
import json
import os
from contextlib import contextmanager
from datetime import date
from pathlib import Path
from typing import Any, Iterator, Optional

DEFAULT_PATH = Path(__file__).resolve().parents[2] / "data" / "lead_records.json"

GRADES = ("A", "B", "C", "D")
#: dispositions that need a date to look again (rule 9)
DISPOSITIONS = ("said_no", "not_now", "parked", "disqualified")
OCCUPANCY = ("unknown", "vacant", "occupied_non_owner", "occupied_interest_holder")
WILLING = ("unknown", "yes", "no")
PROBATE_STATUS = ("unknown", "none_found", "open_moving", "stalled_or_abandoned",
                  "closed_with_distribution", "will_recorded_never_probated")
#: rule setting 32 (proposal, not ruled by the owner): 5 is the stricter value, 10 the looser
CONTACT_CAP = 5

_DEFAULT: dict[str, Any] = {
    "state": "prospect", "grade": None, "grade_reason": None, "graded_by": None, "graded_on": None,
    "disposition": None, "revisit_on": None,
    "occupancy": "unknown", "occupancy_how": None, "occupancy_on": None,
    "willing_to_sell": "unknown", "probate_status": "unknown",
    "contact_log": [], "do_not_contact": [],
}


def default_record() -> dict:
    return copy.deepcopy(_DEFAULT)


def load(path: Path | str = DEFAULT_PATH) -> dict[str, dict]:
    p = Path(path)
    if not p.exists():
        return {}
    return json.loads(p.read_text())


def get(records: dict, key: str) -> dict:
    out = default_record()
    out.update(records.get(key) or {})
    return out


@contextmanager
def editing(key: str, path: Path | str = DEFAULT_PATH) -> Iterator[dict]:
    """Change one record under a file lock; saved atomically only if the block does not raise."""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(str(p) + ".lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        records = load(p)
        rec = get(records, key)
        yield rec
        records[key] = rec
        tmp = Path(str(p) + ".tmp")
        tmp.write_text(json.dumps(records, indent=1, sort_keys=True))
        os.replace(tmp, p)


def _iso(value: str) -> str:
    return date.fromisoformat(value).isoformat()


def set_grade(rec: dict, grade: str, reason: str, grader: str, on: date) -> None:
    """A prospect becomes a lead only on a person's grade with a written reason (rules 6.2.4)."""
    if grade not in GRADES:
        raise ValueError(f"grade must be one of {GRADES}")
    if not (reason or "").strip() or not (grader or "").strip():
        raise ValueError("a grade needs a written reason and the grader")
    rec.update(grade=grade, grade_reason=reason.strip(), graded_by=grader.strip(),
               graded_on=on.isoformat(), state="lead")


def set_disposition(rec: dict, disposition: str, revisit_on: Optional[str]) -> None:
    if disposition not in DISPOSITIONS:
        raise ValueError(f"disposition must be one of {DISPOSITIONS}")
    if not revisit_on:
        raise ValueError("a disposition needs a revisit date (rule 9)")
    rec.update(disposition=disposition, revisit_on=_iso(revisit_on))


def set_field(rec: dict, name: str, value: str, *, how: Optional[str] = None,
              on: Optional[date] = None) -> None:
    allowed = {"occupancy": OCCUPANCY, "willing_to_sell": WILLING, "probate_status": PROBATE_STATUS}
    if name not in allowed or value not in allowed[name]:
        raise ValueError(f"{name}={value!r} is not allowed")
    if name == "occupancy":
        if value != "unknown" and not (how or "").strip():
            raise ValueError("occupancy needs how it was verified (evidence rule 7)")
        rec["occupancy_how"] = how
        rec["occupancy_on"] = on.isoformat() if on and value != "unknown" else None
    rec[name] = value


def attempts(rec: dict, person: str) -> int:
    return sum(1 for c in rec["contact_log"] if c["person"] == person.strip().lower())


def log_contact(rec: dict, person: str, method: str, outcome: str, on: date,
                cap: int = CONTACT_CAP) -> None:
    """One attempt on one person. Refused past the cap or for a do-not-contact person."""
    who = person.strip().lower()
    if not who:
        raise ValueError("a contact needs the person")
    if who in rec["do_not_contact"]:
        raise ValueError("this person is marked do-not-contact")
    if attempts(rec, who) >= cap:
        raise ValueError(f"contact cap of {cap} attempts reached for this person")
    rec["contact_log"].append({"person": who, "method": method, "outcome": outcome, "on": on.isoformat()})


def mark_do_not_contact(rec: dict, person: str) -> None:
    who = person.strip().lower()
    if who and who not in rec["do_not_contact"]:
        rec["do_not_contact"].append(who)
