#!/usr/bin/env python3
"""Write the undo file for the sos_dissolution/sos_screen free-reuse catch-up that already
ran (backfill_sos_dissolution_free_reuse.py). These were the ONLY writer of sos_dissolution/
sos_status/sos_screen on this board right now (main.py's full pipeline is dormant, the
Mecklenburg backfill is not running) -- every row that carries either key came from that run.
Records each row's dedupe_key and which raw keys to delete to revert (nothing existed under
these keys before, so revert = delete, not restore-a-prior-value)."""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from typing import Optional

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))

from foreclosure_scraper import board_db  # noqa: E402
from foreclosure_scraper.models import Listing  # noqa: E402

_SIG_FIELDS = ("state", "county", "parcel_id", "street_address", "zip_code",
              "case_number", "source_url", "listing_type")
_KEYS = ("sos_dissolution", "sos_status", "sos_screen")


def _dedupe_key(rec: dict) -> Optional[str]:
    light = Listing.model_construct(**{k: rec.get(k) for k in _SIG_FIELDS})
    try:
        return light.dedupe_key()
    except Exception:  # noqa: BLE001
        return None


def main() -> int:
    undo_dir = REPO / "data" / "undo"
    undo_dir.mkdir(parents=True, exist_ok=True)
    undo_path = undo_dir / f"sos_dissolution_free_reuse_{time.strftime('%Y%m%dT%H%M%S')}.jsonl"
    conn = board_db.connect()
    n = 0
    with open(undo_path, "w") as fh:
        for rec in board_db.iter_records(conn=conn):
            raw = rec.get("raw") or {}
            present = [k for k in _KEYS if k in raw]
            if not present:
                continue
            key = _dedupe_key(rec)
            fh.write(json.dumps({"key": key, "delete_raw_keys": present}) + "\n")
            n += 1
    print(f"undo file: {undo_path}")
    print(f"rows recorded: {n}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
