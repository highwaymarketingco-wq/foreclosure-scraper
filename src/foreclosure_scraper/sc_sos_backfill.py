"""Resumable SC SoS entity backfill: selection, result store, patch building.

Pure functions (no network, no board writes) so they can be unit tested.

Rules (silent-success guards):
  * A name is only ``answered`` when the site returned a results table or the
    explicit "No Results" block. Every other outcome (HTTP 500, rate limit,
    truncated page, rejected token) is stored as ``not_searched`` and the name
    stays in the queue. ``found`` is never False because a lookup failed.
  * Selection takes only board rows still missing raw['sc_sos_entity'].
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Iterable, Optional

from .sc_sos_entity_http import clean_name, norm_core, search_term

_LIGHT = ("state", "county", "parcel_id", "street_address", "zip_code",
          "case_number", "source_url")


def row_name(rec: dict) -> str:
    return rec.get("owner_name") or rec.get("defendant") or ""


def needs_lookup(rec: dict, is_entity) -> bool:
    """True for an SC entity-owned row that has no sc_sos_entity yet."""
    if rec.get("state") != "SC":
        return False
    nm = row_name(rec)
    if not nm or not is_entity(clean_name(nm)):
        return False
    raw = rec.get("raw") if isinstance(rec.get("raw"), dict) else {}
    if raw.get("sc_sos_entity"):
        return False
    return len(search_term(nm)) >= 3


def build_queue(recs: Iterable[dict], is_entity, key_fn) -> dict:
    """Group missing rows by distinct normalized name.

    Returns {"names": {key: {"name": first spelling, "rows": [(dedupe_key, spelling)]}},
             "rows_missing": int, "rows_no_key": int}"""
    names: dict[str, dict] = {}
    missing = no_key = 0
    for rec in recs:
        if not needs_lookup(rec, is_entity):
            continue
        missing += 1
        k = key_fn(rec)
        if k is None:
            no_key += 1
            continue
        nm = row_name(rec)
        ent = names.setdefault(norm_core(nm), {"name": clean_name(nm), "rows": []})
        ent["rows"].append((k, nm))
    return {"names": names, "rows_missing": missing, "rows_no_key": no_key}


def order_queue(queue: dict, finished: set[str]) -> list[str]:
    """Name keys not yet answered, most board rows covered first (ties: name)."""
    todo = [k for k in queue["names"] if k not in finished]
    todo.sort(key=lambda k: (-len(queue["names"][k]["rows"]), k))
    return todo


class ResultStore:
    """Append-only JSONL, one line per attempt. The latest line per key wins, but
    an ``answered`` line is never overridden by a later failure."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.by_key: dict[str, dict] = {}
        if self.path.exists():
            with self.path.open() as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        r = json.loads(line)
                    except ValueError:
                        continue  # torn last line from a crash: ignore
                    self._merge(r)

    def _merge(self, r: dict) -> None:
        k = r.get("key")
        if not k:
            return
        cur = self.by_key.get(k)
        if cur and cur.get("status") == "answered" and r.get("status") != "answered":
            return
        self.by_key[k] = r

    def answered(self) -> set[str]:
        return {k for k, r in self.by_key.items() if r.get("status") == "answered"}

    def add(self, key: str, name: str, rec: Optional[dict], error: Optional[str]) -> dict:
        """rec is a lookup() record, or None when the lookup failed."""
        if rec is not None and rec.get("found") in (True, False) and not rec.get("error"):
            r = {"key": key, "name": name, "status": "answered", "record": rec}
        else:
            r = {"key": key, "name": name, "status": "not_searched",
                 "error": (error or (rec or {}).get("error") or "unknown")[:200]}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a") as fh:
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")
        self._merge(r)
        return r


def build_patches(queue: dict, answered: dict[str, dict],
                  collisions: Optional[set] = None) -> tuple[dict, dict]:
    """Patches {dedupe_key: {"raw": {"sc_sos_entity": rec}}} for missing rows whose
    name has an answered result. Keys that occur on more than one queued row are
    skipped (counted) since a patch applies to every row with that key."""
    # a key shared by rows of the SAME entity is one property listed twice: safe.
    # shared by different entities: ambiguous identity, skip.
    owners: dict[str, set] = {}
    for nk, ent in queue["names"].items():
        for k, _ in ent["rows"]:
            owners.setdefault(k, set()).add(nk)
    key_counts = {k: len(v) for k, v in owners.items()}
    patches: dict[str, dict] = {}
    skipped_collision = 0
    for nk, ent in queue["names"].items():
        res = answered.get(nk)
        if not res:
            continue
        for k, spelling in ent["rows"]:
            if key_counts[k] > 1:
                skipped_collision += 1
                continue
            patches[k] = {"raw": {"sc_sos_entity": {**res["record"], "name": spelling}}}
    return patches, {"skipped_collision": skipped_collision}
