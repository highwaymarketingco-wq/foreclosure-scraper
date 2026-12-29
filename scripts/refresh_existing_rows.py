#!/usr/bin/env python
"""Refresh rows already on the board from a newer scrape. DRY RUN unless --apply.

The rules (match, newer-wins, what is never overwritten) are in
foreclosure_scraper/row_refresh.py. The board must be the database one (BOARD_DB or the
checkout's .board_db_path). A dry run opens it read only and writes nothing.

Feed it the UNFILTERED scrape: the pull's row gates drop sold, redeemed and past-sale rows,
which are exactly the changes this exists to carry.

    # dry run
    python scripts/refresh_existing_rows.py --batch-dir data/pull_2026-12/vm3/<day>/<slug>/batch/stealth_leads
    python scripts/refresh_existing_rows.py --load-json rows.json
    # land it (takes the board lock, writes an undo file first)
    python scripts/refresh_existing_rows.py --batch-dir DIR --apply
    # take it back (dry run, then --apply)
    python scripts/refresh_existing_rows.py --undo data/refresh_undo/<file>.jsonl --apply
"""
from __future__ import annotations

import argparse
import collections
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from foreclosure_scraper import board_db, row_refresh, stealth_handoff_store as store  # noqa: E402
from foreclosure_scraper.web_artifact import PATCH_MAX_ROWS_PER_KEY, board_lock  # noqa: E402

# SC court index: never landed by the pull (pull plan section 4)
DEFAULT_EXCLUDE = "sc_public_index,sc_county_rosters,sc_coastal_rosters"
CHUNK = 500
_ABSENT = {"__absent__": True}


def read_inputs(json_files, batch_dirs, exclude) -> tuple[list[dict], list[str]]:
    rows: list[dict] = []
    problems: list[str] = []
    for f in json_files:
        data = json.loads(Path(f).read_text())
        rows += data.get("new_listings", []) if isinstance(data, dict) else data
    for d in map(Path, batch_dirs):
        man = store.read_manifest(d)
        if man is None:
            problems.append(f"skipped {d}: no manifest")
            continue
        man = {**man, "shards": [e for e in man["shards"]
                                 if not any(x in str(e.get("file")) for x in exclude)]}
        st: dict[str, int] = {}
        got = list(store.iter_shard_rows(d, man, st))
        if st["shards_missing"] or st["shards_corrupt"] or st["lines_bad"] or st["count_mismatch"]:
            problems.append(f"skipped {d}: incomplete {st}")
            continue
        rows += got
    return [r for r in rows
            if not any(x in str((r or {}).get("source") or "") for x in exclude)], problems


def _plan_chunk(conn, shared, keys, by_key, now, stats) -> dict[int, tuple[dict, dict, str]]:
    """{row id: (old record, new record, key)}."""
    out = {}
    for key in keys:
        cands = by_key[key]
        rows = board_db.rows_for_key(conn, key, shared, max_rows=PATCH_MAX_ROWS_PER_KEY)
        if rows is None:
            stats["unmatched"]["key_on_too_many_rows"] += len(cands)
            continue
        matched, why = row_refresh.match_rows(key, cands, rows)
        stats["unmatched"].update(why)
        recs = dict(rows)
        for lid, mine in matched.items():
            stats["rows_matched"] += 1
            new, changed, held = row_refresh.plan_row(recs[lid], mine, now)
            stats["held"].update(held)
            if held:
                stats["last_seen_kept"] += 1
            if new is None:
                continue
            if changed:
                stats["rows_changed"] += 1
                stats["changed"].update(changed)
                stats["changed_by_source"][recs[lid].get("source")] += 1
            else:
                stats["rows_seen_only"] += 1
            out[lid] = (recs[lid], new, key)
    return out


def _undo_entry(lid, key, old, new) -> dict:
    e = {"id": lid, "key": key, "before": {}, "after": {}, "raw_before": {}, "raw_after": {}}
    for f in row_refresh.FIELDS + ("last_seen",):
        if old.get(f) != new.get(f):
            e["before"][f], e["after"][f] = old.get(f), new.get(f)
    a, b = old.get("raw") or {}, new.get("raw") or {}
    for k in set(a) | set(b):
        if a.get(k) != b.get(k) or (k in a) != (k in b):
            e["raw_before"][k] = a[k] if k in a else _ABSENT
            e["raw_after"][k] = b[k] if k in b else _ABSENT
    return e


class _Undo:
    def __init__(self, path: Path):
        self.path = path

    def write(self, entries):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as fh:
            for e in entries:
                fh.write(json.dumps(e, default=str) + "\n")
            fh.flush()
            os.fsync(fh.fileno())


