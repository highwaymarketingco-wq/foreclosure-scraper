"""Read records: dated proof that a lane read a whole source for one county.

The gap matrix credits some columns by county, not by row: when a county's whole delinquent
roll (or jail roster) was read and compared with the board, every row of that county that is
not on it has its answer. Until 2026-12-22 the only proof the matrix accepted was the screen
ledger, which the full pipeline writes and nothing else does. A standing lane that reads the
same source had no way to say so.

A read record is one JSON line a lane appends when it FINISHES a pass over a county:

    {"columns": ["jail_booking"], "state": "NC", "county": "Lee", "source": "dcn_e...",
     "read_at": "2026-12-22T03:28:35Z", "rows_compared": 3420, "source_rows": 131,
     "valid_days": 7, "evidence": {"type": "lane_pass", "lane": "backfill_jail_rosters"}}

Rules, all enforced by `valid()`:
  * a record names a column this module allows (COUNTY_READ_COLUMNS), a real state and county,
    a source, a UTC time, and how many board rows were compared (0 is allowed, missing is not
    for a lane-written record);
  * evidence.type is "lane_pass" (the lane wrote it at the end of its own pass), "log" or
    "roll_file" (written later from a log line or a stored roll file, which the record cites
    in evidence.ref). Nothing else counts. A lane existing is not evidence;
  * a record covers its county for valid_days after read_at and never before it.

Files: docs/read_records/*.jsonl, one file per machine or lane, append-only.
"""
from __future__ import annotations

import json
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Optional

from .validation import NC_COUNTIES, SC_COUNTIES

REPO = Path(__file__).resolve().parents[2]
DEFAULT_DIR = REPO / "docs" / "read_records"
DEFAULT_VALID_DAYS = 30
EVIDENCE_TYPES = ("lane_pass", "log", "roll_file")
#: Columns a county read can settle. The three tax columns: a row not on a complete delinquent
#: roll is not delinquent on it. jail_booking: a row whose owner is not on the county's roster
#: is not in that jail. jail_booking_new is different: it needs this county's owners compared with
#: the new bookings on every OTHER county's roster, which reading a roster does not do. It is
#: accepted only from a lane pass that says it ran that comparison (evidence.comparison ==
#: "cross_county") and how many healthy rosters it had (evidence.rosters_read >= 1).
COUNTY_READ_COLUMNS = frozenset({"multi_year_delinquent_tax", "two_year_delinquent",
                                 "tax_aging_surfaced", "jail_booking", "jail_booking_new"})
_COUNTIES = {"NC": frozenset(NC_COUNTIES), "SC": frozenset(SC_COUNTIES)}
_CANON = {st: {c.casefold(): c for c in cs} for st, cs in _COUNTIES.items()}


def canonical_county(state: str, county: str) -> str:
    """The county's own spelling ("Mcdowell" from a title-cased board value -> "McDowell")."""
    c = str(county or "").replace(" County", "").strip()
    return _CANON.get(state, {}).get(c.casefold(), c)


