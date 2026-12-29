"""Keep a backfill from repeating work: rows whose result can never be saved, passes with
nothing left to do, and rows another machine's copy of the same lane is working.

patch_existing_rows() refuses a patch whose key is weak (url:, a weak addr: or a weak
case: key) and names more than one board row. A backfill that selects such a row pays for
the lookup, has the save refused, and selects the same row again on its next pass. The
helpers here let a backfill drop those rows before any lookup, and let a supervised loop
rest once a pass finds nothing left to look up.
"""
from __future__ import annotations

import json
import os
import time
import zlib
from collections import Counter
from pathlib import Path
from typing import Iterable

from . import board_db
from .models import Listing
from .web_artifact import (
    _APPEND_SIG_FIELDS, _is_weak_identity_key, patch_existing_rows, patch_rows_by_id,
)


def unpatchable_keys(key_counts: Counter | dict) -> set[str]:
    """Keys patch_existing_rows() would refuse: weak and held by more than one row."""
    return {k for k, n in key_counts.items() if n > 1 and _is_weak_identity_key(k)}


#: Source families whose owner field is the owner AS OF AN OLD RECORD, not today's. A
#: demolition permit names whoever owned the property when the permit was pulled (the
#: Mecklenburg feed's `ownname`; 4,897 of its 9,577 rows are permits from 2015 or earlier),
#: so a person lookup on that name says nothing about who owns the property now.
_STALE_OWNER_SOURCE_MARKS = ("demolition_permit",)


def owner_unconfirmed_for_person_lookup(rec: dict) -> bool:
    """True for a row a PERSON lookup (prison, incarceration, jail) must skip: its source
    family carries an as-of-the-record owner (_STALE_OWNER_SOURCE_MARKS) AND that owner has
    not been confirmed against a current parcel record. Confirmed means the owner-mailing
    pass wrote raw['parcel_record_owner'] and found no difference, or the same surname
    (raw['owner_of_record_differs'] absent or class 'same_surname'). Every other source is
    never skipped by this rule."""
    source = str(rec.get("source") or "")
    if not any(m in source for m in _STALE_OWNER_SOURCE_MARKS):
        return False
    raw = rec.get("raw") if isinstance(rec.get("raw"), dict) else {}
    pro = raw.get("parcel_record_owner")
    if not (isinstance(pro, dict) and pro.get("name")):
        return True
    differs = raw.get("owner_of_record_differs")
    return isinstance(differs, dict) and differs.get("class") != "same_surname"


def select_patchable(records: Iterable[dict], wanted_states: tuple[str, ...],
                     needed_raw_keys: tuple[str, ...], watch_keys: tuple[str, ...],
                     skip=None) -> tuple[dict[str, Listing], dict[str, dict], int]:
    """Build the light rows a state-scoped backfill enriches, without the rows it could
    never save.

    Keys are counted over every board row, not only the wanted states, because the save
    step counts matches over the whole board. Returns (keyed, before, dropped): `keyed`
    maps dedupe key to a light Listing carrying only `needed_raw_keys`, `before` holds
    each row's `watch_keys` values as they were, `dropped` is the number of keys left out.
    """
    keyed: dict[str, Listing] = {}
    before: dict[str, dict] = {}
    counts: Counter = Counter()
    for rec in records:
        if not isinstance(rec, dict):
            continue
        li = Listing.model_construct(**{k: rec.get(k) for k in _APPEND_SIG_FIELDS})
        try:
            key = li.dedupe_key()
        except Exception:  # noqa: BLE001 - a row too malformed to key cannot be patched
            continue
        counts[key] += 1
        if rec.get("state") not in wanted_states:
            continue
        if skip is not None and skip(rec):      # counted above: the key count is board-wide
            continue
        full_raw = rec.get("raw") if isinstance(rec.get("raw"), dict) else {}
        li.raw = {k: full_raw[k] for k in needed_raw_keys if k in full_raw}
        keyed[key] = li
        before[key] = {k: li.raw.get(k) for k in watch_keys}
    dropped = 0
    for key in unpatchable_keys(counts):
        if keyed.pop(key, None) is not None:
            before.pop(key, None)
            dropped += 1
    return keyed, before, dropped


