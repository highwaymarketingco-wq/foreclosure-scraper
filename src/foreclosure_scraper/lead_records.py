"""Private per-lead record fields: the things only a person can fill (rules 8, 9, 50, 62, 72).

Grade with a written reason, revisit date, occupancy, willingness to sell, probate status and a
contact log with a cap. Every field defaults to "unknown" or empty; nothing is derived or guessed.

Kept in data/lead_records.json (gitignored), keyed on the board's dedupe_key, and NEVER written
into the board: the board is published and this holds names and call notes. A row with no entry
reads as default_record().

A dedupe_key is not unique: a record is read or written only when every row under the key is the
same property (shared_key_reason). Do-not-contact is not tied to a key: it holds for the person or
number on every lead.
"""
from __future__ import annotations

import copy
import fcntl
import json
import os
import re
from contextlib import contextmanager
from datetime import date
from pathlib import Path
from typing import Any, Iterable, Iterator, Optional

from .models import _normalize_addr, _normalize_parcel, addr_has_house_number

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


#: reserved entry in the records file: persons and numbers suppressed without a lead record
SUPPRESSED_KEY = "__do_not_contact__"


def shared_key_reason(key: Optional[str], rows: Iterable[dict]) -> Optional[str]:
    """Why no private record may sit under `key`; None when `rows` (every board row with that
    key) are one property. A url: key is a source page, not a property."""
    if not key or key.startswith("url:") or key == SUPPRESSED_KEY:
        return "the row's key is a source link, not a property"
    places, parcels, addrs, owners, n, unplaced = set(), set(), set(), set(), 0, False
    for row in rows:
        n += 1
        places.add((str(row.get("state") or "").upper(), str(row.get("county") or "").strip().lower()))
        parcel = _normalize_parcel(row.get("parcel_id"))
        street = str(row.get("street_address") or "").strip()
        addr = _normalize_addr(street) if street and addr_has_house_number(street) else ""
        parcels.add(parcel)
        addrs.add(addr)
        owners.add(" ".join(sorted(_tokens(row.get("owner_name")))))
        unplaced = unplaced or not (parcel or addr)
    if n <= 1:
        return None
    for values in (parcels, addrs, owners):
        values.discard("")
    if len(places) > 1 or len(parcels) > 1 or len(addrs) > 1 or unplaced or (not addrs and len(owners) > 1):
        return f"{n} rows share this key and are not clearly one property"
    return None


def _tokens(name: Any) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", str(name or "").lower().replace("'", "")))


def _core(name: Any) -> set[str]:
    """Name words without middle initials and suffixes (all of them when nothing is left)."""
    words = _tokens(name)
    return {w for w in words if len(w) > 1 and w not in ("jr", "sr", "ii", "iii", "iv")} or words


def name_matches(person: str, on_row: Any) -> bool:
    """Same words in any order, or a full name (two words or more) inside a longer owner string."""
    # the dropping of initials and suffixes below only ADDS matches: an initials-only first name
    # ("J Madeup") beside a co-owner must still match as written
    suffixes = {"jr", "sr", "ii", "iii", "iv"}
    for skip in (set(), suffixes):
        who, there = _tokens(person) - skip, _tokens(on_row) - skip
        if who and (who == there or (len(who) > 1 and who <= there)):
            return True
    who, there = _core(person), _core(on_row)
    initials = {w for w in _tokens(on_row) if len(w) == 1}
    spelled = {w for w in who - there if w[0] in initials}  # a middle name the row abbreviates
    if len(who - spelled) > 1:
        who -= spelled
    return bool(who) and (who == there or (len(who) > 1 and who <= there))


def number_key(value: Any) -> Optional[str]:
    """The last ten digits of a US phone number, or None."""
    text = str(value or "").strip()
    if not re.fullmatch(r"[+\d().\- ]+", text):
        return None
    digits = re.sub(r"\D", "", text)
    if len(digits) == 11 and digits.startswith("1"):
        digits = digits[1:]
    return digits if len(digits) == 10 else None


def suppressed(records: dict) -> dict[str, set[str]]:
    """Every do-not-contact person and number on file, whatever key it was recorded under."""
    out: dict[str, set[str]] = {"persons": set(), "numbers": set()}
    for key, rec in records.items():
        out["persons"].update(rec.get("persons" if key == SUPPRESSED_KEY else "do_not_contact") or [])
        if key == SUPPRESSED_KEY:
            out["numbers"].update(rec.get("numbers") or [])
    return out


def suppress(path: Path | str = DEFAULT_PATH, *, person: Optional[str] = None,
             number: Optional[str] = None) -> None:
    """Record a do-not-contact request. Needs no lead key, so it is never refused for one."""
    who = (person or "").strip().lower()
    digits = number_key(number)
    if number and not digits:
        raise ValueError("a do-not-contact number needs ten digits")
    if not who and not digits:
        raise ValueError("do-not-contact needs a person or a number")
    with _locked(path) as records:
        entry = records.setdefault(SUPPRESSED_KEY, {"persons": [], "numbers": []})
        for field, value in (("persons", who), ("numbers", digits)):
            if value and value not in entry[field]:
                entry[field].append(value)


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
def _locked(path: Path | str) -> Iterator[dict]:
    """The whole file under a lock; saved atomically only if the block does not raise."""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(str(p) + ".lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        records = load(p)
        yield records
        tmp = Path(str(p) + ".tmp")
        tmp.write_text(json.dumps(records, indent=1, sort_keys=True))
        os.replace(tmp, p)


@contextmanager
def editing(key: str, path: Path | str = DEFAULT_PATH) -> Iterator[dict]:
    """Change one record under the file lock. The caller checks shared_key_reason first."""
    with _locked(path) as records:
        rec = get(records, key)
        yield rec
        records[key] = rec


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
                cap: int = CONTACT_CAP, blocked: Iterable[str] = ()) -> None:
    """One attempt on one person. Refused past the cap or for a do-not-contact person."""
    who = person.strip().lower()
    if not who:
        raise ValueError("a contact needs the person")
    if who in rec["do_not_contact"] or any(name_matches(b, who) for b in blocked):
        raise ValueError("this person is marked do-not-contact")
    if attempts(rec, who) >= cap:
        raise ValueError(f"contact cap of {cap} attempts reached for this person")
    rec["contact_log"].append({"person": who, "method": method, "outcome": outcome, "on": on.isoformat()})


def mark_do_not_contact(rec: dict, person: str) -> None:
    who = person.strip().lower()
    if who and who not in rec["do_not_contact"]:
        rec["do_not_contact"].append(who)
