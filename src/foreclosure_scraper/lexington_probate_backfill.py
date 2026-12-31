"""Lexington SC probate backfill: pure logic (parse, select, patch building, pacing).

Network and board writes live in scripts/lexington_probate_backfill.py. Everything here is
testable without either.

Row states (raw.probate_screen.result, written by this backfill only):
  "match"  the whole county decedent index was screened and the owner fits a case
  "none"   the whole county decedent index was screened and nothing fits
A row has NO marker when the lookup failed or the index was short: that is "not searched", and the
row stays selected on the next pass. A failed or truncated lookup never becomes "none".
Representatives (raw.probate_index_reps) are written only when EVERY case for the row answered.
"""
from __future__ import annotations

import time
from typing import Any, Iterable, Optional

SOURCE = "lexington_probate_api"
COUNTY = "Lexington"
MIN_INDEX_ROWS = 40_000


class IndexTruncated(ValueError):
    """The estate answer is not a complete index. Nothing may be stamped from it."""


def validate_index(est: Any, prior_total: Optional[int] = None) -> list[list[str]]:
    """Estate answer -> [[case, "LAST, FIRST"], ...]. Raises IndexTruncated on anything short."""
    if not isinstance(est, list):
        raise IndexTruncated(f"estate answer is {type(est).__name__}, not a list")
    if len(est) < MIN_INDEX_ROWS:
        raise IndexTruncated(f"only {len(est)} estates (< {MIN_INDEX_ROWS})")
    if prior_total and len(est) < 0.95 * prior_total:
        raise IndexTruncated(f"{len(est)} estates is >5% below the prior index of {prior_total}")
    rows, seen = [], set()
    for e in est:
        if not isinstance(e, dict):
            continue
        k = (e.get("caseNumber"), (e.get("decedentName") or "").strip())
        if k[0] and k[1] and k not in seen:
            seen.add(k)
            rows.append([k[0], k[1]])
    if len(rows) < 0.98 * len(est):
        raise IndexTruncated(f"only {len(rows)} of {len(est)} estates have a case number and a name")
    return rows


def parse_reps(status: int, body: Any) -> Optional[list[dict]]:
    """Representatives answer -> trimmed list, [] when the case has none listed, None when the
    lookup did not answer (not searched). Never turns a bad answer into []."""
    if status != 200 or not isinstance(body, list):
        return None
    out = []
    for r in body:
        if not isinstance(r, dict):
            return None  # a malformed row means the answer cannot be trusted
        out.append({k: (str(r[k]).strip() if r.get(k) not in (None, "") else None)
                    for k in ("prName", "prAddress", "attorneyName", "attorneyAddress", "attorneyPhoneNumber")})
    return out


def _raw(rec: dict) -> dict:
    r = rec.get("raw")
    return r if isinstance(r, dict) else {}


def row_state(rec: dict) -> str:
    """finished | other_source | needs_screen | needs_reps"""
    raw = _raw(rec)
    scr = raw.get("probate_screen")
    if isinstance(scr, dict) and scr.get("source") == SOURCE and scr.get("result") in ("match", "none"):
        if scr["result"] == "match" and not (isinstance(raw.get("probate_index_reps"), dict)
                                             and raw["probate_index_reps"].get("source") == SOURCE):
            return "needs_reps"
        return "finished"
    pr = raw.get("probate")
    if raw.get("probate_index_match") or (isinstance(pr, dict) and (pr.get("case_number") or pr.get("es_case_number"))):
        return "other_source"
    return "needs_screen"


def is_lexington_sc(rec: dict) -> bool:
    return (rec.get("state") == "SC"
            and (rec.get("county") or "").strip().title().replace(" County", "") == COUNTY)


def screen_marker(result: str, index_date: str, index_total: int) -> dict:
    return {"source": SOURCE, "result": result, "index_date": index_date, "index_total": index_total}


def cases_of(match_list: Iterable[dict]) -> list[str]:
    seen: list[str] = []
    for m in match_list or []:
        c = m.get("case_number")
        if c and c not in seen:
            seen.append(c)
    return seen


def reps_patch(cases: list[str], reps_by_case: dict[str, Optional[list[dict]]], fetched: str) -> Optional[dict]:
    """None unless every case answered (a partial answer is not searched)."""
    if not cases or any(reps_by_case.get(c) is None for c in cases):
        return None
    return {"raw": {"probate_index_reps": {"source": SOURCE, "fetched": fetched,
                                           "cases": {c: reps_by_case[c] for c in cases}}}}


def batches(items: list, size: int) -> Iterable[list]:
    for i in range(0, len(items), size):
        yield items[i:i + size]


class Pacer:
    """Polite pacing with exponential backoff on 429/5xx. Injectable clock/sleep for tests."""

    def __init__(self, base: float = 0.6, cap: float = 120.0, sleep=time.sleep) -> None:
        self.base, self.cap, self.sleep = base, cap, sleep
        self.penalty = 0.0
        self.backoffs = 0

    def ok(self) -> None:
        self.penalty = max(0.0, self.penalty / 2 - 0.1)
        self.sleep(self.base + self.penalty)

    def limited(self, retry_after: Optional[float] = None) -> float:
        self.backoffs += 1
        self.penalty = min(self.cap, max(self.penalty * 2, 5.0))
        wait = max(self.penalty, retry_after or 0.0)
        self.sleep(wait)
        return wait