def select_rows_by_id(rows: Iterable[tuple[int, str, dict]], wanted_states: tuple[str, ...],
                      needed_raw_keys: tuple[str, ...], watch_keys: tuple[str, ...],
                      skip=None) -> tuple[dict[int, Listing], dict[int, dict], dict[int, str]]:
    """select_patchable() for a writer that saves by ROW ID (web_artifact.patch_rows_by_id).

    select_patchable() keeps ONE row per dedupe key, and its caller patches by key, so on a
    key held by several rows (a parcel number carrying many addresses, 2026-12-23: 6,358
    parcel keys) one row's owner is looked up and the result is stamped on every row of the
    key. A fact about a person (a prison or jail match, a "checked, no match" stamp) then
    lands on rows owned by somebody else. Here every wanted row is kept, under its own id,
    and nothing is left out for sharing a key: by id, every row can be saved.

    `rows` is board_db.iter_records_with_ids(). Returns (by_id, before, key_of): a light
    Listing per row id carrying only `needed_raw_keys`, each row's `watch_keys` values as
    they were, and the stored key read beside each id (the _expect_key of its patch).
    """
    by_id: dict[int, Listing] = {}
    before: dict[int, dict] = {}
    key_of: dict[int, str] = {}
    for lid, key, rec in rows:
        if not isinstance(rec, dict) or rec.get("state") not in wanted_states or not key:
            continue
        if skip is not None and skip(rec):      # e.g. owner_unconfirmed_for_person_lookup
            continue
        li = Listing.model_construct(**{k: rec.get(k) for k in _APPEND_SIG_FIELDS})
        full_raw = rec.get("raw") if isinstance(rec.get("raw"), dict) else {}
        li.raw = {k: full_raw[k] for k in needed_raw_keys if k in full_raw}
        by_id[lid] = li
        before[lid] = {k: li.raw.get(k) for k in watch_keys}
        key_of[lid] = key
    return by_id, before, key_of


def changed_patches_by_id(by_id: dict[int, Listing], before: dict[int, dict],
                          key_of: dict[int, str], watch_keys: tuple[str, ...],
                          ) -> dict[int, dict]:
    """The patch_rows_by_id() patches for the rows whose `watch_keys` changed: each row's own
    values, under its own id, with the key it was read under."""
    patches: dict[int, dict] = {}
    for lid, li in by_id.items():
        raw = li.raw if isinstance(li.raw, dict) else {}
        changed = {k: raw.get(k) for k in watch_keys}
        if changed != before[lid]:
            patches[lid] = {"_expect_key": key_of[lid], "raw": changed}
    return patches


def mark_idle(marker: Path, idle: bool) -> None:
    """Record (or clear) that a pass found nothing left to look up."""
    marker = Path(marker)
    if idle:
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text(time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()) + "\n")
    else:
        marker.unlink(missing_ok=True)


def resting(marker: Path, rest_hours: float, now: float | None = None) -> bool:
    """True while an idle marker is younger than `rest_hours`."""
    try:
        age = (time.time() if now is None else now) - Path(marker).stat().st_mtime
    except OSError:
        return False
    return age < rest_hours * 3600


# ---- saving the rows a shared key cannot name ---------------------------------------------
def save_by_key_or_id(items: list[tuple[int, str, dict]], summary: dict, docs_dir: Path | str,
                      ) -> dict:
    """Save one patch per row of a database-routed board. `items` is (row id, stored key,
    patch) as read by board_db.iter_records_with_ids().

    A row that is alone on its key is saved by key, as before (so PATCH_EXPORT_DIR still
    carries it to the other machines). A row that shares its key is saved by row id: by key
    the save is refused for a weak or wide key, and otherwise writes one row's answer onto
    every row of the key, so the same rows came back pass after pass (backfill_tax_aging:
    6,564 patches dropped as collisions on every pass). By-id saves stay on this machine: a
    by-key export could not say which row they mean. An identity field (street_address) is
    left out of a by-id patch, which never re-keys a row.

    Returns {by_key, by_id, applied_by_key, applied_by_id, applied}."""
    counts = board_db.key_counts(k for _, k, _ in items if k)
    by_key: dict[str, dict] = {}
    by_id: dict[int, dict] = {}
    for lid, key, patch in items:
        if key and counts.get(key) == 1:
            by_key[key] = patch
            continue
        one = {f: v for f, v in patch.items() if f not in board_db.IDENTITY_FIELDS}
        if one:
            by_id[lid] = {**one, "_expect_key": key}
    done_key = patch_existing_rows(by_key, summary, docs_dir=docs_dir)["applied"] if by_key else 0
    done_id = patch_rows_by_id(by_id, summary, docs_dir=docs_dir)["applied"] if by_id else 0
    return {"by_key": len(by_key), "by_id": len(by_id), "applied_by_key": done_key,
            "applied_by_id": done_id, "applied": done_key + done_id}