def _ts(v: Any) -> Optional[datetime]:
    try:
        return datetime.strptime(str(v), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def valid(rec: Any) -> Optional[str]:
    """None when the record is acceptable, else the reason it is not."""
    if not isinstance(rec, dict):
        return "not an object"
    cols = rec.get("columns")
    if not isinstance(cols, list) or not cols or not set(cols) <= COUNTY_READ_COLUMNS:
        return "columns missing or not ones a county read can settle"
    st, co = str(rec.get("state") or ""), str(rec.get("county") or "")
    if co not in _COUNTIES.get(st, ()):
        return "unknown state or county"
    if not str(rec.get("source") or "").strip():
        return "no source"
    if _ts(rec.get("read_at")) is None:
        return "read_at is not YYYY-MM-DDTHH:MM:SSZ"
    ev = rec.get("evidence")
    if not isinstance(ev, dict) or ev.get("type") not in EVIDENCE_TYPES:
        return "evidence.type must be one of " + ", ".join(EVIDENCE_TYPES)
    if "jail_booking_new" in cols and not (
            ev["type"] == "lane_pass" and ev.get("comparison") == "cross_county"
            and isinstance(ev.get("rosters_read"), int) and ev["rosters_read"] >= 1):
        return "jail_booking_new needs a lane pass that ran the cross-county comparison"
    if ev["type"] == "lane_pass":
        if not str(ev.get("lane") or "").strip():
            return "a lane_pass record names its lane"
        if not isinstance(rec.get("rows_compared"), int) or rec["rows_compared"] < 0:
            return "a lane_pass record says how many board rows were compared"
    elif not str(ev.get("ref") or "").strip():
        return "a log or roll_file record cites the file (evidence.ref)"
    vd = rec.get("valid_days", DEFAULT_VALID_DAYS)
    if not isinstance(vd, (int, float)) or not 0 < vd <= 366:
        return "valid_days out of range"
    return None


def make(columns: Iterable[str], state: str, county: str, source: str, *, rows_compared: Optional[int],
         evidence: dict, read_at: Optional[datetime] = None, source_rows: Optional[int] = None,
         valid_days: float = DEFAULT_VALID_DAYS) -> dict:
    rec = {"columns": sorted(set(columns)), "state": state, "county": canonical_county(state, county),
           "source": source,
           "read_at": (read_at or datetime.now(timezone.utc)).strftime("%Y-%m-%dT%H:%M:%SZ"),
           "rows_compared": rows_compared, "source_rows": source_rows, "valid_days": valid_days,
           "evidence": dict(evidence)}
    why = valid(rec)
    if why:
        raise ValueError(f"read record refused: {why}")
    return rec


def append(path: Path, records: Iterable[dict]) -> int:
    """Append records to a .jsonl file (created with its folder). Each is checked first; one
    bad record raises and nothing is written."""
    recs = list(records)
    for r in recs:
        why = valid(r)
        if why:
            raise ValueError(f"read record refused: {why}")
    if not recs:
        return 0
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as fh:
        for r in recs:
            fh.write(json.dumps(r, sort_keys=True) + "\n")
    return len(recs)


def load(directory: Path | str = DEFAULT_DIR) -> tuple[list[dict], list[str]]:
    """(valid records, problems) from every *.jsonl in the folder. A line that does not parse or
    does not pass valid() is skipped and reported; it never credits anything."""
    out, bad = [], []
    d = Path(directory)
    for f in sorted(d.glob("*.jsonl")) if d.is_dir() else ():
        for n, line in enumerate(f.read_text().splitlines(), 1):
            if not line.strip():
                continue
            try:
                rec = json.loads(line)
            except ValueError:
                bad.append(f"{f.name}:{n}: not JSON")
                continue
            why = valid(rec)
            if why:
                bad.append(f"{f.name}:{n}: {why}")
            else:
                out.append(rec)
    return out, bad


def index(records: Iterable[dict], today: date) -> dict[tuple[str, str, str], dict]:
    """(column, state, county) -> the newest record that covers `today`."""
    best: dict[tuple[str, str, str], dict] = {}
    for r in records:
        at = _ts(r["read_at"])
        age = (today - at.date()).days
        if age < 0 or age > r.get("valid_days", DEFAULT_VALID_DAYS):
            continue
        for c in r["columns"]:
            k = (c, r["state"], r["county"])
            if k not in best or r["read_at"] > best[k]["read_at"]:
                best[k] = r
    return best


def replace_latest(path: Path, records: Iterable[dict]) -> int:
    """For a lane that reads the same counties over and over: keep one record per
    (columns, state, county, lane or ref), the newest. Returns how many the file holds."""
    recs = list(records)
    for r in recs:
        why = valid(r)
        if why:
            raise ValueError(f"read record refused: {why}")
    path = Path(path)
    have: list[dict] = []
    if path.exists():
        for line in path.read_text().splitlines():
            try:
                old = json.loads(line)
            except ValueError:
                continue
            if valid(old) is None:
                have.append(old)

    def key(r: dict) -> tuple:
        ev = r["evidence"]
        return (tuple(r["columns"]), r["state"], r["county"], ev["type"], ev.get("lane") or ev.get("ref"))
    best: dict[tuple, dict] = {}
    for r in have + recs:
        k = key(r)
        if k not in best or r["read_at"] >= best[k]["read_at"]:
            if k in best:      # keep when this county's unbroken run of records began
                r = {**r, "first_read_at": best[k].get("first_read_at") or best[k]["read_at"]}
            best[k] = r
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text("".join(json.dumps(r, sort_keys=True) + "\n" for _k, r in sorted(best.items())))
    tmp.replace(path)
    return len(best)


def is_monitoring(rec: dict) -> bool:
    """A record that says "being compared from now on", not "checked back through the past":
    the cross-county jail comparison only ever sees bookings that are new in its own pass."""
    return rec.get("evidence", {}).get("comparison") == "cross_county"


def monitoring_since(records: Iterable[dict]) -> Optional[str]:
    """Earliest start (YYYY-MM-DD) among monitoring records, or None."""
    starts = [str(r.get("first_read_at") or r["read_at"])[:10] for r in records if is_monitoring(r)]
    return min(starts) if starts else None
