#!/usr/bin/env python3
"""Stored NC voter-file phones against the identity rules (2026-12-30).

The old matcher took name plus street from anywhere in the state. Every stored ncsbe_voter number
not already blocked is re-read against enrichment_voter_phone's rules. One that fails keeps its
number and gets do_not_dial with do_not_dial_reason "voter_rule_<why>" (nothing is deleted).

"unconfirmed" means the voter file no longer shows either the number or the voter, so it cannot be
checked; --skip-unconfirmed leaves those alone.

Dry run by default. --apply writes by row id with an undo file; --undo FILE [--apply] restores.
--ids-out lists changed rows for scripts/restamp_after_read_fixes.py --also-ids.
"""
from __future__ import annotations

import argparse
import copy
import json
import re
import sys
import time
from collections import Counter
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))

from foreclosure_scraper import board_db  # noqa: E402
from foreclosure_scraper import enrichment_voter_phone as V  # noqa: E402
from foreclosure_scraper.enrichment_sc_phone import owner_phone_block_reason  # noqa: E402
from foreclosure_scraper.models import Listing  # noqa: E402
from foreclosure_scraper.web_artifact import board_lock, patch_rows_by_id  # noqa: E402

UNDO_DIR = REPO / "data" / "undo"
WHY = {"owner deceased or estate": "deceased_or_estate", "owner is not a person": "not_a_person",
       "no owner name": "no_owner_name", "more than one voter of that name": "two_voters",
       "the voter is a younger namesake (JR, II, III)": "younger_namesake"}


def digits(v) -> str:
    return re.sub(r"\D", "", str(v or ""))[-10:]


def verdict(li, number: str, idx: dict, holders: dict, blocked: set) -> str:
    """"" when the stored number passes, else the reason it does not."""
    if number in blocked:
        return "blocked_number"
    why = V.why_not_searched(li)
    if why:
        return WHY[why]
    hits, why = V.candidates(li, idx)
    held = holders.get(number) or []
    if hits:
        mine = [v for v, _kind in hits]
        if not held or any(v["phone"] == number for v in mine) \
                or {v["ncid"] for v in mine} & {h["ncid"] for h in held}:
            return ""
        # a household shares a number: its holder lives where the owner does
        if any(h["street"] == v["street"] and h["zip"] == v["zip"] for h in held for v in mine):
            return ""
        return "another_voters_number"
    if why in WHY:
        return WHY[why]
    if V.mail_out_of_state(li.raw or {}):
        return "tax_mail_out_of_state"
    if held:
        mine = V.names(li.owner_name)
        same_name = any(tuple(h["name"].split(",", 1)) in mine for h in held)
        return "namesake_elsewhere" if same_name else "another_voters_number"
    return "unconfirmed"


def write(patches: dict) -> int:
    done, items = 0, list(patches.items())
    for i in range(0, len(items), 5000):
        chunk = dict(items[i:i + 5000])
        with board_lock(REPO, owner="recheck_voter_phones", wait=1800, poll=10):
            res = patch_rows_by_id(chunk, {"recheck_voter_phones": f"{len(chunk)} ids"}, docs_dir=REPO / "docs")
        done += int(res.get("applied") or 0)
    return done


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--undo", default="")
    ap.add_argument("--voters", default=str(REPO / "data" / "ncvoter"))
    ap.add_argument("--skip-unconfirmed", action="store_true")
    ap.add_argument("--ids-out", default="")
    args = ap.parse_args(argv)
    if args.undo:
        patches = {}
        for line in Path(args.undo).read_text().splitlines():
            u = json.loads(line)
            patches[u["id"]] = {"raw": {"owner_phone": u["old"]}, "_expect_key": u["key"]}
        print(f"RESTORED: {write(patches):,}" if args.apply else f"DRY RUN: {len(patches):,} rows.")
        return 0

    conn = board_db.connect_ro(board_db.db_path())
    shared = board_db._Shared(conn)
    blocked = V.internal_dnc(REPO / "data" / "internal_dnc.csv")
    rows, c = [], Counter()
    for lid, key, doc, refs in conn.execute("SELECT id, dedupe_key, doc, shared_refs FROM listings"):
        if not refs and '"ncsbe_voter"' not in doc and '"dnc_scrub"' not in doc and '"do_not_dial"' not in doc:
            continue
        d = shared.inflate(json.loads(doc), refs)
        raw = d.get("raw") or {}
        blocked |= V.blocked_numbers(raw)
        op = raw.get("owner_phone")
        if not (isinstance(op, dict) and op.get("source") == "ncsbe_voter" and op.get("phone")):
            continue
        c["stored voter phones"] += 1
        if owner_phone_block_reason(op):
            c["already blocked"] += 1
            continue
        if d.get("state") != "NC":
            c["not an NC row"] += 1
        rows.append((lid, key, Listing.model_validate(d)))

    numbers = {digits(li.raw["owner_phone"]["phone"]) for _i, _k, li in rows}
    holders: dict = {}
    idx = V.build_index(Path(args.voters), V.wanted_keys(li for _i, _k, li in rows), numbers, holders)

    patches, undo, tiers = {}, [], Counter()
    for lid, key, li in rows:
        op = li.raw["owner_phone"]
        why = verdict(li, digits(op["phone"]), idx, holders, blocked)
        if not why:
            c["passes"] += 1
            continue
        c[why] += 1
        if why == "unconfirmed" and args.skip_unconfirmed:
            continue
        tiers[(li.raw.get("distress_stack") or {}).get("tier")] += 1
        new = dict(copy.deepcopy(op), do_not_dial=True, do_not_dial_reason=V.VOTER_RULE_REASON + why)
        patches[lid] = {"raw": {"owner_phone": new}, "_expect_key": key}
        undo.append({"id": lid, "key": key, "old": op})
    for what, n in c.most_common():
        print(f"  {n:6,}  {what}")
    print(f"{len(patches):,} rows to mark do-not-dial; by tier {dict(tiers)}")
    if args.ids_out:
        Path(args.ids_out).write_text(json.dumps(sorted(patches)))
    if not args.apply:
        print("DRY RUN: nothing written.")
        return 0
    UNDO_DIR.mkdir(parents=True, exist_ok=True)
    path = UNDO_DIR / f"recheck_voter_phones_{time.strftime('%Y%m%dT%H%M%S')}.jsonl"
    path.write_text("".join(json.dumps(u, default=str) + "\n" for u in undo))
    print(f"undo file: {path}")
    print(f"APPLIED: {write(patches):,} rows.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
