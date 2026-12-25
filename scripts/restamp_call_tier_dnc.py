#!/usr/bin/env python3
"""Take published call tiers (A/B) off rows whose phone has no clear Do Not Call result.

Applies the 2026-12-24 call_ready rule to the stored raw['call_ready'] block only, so a board can be
corrected without re-running the gate over every row. Only raw.call_ready is written, by row id with
a dedupe_key check; no row or other field is touched. Database boards only.

    BOARD_DB=... python3 scripts/restamp_call_tier_dnc.py            # dry run
    BOARD_DB=... sh scripts/with_board_lock.sh call_dnc --wait 900 -- python3 scripts/restamp_call_tier_dnc.py --write
"""
from __future__ import annotations

import argparse
import collections
import json
import os
import sqlite3
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

TAILS = (" The phone on file is tied to this property's record.",
         " The phone matches the owner by name only: confirm you are speaking with the owner first.")
MAIL_CODES = {"missing": "mailing_missing", "other_record": "mailing_other_record",
              "malformed": "mailing_malformed"}


def restamp(blk: dict) -> dict | None:
    """The corrected block, or None when the block needs no change."""
    if blk.get("tier") not in ("A", "B") or blk.get("dnc") == "clear":
        return None
    out = dict(blk)
    unmet = [u for u in blk.get("unmet") or [] if u != "dnc_not_scrubbed"] + ["dnc_not_scrubbed"]
    reason = str(blk.get("reason") or "")
    for t in TAILS:
        reason = reason.replace(t, "")
    if blk.get("mail") == "ok":
        out["tier"] = "C"
        reason += " Mail the owner at the mailing address on record."
    else:
        out["tier"] = "D"
        unmet.append(MAIL_CODES.get(blk.get("mail"), "mailing_missing"))
        reason = "Not ready: no clear Do Not Call result for the phone, and no usable mailing address."
    out.update(unmet=unmet, reason=reason)
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--write", action="store_true")
    a = ap.parse_args()
    db = os.environ.get("BOARD_DB") or str(ROOT / "board.db")
    os.environ.setdefault("BOARD_DB", db)
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    patches, undo, n = {}, {}, collections.Counter()
    for i, key, block in conn.execute(
            "SELECT id, dedupe_key, json_extract(doc, '$.raw.call_ready') FROM listings "
            "WHERE json_extract(doc, '$.raw.call_ready.tier') IN ('A','B')"):
        old = json.loads(block)
        new = restamp(old)
        n["call tier rows"] += 1
        if new is None:
            n["clear result, left alone"] += 1
            continue
        n[f"{old.get('lane')}/{old['tier']}->{new['tier']}"] += 1
        patches[i] = {"_expect_key": key, "raw": {"call_ready": new}}
        undo[i] = {"key": key, "call_ready": old}
    conn.close()
    print("to change", len(patches), dict(sorted(n.items())))
    if not a.write or not patches:
        print("dry run, nothing written")
        return 0
    from foreclosure_scraper import board_db
    (ROOT / "data" / "undo").mkdir(parents=True, exist_ok=True)
    path = ROOT / "data" / "undo" / f"call_tier_dnc_{time.strftime('%Y%m%dT%H%M%S')}.json"
    path.write_text(json.dumps(undo))
    print("undo:", path)
    print(board_db.patch_rows_by_id(patches, {"note": f"call tier without clear DNC: {len(patches)} rows"}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