# ---- one lane on several machines ---------------------------------------------------------
# Each machine keeps its own board and never sees the other machines' saves, so two copies of
# a lane that both walk the board in order look up the same rows. A shard gives each machine
# a fixed, disjoint part of the rows: "i/n" keeps the rows whose key hashes to i modulo n.

def parse_shard(text: str | None) -> tuple[int, int] | None:
    """'1/2' -> (1, 2). Empty or None -> None (no shard: every row). Anything else raises."""
    if text is None or not str(text).strip():
        return None
    try:
        i, n = (int(part) for part in str(text).strip().split("/"))
    except ValueError as exc:
        raise ValueError(f"shard must look like '0/2', got {text!r}") from exc
    if n < 1 or not 0 <= i < n:
        raise ValueError(f"shard {text!r}: need 0 <= index < count")
    return i, n


def machine_shard(repo: Path, cli_value: str | None = None,
                  lane: str | None = None) -> tuple[int, int] | None:
    """This machine's shard for `lane`: the command line, else $BOARD_SHARD, else the
    one-line file <repo>/var/board_shard.<lane>, else <repo>/var/board_shard. The files are
    per machine and not in git, so every way a lane is launched on that machine (cron, a
    supervisor, by hand) gets the same part. Shards are per lane because each lane runs on
    its own set of machines."""
    if cli_value:
        return parse_shard(cli_value)
    env = os.environ.get("BOARD_SHARD")
    if env:
        return parse_shard(env)
    names = ([f"board_shard.{lane}"] if lane else []) + ["board_shard"]
    for name in names:
        f = Path(repo) / "var" / name
        if f.is_file():
            lines = f.read_text().splitlines()
            return parse_shard(lines[0] if lines else "")
    return None


def in_shard(key: str, shard: tuple[int, int] | None) -> bool:
    """True when `key` belongs to `shard` (always True with no shard). The hash is CRC32 of
    the key text, so it is the same on every machine and every run."""
    if shard is None:
        return True
    i, n = shard
    return zlib.crc32(key.encode("utf-8")) % n == i


def load_key_file(path: Path | str | None) -> set[str]:
    """Keys, one per line, that another machine has already finished; a missing file is empty."""
    if not path:
        return set()
    p = Path(path)
    if not p.is_file():
        return set()
    with p.open(encoding="utf-8") as fh:
        return {line.rstrip("\n") for line in fh if line.strip()}


# ---- rows a lane keeps loading and never finishes ------------------------------------------
class UnreachedRows:
    """Remember rows a pass loaded but could not finish (a lookup that errored, a row the
    enricher returns on without a stamp), so they do not fill every later batch.

    A row loaded `limit` passes in a row without being finished rests for `rest_hours`,
    then gets one more try; each further failed try lengthens the rest by another
    `rest_hours`, up to `max_rest_days`. A flaky network therefore never drops a row for
    good, a host that is down for this machine no longer holds the whole lane at the same
    rows, and rows that never finish drift out of the way instead of returning every day.
    Kept in a small JSON file beside the checkout (per machine, not in git)."""

    def __init__(self, path: Path | str, limit: int = 3, rest_hours: float = 24.0,
                 max_rest_days: float = 30.0):
        self.path = Path(path)
        self.limit = limit
        self.rest_s = rest_hours * 3600
        self.max_rest_s = max_rest_days * 86400
        self.rows: dict[str, list] = {}
        try:
            data = json.loads(self.path.read_text())
            if isinstance(data, dict):
                self.rows = {k: v for k, v in data.items()
                             if isinstance(v, list) and len(v) == 2}
        except (OSError, ValueError):
            pass

    def resting(self, key: str, now: float | None = None) -> bool:
        entry = self.rows.get(key)
        if not entry or entry[0] < self.limit:
            return False
        rest = min(self.rest_s * (entry[0] - self.limit + 1), self.max_rest_s)
        return ((time.time() if now is None else now) - entry[1]) < rest

    def record(self, key: str, finished: bool, now: float | None = None) -> None:
        if finished:
            self.rows.pop(key, None)
            return
        entry = self.rows.get(key) or [0, 0]
        self.rows[key] = [entry[0] + 1, time.time() if now is None else now]

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(self.path.suffix + ".tmp")
        tmp.write_text(json.dumps(self.rows))
        os.replace(tmp, self.path)
