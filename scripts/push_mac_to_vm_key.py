#!/usr/bin/env python3
"""Mac -> VM push, one raw key at a time, additive-only, flag-gated (nothing runs unless
invoked explicitly). Reverses the existing VM-to-Mac patch-export direction for a single
raw key: streams the Mac's own board_db (the union -- see the sizing write-up), builds a
patch file keyed by dedupe_key for every row that carries the key, and writes it out as
JSONL for a target VM to apply with apply_mac_patch_on_vm.py.

Additive-only, by design, for this first cut: a row is included in the patch ONLY if it
carries the key at all; whether the target VM already has it or should keep its own value
is decided entirely on the VM side at apply time (never here) -- this script never reads
the target VM's board, so it cannot itself decide "newer wins". That decision belongs to
apply_mac_patch_on_vm.py, which DOES read the target and skips any row that already carries
the key (today's rule) or whose own value is fresher (once Listing.merge's per-block
timestamp convention lands -- not yet relied on here).

Collision-unsafe rows (dedupe_key not unique board-wide on the Mac) are dropped, same as
the SOS free-reuse backfill script.
"""
from __future__ import annotations
import argparse
import gzip
import json
import sys
from collections import Counter
from pathlib import Path
from typing import Optional

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))

from foreclosure_scraper import board_db  # noqa: E402
from foreclosure_scraper.models import Listing  # noqa: E402

_SIG_FIELDS = ("state", "county", "parcel_id", "street_address", "zip_code",
               "case_number", "source_url", "listing_type")


def _dedupe_key(rec: dict) -> Optional[str]:
    light = Listing.model_construct(**{k: rec.get(k) for k in _SIG_FIELDS})
    try:
        return light.dedupe_key()
    except Exception:  # noqa: BLE001
        return None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--key", required=True, help="raw key to push, e.g. sc_sos_entity")
    ap.add_argument("--out", required=True, help="output .jsonl.gz patch file path")
    args = ap.parse_args()

    conn = board_db.connect()
    key_counts: Counter = Counter()
    patches: dict[str, dict] = {}
    total = 0
    for rec in board_db.iter_records(conn=conn):
        total += 1
        raw = rec.get("raw") or {}
        v = raw.get(args.key)
        if v is None or v == {} or v == []:
            continue
        dk = _dedupe_key(rec)
        if not dk:
            continue
        key_counts[dk] += 1
        patches[dk] = v

    collisions = {k for k, c in key_counts.items() if c > 1}
    for k in collisions:
        patches.pop(k, None)

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(out_path, "wt") as f:
        for dk, v in patches.items():
            f.write(json.dumps({"dedupe_key": dk, "raw_key": args.key, "value": v}) + "\n")

    print(json.dumps({
        "scanned": total,
        "key": args.key,
        "carrying_key": sum(key_counts.values()) + len(collisions),
        "dropped_for_collision": len(collisions),
        "written": len(patches),
        "out": str(out_path),
    }))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
