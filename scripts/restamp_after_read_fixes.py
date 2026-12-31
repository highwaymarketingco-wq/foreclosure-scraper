#!/usr/bin/env python3
"""Recompute raw.call_ready where the reading rules of 2026-12-29 change an answer.

Rows: a stored phone link that the phone rule no longer gives (R21: a number now marked not the
owner's still read call-ready, because no other reason below picked those rows); a tax check that said 'stale' for a bill not late yet, or after a search that found no
bill at all; and rows whose property the name resolver picked. --ids-out lists them for
scripts/score_board_streaming.py --only-ids FILE --apply (verdicts and tiers); run that first,
then this with --apply.

Dry run by default; --apply writes by row id under the board lock with an undo file;
--restore UNDO.jsonl [--apply] puts the old values back.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from collections import Counter
from datetime import date
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))

from foreclosure_scraper import board_db  # noqa: E402
from foreclosure_scraper.call_ready import call_ready, phone_fact  # noqa: E402
from foreclosure_scraper.name_checks import name_resolution_chose_parcel  # noqa: E402
from foreclosure_scraper.verification.core import NO_BILL_FOUND  # noqa: E402
from foreclosure_scraper.web_artifact import board_lock, patch_rows_by_id  # noqa: E402

UNDO_DIR = REPO / "data" / "undo"
REASONS = NO_BILL_FOUND | {"not_yet_delinquent"}


def why_affected(rec: dict) -> str:
    raw = rec.get("raw") if isinstance(rec.get("raw"), dict) else {}
    for v in raw.get("verification") or []:
        if not (isinstance(v, dict) and v.get("signal") == "tax_lien"):
            continue
        reason = (v.get("evidence") or {}).get("reason")
        # a score pass stores a no-bill 'stale' as 'unconfirmed', so both are accepted: the
        # restamp works whether it runs before or after scoring
        if (reason in NO_BILL_FOUND and v.get("verdict") in ("stale", "unconfirmed")) \
                or (reason == "not_yet_delinquent" and v.get("verdict") in ("stale", "refuted")):
            return "tax: " + reason
    sold = (raw.get("distress_stack") or {}).get("sc_sold") if isinstance(raw.get("distress_stack"), dict) else None
    if isinstance(sold, dict) and sold.get("status") in ("over", "date_unknown"):
        return "sold at tax sale"
    return "name picked the parcel" if name_resolution_chose_parcel(rec) else ""


def phone_rule_changed(rec: dict) -> bool:
    """The stored block's phone link is not what the phone rule says today."""
    raw = rec.get("raw") if isinstance(rec.get("raw"), dict) else {}
    blk = raw.get("call_ready")
    # a D block claims nothing callable or mailable, so it is left alone
    if not isinstance(blk, dict) or blk.get("tier") not in ("A", "B", "C") \
            or not (raw.get("owner_phone") or {}).get("phone"):
        return False
    return phone_fact(rec)["link"] == "not_owner" and blk.get("phone") != "not_owner"


def write(patches: dict) -> int:
    done, items = 0, list(patches.items())
    for i in range(0, len(items), 2000):
        chunk = dict(items[i:i + 2000])
        with board_lock(REPO, owner="restamp_read_fixes", wait=1800, poll=10):
            res = patch_rows_by_id(chunk, {"restamp_read_fixes": f"{len(chunk)} ids"}, docs_dir=REPO / "docs")
        done += int(res.get("applied") or 0)
    return done


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--restore", default="")
    ap.add_argument("--ids-out", default="")
    ap.add_argument("--also-ids", default="", help="JSON list of row ids to restamp as well")
    args = ap.parse_args(argv)
    if args.restore:
        rows = [json.loads(x) for x in Path(args.restore).read_text().splitlines() if x.strip()]
        print(f"restore: {len(rows):,} rows")
        if args.apply:
            print(f"RESTORED: {write({r['id']: {'_expect_key': r['key'], 'raw': r['raw']} for r in rows}):,}")
        else:
            print("DRY RUN: nothing written.")
        return 0
    today = date.today()
    conn = board_db.connect_ro(board_db.db_path())
    shared = board_db._Shared(conn)
    c, ids, patches, undo = Counter(), [], {}, []
    q = "SELECT id, dedupe_key, doc, shared_refs FROM listings"
    also = set(json.loads(Path(args.also_ids).read_text())) if args.also_ids else set()
    for lid, key, doc, refs in conn.execute(q):
        rec = shared.inflate(json.loads(doc), refs)
        why = why_affected(rec) or ("phone rule" if phone_rule_changed(rec) else "") \
            or ("facts fixed" if lid in also else "")
        if not why:
            continue
        ids.append(lid)
        c[why] += 1
        old = rec["raw"].get("call_ready")
        if not isinstance(old, dict):
            continue
        new = call_ready(rec, today)
        if "error" in new or (new.get("tier"), new.get("unmet"), new.get("lane"), new.get("phone")) == \
                (old.get("tier"), old.get("unmet"), old.get("lane"), old.get("phone")):
            continue
        c[f"call_ready tier {old.get('tier')} -> {new.get('tier')}"] += 1
        patches[lid] = {"_expect_key": key, "raw": {"call_ready": new}}
        undo.append({"id": lid, "key": key, "raw": {"call_ready": old}})
    for k in sorted(c):
        print(f"  {k}: {c[k]:,}")
    print(f"rows affected: {len(ids):,}; call_ready to write: {len(patches):,}")
    if args.ids_out:
        Path(args.ids_out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.ids_out).write_text(json.dumps(ids))
    if not args.apply:
        print("DRY RUN: nothing written.")
        return 0
    UNDO_DIR.mkdir(parents=True, exist_ok=True)
    path = UNDO_DIR / f"restamp_after_read_fixes_{time.strftime('%Y%m%dT%H%M%S')}.jsonl"
    path.write_text("".join(json.dumps(u) + "\n" for u in undo))
    print(f"APPLIED: {write(patches):,} rows. undo file: {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
