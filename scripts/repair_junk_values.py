#!/usr/bin/env python
"""Take junk_values' placeholders off the database board, with an undo file. DRY RUN by default.

    python scripts/repair_junk_values.py --db board.db                    # counts, writes nothing
    python scripts/repair_junk_values.py --db board.db --apply            # repair
    python scripts/repair_junk_values.py --db board.db --undo <file>      # put it back

Removed values stay on the row in raw['junk_removed']. No row is added or deleted. Where removing
a hash parcel id or a road name would move a row onto a key another row holds, that identity field
is kept and every other change still applies (counted). The dry run works keys out the same way, so
its counts are what --apply does. Each batch's undo lines are on disk before the batch commits.
Undo restores only rows still as this script left them (a rebuilt raw['equity'] does not count).
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))

from foreclosure_scraper import board_db, junk_values as jv, tax_ingest_guard as guard  # noqa: E402
from foreclosure_scraper.models import record_url  # noqa: E402

BATCH = 2000
_FIELDS = ("street_address", "acreage", "market_value", "tax_value", "assessed_value",
           "parcel_id", "source_url", "listing_type")
_RAW = (jv.MARK, "equity", guard.MARK)
# cheap pre-filter; repair_record() is the decision
_SELECT = """SELECT id FROM listings WHERE
    (json_extract(doc,'$.street_address') IS NOT NULL
     AND (ltrim(json_extract(doc,'$.street_address'),' #') LIKE '0%'
          OR json_extract(doc,'$.street_address') NOT GLOB ' *[1-9]*'))
    OR json_extract(doc,'$.acreage') < ?
    OR json_extract(doc,'$.market_value') <= ?
    OR source LIKE '%wildfire%'"""


def repair_record(rec: dict, today: str, keep_identity: bool = False) -> tuple[dict, list[str]]:
    """(repaired copy, what changed). Pure. keep_identity leaves street_address and parcel_id."""
    new = json.loads(json.dumps(rec, default=str))
    raw = new["raw"] = new.get("raw") if isinstance(new.get("raw"), dict) else {}
    done: list[str] = []
    found = jv.field_junk(new)
    if keep_identity:
        found.pop("street_address", None)
    for f in found:
        new[f] = None
        done.append(f if f != "street_address" else jv.street_junk(found[f]))
    jv.drop_junk_equity(raw, found)
    if jv.is_unproven_wildfire_lien(new):
        found["listing_type"] = new["listing_type"]
        new["listing_type"] = "tax_bill_not_due"
        raw[guard.MARK] = jv.lien_mark(today)
        done.append("unproven_wildfire_lien")
    if not keep_identity and jv.is_hash_parcel(new.get("source"), new.get("parcel_id")):
        found["parcel_id"] = new["parcel_id"]
        new["source_url"] = record_url(new.get("source_url") or new["source"], new["parcel_id"])
        new["parcel_id"] = None
        done.append("hash_parcel_id")
    if found:
        raw[jv.MARK] = {**(raw.get(jv.MARK) or {}), **found}
    return new, done


def _held(conn, key: str, lid: int, moved=(), taken=()) -> bool:
    """Another row holds `key`. moved / taken: the re-keys a dry run has only made on paper."""
    if key in taken:
        return True
    return any(r[0] != lid and r[0] not in moved
               for r in conn.execute("SELECT id FROM listings WHERE dedupe_key=?", (key,)))


def _plan(conn, lid: int, cur_key: str, rec: dict, today: str, moved, taken):
    """(repaired copy, what changed, key to store, what was kept). A row is re-keyed only when its
    computed identity changes; one that would land on another row's key keeps its identity."""
    old = board_db._light_key(json.loads(board_db._ENC.encode(rec)))
    new, done = repair_record(rec, today)
    key = board_db._light_key(json.loads(board_db._ENC.encode(new)))
    if key == old:
        return new, done, cur_key, []
    if key == cur_key or not _held(conn, key, lid, moved, taken):
        return new, done, key, []
    safe, safe_done = repair_record(rec, today, keep_identity=True)
    lost = sorted(set(done) - set(safe_done))
    return safe, safe_done, cur_key, [f"kept (dropping it would share a row key): {x}" for x in lost]


def _write(conn, shared, lid: int, key: str, rec: dict) -> None:
    """Store `rec` at row `lid` under `key`."""
    rec = json.loads(board_db._ENC.encode(rec))
    vals = board_db._row_values(rec, shared)
    conn.execute("UPDATE listings SET dedupe_key=?, state=?, county=?, source=?, parcel_id=?,"
                 " shared_refs=?, doc=?, updated_at=? WHERE id=?", (key, *vals[1:], lid))
    conn.execute("DELETE FROM sigs WHERE listing_id=?", (lid,))
    conn.executemany("INSERT OR IGNORE INTO sigs(sig,listing_id) VALUES (?,?)",
                     [(s, lid) for s in board_db._row_sig_hashes(rec)])


def _snapshot(rec: dict) -> dict:
    raw = rec.get("raw") or {}
    return {"fields": {f: rec.get(f) for f in _FIELDS}, "raw": {k: raw[k] for k in _RAW if k in raw}}


