#!/usr/bin/env python3
"""Free NC voter-file phone pass over HOT/WARM rows with no phone (R22, 2026-12-30).

A number is attached only when all of these hold; otherwise the row is marked "no free match"
(raw['phone_search']) with the reason:
  - the owner is a living person, not a company, trust, agency or estate;
  - surname and full first name equal an active voter's;
  - the voter lives at the property's house number and street in the same county (same ZIP or
    city where both state one), or at the owner's mailing house number, street and ZIP or city;
  - no conflicting middle initial or suffix, and only one such voter at that address;
  - the number is not on a do-not-call list or flagged do-not-dial anywhere on the board;
  - the identity gate the pipeline already runs on voter phones agrees.
NC voter file only; rows in other states are never read. The number keeps needs_dnc_scrub.

Dry run by default. --county NAME (repeatable) limits a batch. --apply writes by row id with an
undo file; --undo FILE [--apply] restores. --ids-out lists rows that gained a phone.
"""
from __future__ import annotations

import argparse
import csv
import json
import re
import sys
import time
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))

from foreclosure_scraper import board_db  # noqa: E402
from foreclosure_scraper.enrichment_sc_phone import CORROBORATED, flag_unverified_xref_phones, VoterIdentityIndex  # noqa: E402
from foreclosure_scraper.enrichment_voter_phone import (  # noqa: E402,F401
    blocked_numbers, build_index, choose, internal_dnc, names, phone_block, places, mail_out_of_state,
    wanted_keys, why_not_searched)
from foreclosure_scraper.models import Listing  # noqa: E402
from foreclosure_scraper.web_artifact import board_lock, patch_rows_by_id  # noqa: E402

UNDO_DIR = REPO / "data" / "undo"
MARK = "phone_search"


def write(patches: dict) -> int:
    done, items = 0, list(patches.items())
    for i in range(0, len(items), 5000):
        chunk = dict(items[i:i + 5000])
        with board_lock(REPO, owner="voter_phone_pass", wait=1800, poll=10):
            res = patch_rows_by_id(chunk, {"voter_phone_pass": f"{len(chunk)} ids"}, docs_dir=REPO / "docs")
        done += int(res.get("applied") or 0)
    return done


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--undo", default="")
    ap.add_argument("--county", action="append", default=[])
    ap.add_argument("--voters", default=str(REPO / "data" / "ncvoter"))
    ap.add_argument("--ids-out", default="")
    args = ap.parse_args(argv)
    if args.undo:
        patches = {}
        for line in Path(args.undo).read_text().splitlines():
            u = json.loads(line)
            patches[u["id"]] = {"raw": {k: board_db.DELETE_RAW_FIELD if v is None else v
                                        for k, v in u["old"].items()}, "_expect_key": u["key"]}
        print(f"undo: {len(patches):,} rows")
        print(f"RESTORED: {write(patches):,}" if args.apply else "DRY RUN: nothing written.")
        return 0

    counties = {c.strip().upper() for c in args.county}
    conn = board_db.connect_ro(board_db.db_path())
    shared = board_db._Shared(conn)
    blocked = internal_dnc(REPO / "data" / "internal_dnc.csv")
    rows: list = []
    for lid, key, doc, refs in conn.execute(
            "SELECT id, dedupe_key, doc, shared_refs FROM listings WHERE state='NC'"):
        if '"dnc_scrub"' not in doc and '"do_not_dial"' not in doc and '"HOT"' not in doc \
                and '"WARM"' not in doc and not refs:
            continue
        d = shared.inflate(json.loads(doc), refs)
        raw = d.get("raw") or {}
        blocked |= blocked_numbers(raw)
        if (raw.get("distress_stack") or {}).get("tier") not in ("HOT", "WARM"):
            continue
        if counties and str(d.get("county") or "").upper() not in counties:
            continue
        op = raw.get("owner_phone")
        if isinstance(op, dict) and (str(op.get("phone") or "").strip() or op.get("do_not_dial")):
            continue
        try:
            li = Listing.model_validate(d)
        except Exception:  # noqa: BLE001
            continue
        rows.append((lid, key, li))
    print(f"NC HOT/WARM rows with no phone: {len(rows):,}")

    skip = {lid: why for lid, _k, li in rows if (why := why_not_searched(li))}
    idx = build_index(Path(args.voters), wanted_keys(li for lid, _k, li in rows if lid not in skip))

    found: dict = {}
    for lid, _k, li in rows:
        if lid in skip:
            continue
        if not places(li):
            skip[lid] = ("tax mail goes out of state" if mail_out_of_state(li.raw or {})
                         else "no house number and street to match")
            continue
        v, kind, why = choose(li, idx)
        if v is None:
            skip[lid] = why
        elif v["phone"] in blocked:
            skip[lid] = "number is on a do-not-call or do-not-dial mark"
        else:
            li.raw["owner_phone"] = phone_block(v, kind)
            found[lid] = li
    # the gate every stored voter phone passes each run: whatever it would block is not attached
    flag_unverified_xref_phones(list(found.values()), apply=True, index=VoterIdentityIndex(Path(args.voters)))
    for lid, li in list(found.items()):
        op = li.raw["owner_phone"]
        if op.get("do_not_dial") or op.get("identity_check") != CORROBORATED:
            del found[lid]
            skip[lid] = "identity check did not agree"

    patches, undo, per = {}, [], defaultdict(Counter)
    today = date.today().isoformat()
    for lid, key, li in rows:
        county = str(li.county or "?")
        if lid in found:
            new = {"owner_phone": found[lid].raw["owner_phone"], MARK: board_db.DELETE_RAW_FIELD}
            per[county]["phone"] += 1
        else:
            new = {MARK: {"source": "ncsbe_voter", "result": "no free match", "why": skip[lid], "at": today}}
            per[county]["none"] += 1
        old = conn.execute("SELECT doc, shared_refs FROM listings WHERE id=?", (lid,)).fetchone()
        old_raw = shared.inflate(json.loads(old[0]), old[1]).get("raw") or {}
        patches[lid] = {"raw": new, "_expect_key": key}
        undo.append({"id": lid, "key": key, "old": {k: old_raw.get(k) for k in new}})
    for county, c in sorted(per.items(), key=lambda kv: -sum(kv[1].values())):
        print(f"  {county:<16} rows {sum(c.values()):>6,}  phone {c['phone']:>6,}  no free match {c['none']:>6,}")
    print(f"phones found: {len(found):,}; marked no free match: {len(rows) - len(found):,}")
    for why, n in Counter(v for k, v in skip.items() if k not in found).most_common():
        print(f"  {n:>6,}  {why}")
    if args.ids_out:
        Path(args.ids_out).write_text(json.dumps(sorted(found)))
    if not args.apply:
        print("DRY RUN: nothing written.")
        return 0
    UNDO_DIR.mkdir(parents=True, exist_ok=True)
    path = UNDO_DIR / f"voter_phone_pass_{time.strftime('%Y%m%dT%H%M%S')}.jsonl"
    path.write_text("".join(json.dumps(u, default=str) + "\n" for u in undo))
    print(f"undo file: {path}")
    print(f"APPLIED: {write(patches):,} rows.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
