#!/usr/bin/env python3
"""Apply a Mac-to-VM patch file (from push_mac_to_vm_key.py) on this VM's own board_db.
Additive-only: a row whose raw already carries the key is left untouched (never overwritten),
regardless of value -- the "newer wins" comparison is deferred until Listing.merge's per-block
timestamp convention lands; until then, "already present" always wins on the VM side.
--dry-run prints counts only. --apply writes an undo file first (the exact dedupe_keys this
run will add the key to, so a revert is just "delete raw[key] for these keys"), then patches.
"""
from __future__ import annotations
import argparse
import gzip
import json
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))

from foreclosure_scraper import board_db  # noqa: E402
from foreclosure_scraper.models import Listing  # noqa: E402
from foreclosure_scraper.web_artifact import patch_existing_rows  # noqa: E402

_SIG_FIELDS = ("state", "county", "parcel_id", "street_address", "zip_code",
               "case_number", "source_url", "listing_type")


def _dedupe_key(rec: dict):
    light = Listing.model_construct(**{k: rec.get(k) for k in _SIG_FIELDS})
    try:
        return light.dedupe_key()
    except Exception:  # noqa: BLE001
        return None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--patch-file", required=True)
    ap.add_argument("--apply", action="store_true", help="without this, dry run only")
    ap.add_argument("--min-free-gb", type=float, default=6.0,
                     help="refuse to apply if free disk after the estimated growth "
                          "would drop below this many GiB (default 6, the VM1 floor)")
    args = ap.parse_args()

    docs = REPO / "docs"
    # pass 1: which dedupe_keys on THIS board already carry the key (never overwrite)
    key_name = None
    rows_by_key: dict[str, dict] = {}
    with gzip.open(args.patch_file, "rt") as f:
        for line in f:
            rec = json.loads(line)
            key_name = key_name or rec["raw_key"]
            rows_by_key[rec["dedupe_key"]] = rec["value"]

    conn = board_db.connect()
    already_have = set()
    for rec in board_db.iter_records(conn=conn):
        raw = rec.get("raw") or {}
        v = raw.get(key_name)
        if v is not None and v != {} and v != []:
            dk = _dedupe_key(rec)
            if dk:
                already_have.add(dk)

    to_apply = {dk: v for dk, v in rows_by_key.items() if dk not in already_have}
    skipped_already_present = len(rows_by_key) - len(to_apply)

    print(json.dumps({
        "patch_file": args.patch_file,
        "key": key_name,
        "candidates_in_patch": len(rows_by_key),
        "already_present_on_this_board_skipped": skipped_already_present,
        "would_apply": len(to_apply),
    }))

    if not args.apply:
        print("DRY RUN -- no writes made.")
        return 0

    if not to_apply:
        print("Nothing to apply.")
        return 0

    # Hard pre-flight disk abort (2026-12-22, owner-approved condition on this push):
    # estimate board.db growth from the patch payload itself, at a 1.5x multiplier for
    # SQLite page/journal overhead (calibrated loosely against the SOS backfill's own
    # observed growth, not a precise model -- deliberately conservative). Refuse outright
    # rather than apply partway and leave the board short of the floor.
    payload_bytes = sum(len(json.dumps(v, separators=(",", ":"))) for v in to_apply.values())
    estimated_growth_bytes = int(payload_bytes * 1.5)
    free_bytes = shutil.disk_usage(REPO).free
    free_after_gb = (free_bytes - estimated_growth_bytes) / (1024 ** 3)
    print(json.dumps({
        "payload_bytes": payload_bytes,
        "estimated_growth_bytes": estimated_growth_bytes,
        "free_now_gb": round(free_bytes / (1024 ** 3), 2),
        "estimated_free_after_gb": round(free_after_gb, 2),
        "min_free_gb": args.min_free_gb,
    }))
    if free_after_gb < args.min_free_gb:
        print(f"ABORT: estimated free after apply ({free_after_gb:.2f} GB) would drop "
              f"below the floor ({args.min_free_gb} GB). Nothing written.")
        return 2

    undo_dir = REPO / "data" / "undo"
    undo_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
    undo_path = undo_dir / f"mac_push_{key_name}_{ts}.jsonl"
    with undo_path.open("w") as f:
        for dk in to_apply:
            f.write(json.dumps({"key": dk, "delete_raw_keys": [key_name]}) + "\n")
    print(f"undo file: {undo_path}")

    patches = {dk: {"raw": {key_name: v}} for dk, v in to_apply.items()}
    stats = patch_existing_rows(patches, f"mac_push_{key_name}", docs_dir=docs)
    print(json.dumps({"applied": stats}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