def _no_equity(snap: dict) -> dict:
    """A snapshot without raw['equity'], which a regrade rebuilds."""
    return {"fields": snap["fields"], "raw": {k: v for k, v in snap["raw"].items() if k != "equity"}}


def _batches(seq: list):
    for i in range(0, len(seq), BATCH):
        yield seq[i:i + BATCH]


def run(db: Path, apply: bool, undo_out: Path | None = None) -> dict:
    conn = board_db.connect(db) if apply else _readonly(db)
    shared = board_db._Shared(conn)
    ids = [r[0] for r in conn.execute(_SELECT, (jv.MIN_ACRES, jv.MAX_JUNK_VALUE))]
    today = datetime.now().date().isoformat()
    counts, by_source = Counter(), Counter()
    moved, taken = set(), set()                  # dry run only: re-keys not written
    out = None
    if apply:
        undo_out.parent.mkdir(parents=True, exist_ok=True)
        out = undo_out.open("x", encoding="utf-8")
    for chunk in _batches(ids):
        if apply:
            conn.execute("BEGIN IMMEDIATE")
        lines, wrote = [], 0
        for lid in chunk:
            row = conn.execute("SELECT dedupe_key, doc, shared_refs FROM listings WHERE id=?", (lid,)).fetchone()
            if not row:
                continue
            rec = shared.inflate(json.loads(row[1]), row[2])
            new, done, key, kept = _plan(conn, lid, row[0], rec, today, moved, taken)
            counts.update(kept)
            if not done:
                continue
            if apply:
                line = {"id": lid, "key": key, "before_key": row[0],
                        "before_key_shared": _held(conn, row[0], lid), "before": _snapshot(rec),
                        "after": _snapshot(json.loads(board_db._ENC.encode(new)))}
                _write(conn, shared, lid, key, new)
                lines.append(json.dumps(line, default=str))
                wrote += 1
            elif key != row[0]:
                moved.add(lid)
                taken.add(key)
            counts.update(done)
            counts["rows"] += 1
            by_source[(done[0], rec.get("source"))] += 1
        if apply:
            out.write("".join(x + "\n" for x in lines))
            out.flush()
            os.fsync(out.fileno())
            if wrote:
                board_db._bump(conn)
            conn.execute("COMMIT")
    if out:
        out.close()
    conn.close()
    return {"counts": dict(counts), "by_source": by_source}


def undo(db: Path, path: Path) -> dict:
    conn = board_db.connect(db)
    shared = board_db._Shared(conn)
    counts = Counter()
    with path.open(encoding="utf-8") as fh:
        entries = [json.loads(x) for x in fh if x.strip()]
    for chunk in _batches(entries[::-1]):
        with board_db.write_txn(conn):
            wrote = 0
            for e in chunk:
                row = conn.execute("SELECT dedupe_key, doc, shared_refs FROM listings WHERE id=?",
                                   (e["id"],)).fetchone()
                rec = shared.inflate(json.loads(row[1]), row[2]) if row else None
                if rec is None or row[0] != e["key"] or _no_equity(_snapshot(rec)) != _no_equity(e["after"]):
                    counts["skipped: row changed since the repair"] += 1
                    continue
                before = e["before_key"]
                if before != row[0] and not e["before_key_shared"] and _held(conn, before, e["id"]):
                    counts["skipped: old key now held by another row"] += 1
                    continue
                rec.update(e["before"]["fields"])
                # equity is only put back when the repair removed it; else a later regrade's stays
                removed_equity = "equity" in e["before"]["raw"] and "equity" not in e["after"]["raw"]
                for k in _RAW:
                    if k != "equity" or removed_equity:
                        rec["raw"].pop(k, None)
                        if k in e["before"]["raw"]:
                            rec["raw"][k] = e["before"]["raw"][k]
                _write(conn, shared, e["id"], before, rec)
                wrote += 1
            counts["restored"] += wrote
            if wrote:
                board_db._bump(conn)
    conn.close()
    return dict(counts)


def _readonly(db: Path):
    import sqlite3
    return sqlite3.connect(f"file:{db}?mode=ro", uri=True, isolation_level=None)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", required=True)
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--apply", action="store_true")
    g.add_argument("--undo", metavar="FILE")
    ap.add_argument("--undo-out", default="")
    a = ap.parse_args(argv)
    db = Path(a.db).expanduser().resolve()
    if not db.is_file():
        ap.error(f"no database at {db}")
    if a.undo:
        print(undo(db, Path(a.undo)))
        return 0
    out = Path(a.undo_out) if a.undo_out else db.parent / "data" / "undo" / (
        f"junk_values_{datetime.now():%Y%m%d_%H%M%S}.jsonl")
    res = run(db, a.apply, out)
    for k, v in sorted(res["counts"].items(), key=lambda x: -x[1]):
        print(f"{v:>9,}  {k}")
    print("top (first change, source):")
    for (what, src), v in res["by_source"].most_common(20):
        print(f"{v:>9,}  {what:<24} {src}")
    print(f"APPLIED. undo file: {out}" if a.apply else "DRY RUN: nothing written.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
