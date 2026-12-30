#!/usr/bin/env python3
"""Put back the houses the phantom-house step removed from rows that do describe one.

scripts/fix_rutherford_and_hot_rows.py took a house off where the county showed building value 0.
A row with bedrooms, bathrooms, a year built or an assessor card with beds and baths is not proof
of an empty lot. For those rows this restores property_kind and living_sqft from that run's undo
file and drops the vacant mark. A row changed since (no longer land with that mark) is left alone.
Nothing else from that run is undone.

Dry run by default. --apply writes by row id with an undo file; --undo FILE [--apply] takes the
restore back. --ids-out lists the rows for, in order:
  scripts/recompute_valuation_streaming.py --ids-file IDS.txt --apply
  scripts/score_board_streaming.py --only-ids IDS.json --by-id --refresh-equity --apply
  scripts/fix_hot_county_check.py --refresh-equity IDS.json --apply
  scripts/restamp_after_read_fixes.py --also-ids IDS.json --apply
"""
from __future__ import annotations

import argparse
import gzip
import json
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))

from foreclosure_scraper import board_db  # noqa: E402
from foreclosure_scraper.web_artifact import board_lock, patch_rows_by_id  # noqa: E402

UNDO_DIR = REPO / "data" / "undo"
BASIS = "county building value 0"
FIELDS = ("property_kind", "living_sqft")


def read_jsonl(path: Path) -> list:
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rt") as fh:
        return [json.loads(line) for line in fh if line.strip()]


def has_house_facts(row: dict) -> bool:
    card = (row.get("raw") or {}).get("assessor_card_check")
    return any(row.get(k) for k in ("bedrooms", "bathrooms", "year_built")) \
        or bool(isinstance(card, dict) and card.get("beds_baths"))


def change_for(row: dict, was: dict) -> tuple[dict, dict]:
    """(patch, old values) for one stored row and its entry in the removing run's undo file."""
    mark = (row.get("raw") or {}).get("vacant_per_county")
    if not (isinstance(mark, dict) and mark.get("basis") == BASIS and row.get("property_kind") == "land"
            and not row.get("living_sqft") and "property_kind" in was and has_house_facts(row)):
        return {}, {}
    patch = {f: was[f] for f in FIELDS if f in was}
    old = {f: row.get(f) for f in patch}
    patch["raw"] = {"vacant_per_county": board_db.DELETE_RAW_FIELD}
    old["raw"] = {"vacant_per_county": mark}
    return patch, old


def write(patches: dict) -> int:
    with board_lock(REPO, owner="restore_phantom_houses", wait=1800, poll=10):
        res = patch_rows_by_id(patches, {"restore_phantom_houses": f"{len(patches)} ids"}, docs_dir=REPO / "docs")
    return int(res.get("applied") or 0)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--undo", default="")
    ap.add_argument("--from-undo", default="", help="the removing run's undo file (default: every one in data/undo)")
    ap.add_argument("--ids-out", default="")
    args = ap.parse_args(argv)
    if args.undo:
        patches = {}
        for u in read_jsonl(Path(args.undo)):
            old = dict(u["old"])
            old["raw"] = {k: board_db.DELETE_RAW_FIELD if v is None else v for k, v in old["raw"].items()}
            patches[u["id"]] = dict(old, _expect_key=u["key"])
        print(f"undo: {len(patches):,} rows")
        print(f"RESTORED: {write(patches):,}" if args.apply else "DRY RUN: nothing written.")
        return 0
    sources = [Path(args.from_undo)] if args.from_undo else \
        sorted(UNDO_DIR.glob("fix_rutherford_and_hot_rows_*.jsonl*"))
    if not sources:
        sys.exit("no undo file of fix_rutherford_and_hot_rows found: pass --from-undo")
    was = {}
    for path in sources:
        for u in read_jsonl(path):
            if "property_kind" in u["old"]:
                was.setdefault(u["id"], u)          # the earliest run holds the original house
    conn = board_db.connect_ro(board_db.db_path())
    shared = board_db._Shared(conn)
    patches, undo, skipped = {}, [], 0
    for lid, u in sorted(was.items()):
        rec = conn.execute("SELECT dedupe_key, doc, shared_refs FROM listings WHERE id = ?", (lid,)).fetchone()
        if not rec or rec[0] != u["key"]:
            skipped += 1
            continue
        patch, old = change_for(shared.inflate(json.loads(rec[1]), rec[2]), u["old"])
        if not patch:
            continue
        patches[lid] = dict(patch, _expect_key=rec[0])
        undo.append({"id": lid, "key": rec[0], "old": old})
    print(f"rows the removing run changed the kind of: {len(was):,}; not found or re-keyed: {skipped:,}")
    print(f"houses to put back: {len(patches):,}")
    print("ids:", " ".join(str(i) for i in sorted(patches)))
    if args.ids_out:
        Path(args.ids_out + ".json").write_text(json.dumps(sorted(patches)))
        Path(args.ids_out + ".txt").write_text("".join(f"{i}\n" for i in sorted(patches)))
    if not args.apply or not patches:
        print("DRY RUN: nothing written." if not args.apply else "nothing to write.")
        return 0
    UNDO_DIR.mkdir(parents=True, exist_ok=True)
    path = UNDO_DIR / f"restore_phantom_houses_{time.strftime('%Y%m%dT%H%M%S')}.jsonl"
    path.write_text("".join(json.dumps(u, default=str) + "\n" for u in undo))
    print(f"undo file: {path}")
    print(f"APPLIED: {write(patches):,} rows.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