def refresh(rows: list[dict], *, apply: bool, undo_path: Path | None = None,
            now: datetime | None = None, limit_samples: int = 0) -> dict:
    now = now or datetime.now(timezone.utc)
    cands, skipped = row_refresh.load_candidates(rows, now)
    by_key: dict[str, list] = collections.defaultdict(list)
    for c in cands:
        by_key[c["key"]].append(c)
    keys = sorted(by_key)
    stats = {"input": len(rows), "candidates": len(cands), "skipped_input": skipped,
             "keys": len(keys), "rows_matched": 0, "rows_changed": 0, "rows_seen_only": 0,
             "last_seen_kept": 0, "written": 0, "changed": collections.Counter(), "held": collections.Counter(),
             "unmatched": collections.Counter(), "changed_by_source": collections.Counter(),
             "samples": []}

    def sample(plan):
        for lid, (old, new, _k) in plan.items():
            if len(stats["samples"]) >= limit_samples:
                return
            names = [f for f in row_refresh.FIELDS if old.get(f) != new.get(f)]
            if names:       # field values only: no names or addresses in a report
                stats["samples"].append({"id": lid, "source": old.get("source"),
                                         **{f: [old.get(f), new.get(f)] for f in names}})

    if not apply:
        conn = board_db.connect_ro()
        try:
            shared = board_db._Shared(conn)
            for i in range(0, len(keys), CHUNK):
                sample(_plan_chunk(conn, shared, keys[i:i + CHUNK], by_key, now, stats))
        finally:
            conn.close()
        return stats

    undo = _Undo(undo_path)
    for i in range(0, len(keys), CHUNK):
        chunk = keys[i:i + CHUNK]
        plan_out: dict = {}

        def plan(conn, shared):
            plan_out.update(_plan_chunk(conn, shared, chunk, by_key, now, stats))
            return {lid: new for lid, (_o, new, _k) in plan_out.items()}

        def keep(_changes):
            undo.write([_undo_entry(lid, k, o, n) for lid, (o, n, k) in plan_out.items()])

        stats["written"] += board_db.transform_rows(plan, before_commit=keep)
        sample(plan_out)
    return stats


def undo(undo_path: Path, *, apply: bool) -> dict:
    """Put back what a run wrote. A field somebody has changed since is left as it is."""
    entries = [json.loads(line) for line in undo_path.read_text().splitlines() if line.strip()]
    entries.reverse()
    stats = collections.Counter(entries=len(entries))

    def build(conn, shared):
        changes: dict[int, dict] = {}
        for e in entries:
            rec = changes.get(e["id"])
            if rec is None:
                row = conn.execute("SELECT dedupe_key, doc, shared_refs FROM listings WHERE id=?",
                                   (e["id"],)).fetchone()
                if row is None or row[0] != e["key"]:
                    stats["row_gone_or_renumbered"] += 1
                    continue
                rec = shared.inflate(json.loads(row[1]), row[2])
            raw = rec.get("raw") or {}
            n = 0
            for f, after in e["after"].items():
                if rec.get(f) == after:
                    rec[f] = e["before"][f]
                    n += 1
                else:
                    stats["fields_changed_since"] += 1
            for k, after in e["raw_after"].items():
                current = raw[k] if k in raw else _ABSENT
                if current != after:
                    stats["fields_changed_since"] += 1
                    continue
                before = e["raw_before"][k]
                if before == _ABSENT:
                    raw.pop(k, None)
                else:
                    raw[k] = before
                n += 1
            if n:
                rec["raw"] = raw
                changes[e["id"]] = rec
        stats["rows_to_restore"] = len(changes)
        return changes

    if apply:
        stats["written"] = board_db.transform_rows(build)
    else:
        conn = board_db.connect_ro()
        try:
            build(conn, board_db._Shared(conn))
        finally:
            conn.close()
    return dict(stats)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--load-json", action="append", default=[], metavar="FILE")
    ap.add_argument("--batch-dir", action="append", default=[], metavar="DIR",
                    help="a stealth_leads directory (manifest.json and shards)")
    ap.add_argument("--exclude", default=DEFAULT_EXCLUDE, help="source substrings never read")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--undo", metavar="FILE", help="reverse a run from its undo file")
    ap.add_argument("--undo-file", help="where --apply writes the undo file")
    ap.add_argument("--samples", type=int, default=5)
    ap.add_argument("--docs", default=str(ROOT / "docs"))
    a = ap.parse_args(argv)

    if not (a.undo or a.load_json or a.batch_dir):
        ap.error("give --load-json, --batch-dir or --undo")
    path = board_db.db_path()
    if path is None or not path.exists():
        print(f"no board database: set {board_db.ENV}", file=sys.stderr)
        return 2
    docs = Path(a.docs)
    if a.apply and not board_db.routes(docs):
        print(f"not applied: {path} is bound to {board_db.bound_docs()}, not {docs.resolve()}",
              file=sys.stderr)
        return 2
    undo_path = Path(a.undo_file) if a.undo_file else (
        ROOT / "data" / "refresh_undo"
        / f"refresh_{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}_{os.getpid()}.jsonl")

    def run():
        if a.undo:
            return undo(Path(a.undo), apply=a.apply)
        rows, problems = read_inputs(a.load_json, a.batch_dir,
                                     [x for x in a.exclude.split(",") if x])
        for p in problems:
            print(p, file=sys.stderr)
        out = refresh(rows, apply=a.apply, undo_path=undo_path, limit_samples=a.samples)
        out["skipped_batches"] = len(problems)
        return out

    if a.apply:
        with board_lock(docs.resolve().parent, owner="refresh_existing_rows", wait=3600,
                        max_runtime=7200):
            stats = run()
    else:
        stats = run()
    print(("APPLIED: " if a.apply else "DRY RUN: ") + json.dumps(stats, default=str))
    if a.apply and not a.undo and stats["written"]:
        print(f"undo file: {undo_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
