#!/usr/bin/env python3
"""A street ending read as the owner's state (2026-12-30).

An older parcel-cache join took the last two letters of a mailing line as its state: "RD", "DR",
"ST", "LN" and "CT" (Court) were stored as mail_state with out_of_state True. The producers use
absentee_rule.line_state since 2026-12-28; the rows written before that keep the false flag.

Where mail_state is not a state the block shows (absentee_rule.other_state_code), it is removed
(or replaced by the state the block does show), out_of_state follows, and the copies of the flag
go: signal_stack, skip_trace and red_flags. Heir-estate rows are not rescored (owner 2026-12-24),
so the flag alone is corrected on their stored distress_stack; tier and score stay. For other
rows distress_stack is left to a rescore: --ids-out lists them. A flag with no junk state behind it is not touched.

Dry run by default. --apply writes by row id with an undo file; --undo FILE [--apply] restores.
"""
from __future__ import annotations

import argparse
import copy
import json
import sys
import time
from collections import Counter
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))

from foreclosure_scraper import board_db  # noqa: E402
from foreclosure_scraper.absentee_rule import absentee_decision, other_state_code  # noqa: E402
from foreclosure_scraper.web_artifact import board_lock, patch_rows_by_id  # noqa: E402

UNDO_DIR = REPO / "data" / "undo"
KEYS = ("owner_mailing", "signal_stack", "skip_trace", "red_flags", "distress_stack")
#: scoring passes leave heir-estate rows standing (owner 2026-12-24)
HEIR = "counties_nc.nc_heir_estate_parcels"
FLAG = "out_of_state_owner"


def change(row: dict) -> tuple[dict, dict]:
    """(raw patch, old raw values) for one row dict; empty when nothing is false."""
    raw = row.get("raw") if isinstance(row.get("raw"), dict) else {}
    om = raw.get("owner_mailing")
    if not isinstance(om, dict):
        return {}, {}
    stored = str(om.get("mail_state") or "").strip().upper()
    if not stored:
        return {}, {}
    home = str(row.get("state") or "").strip().upper()
    streets = (row.get("street_address"), om.get("situs"))
    real = other_state_code(om, home, *streets)
    if stored == home or stored == real:
        return {}, {}
    old = {k: copy.deepcopy(raw.get(k)) for k in KEYS}
    om.pop("mail_state")
    if real:
        om["mail_state"] = real
    elif om.get("out_of_state"):
        om["out_of_state"] = False
    if om.get("absentee") is True:
        situs = row.get("street_address") or om.get("situs")
        if absentee_decision(situs, om.get("mailing"), row.get("city"), row.get("zip_code"), home) is not True:
            om["absentee"] = None
    if not real:
        ss = raw.get("signal_stack")
        if isinstance(ss, dict) and FLAG in (ss.get("signals") or []):
            ss["signals"] = [s for s in ss["signals"] if s != FLAG]
        st = raw.get("skip_trace")
        if isinstance(st, dict) and st.get(FLAG):
            st[FLAG] = False
        flags = raw.get("red_flags")
        if isinstance(flags, list):
            raw["red_flags"] = [f for f in flags if not (isinstance(f, dict) and f.get("type") == FLAG)]
        ds = raw.get("distress_stack")
        if row.get("source") == HEIR and isinstance(ds, dict) and ds.get("out_of_state"):
            ds["out_of_state"] = False          # the flag only: tier and score stay
    keys = [k for k in KEYS if raw.get(k) != old[k]]
    return {k: raw[k] for k in keys}, {k: old[k] for k in keys}


def write(patches: dict) -> int:
    done, items = 0, list(patches.items())
    for i in range(0, len(items), 5000):
        chunk = dict(items[i:i + 5000])
        with board_lock(REPO, owner="fix_false_out_of_state", wait=1800, poll=10, exclusive=True):
            res = patch_rows_by_id(chunk, {"fix_false_out_of_state": f"{len(chunk)} ids"}, docs_dir=REPO / "docs")
        done += int(res.get("applied") or 0)
    return done


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--undo", default="")
    ap.add_argument("--ids-out", default="", help="rows to rescore (not heir rows; their stack says out of state)")
    args = ap.parse_args(argv)
    if args.undo:
        patches = {}
        for line in Path(args.undo).read_text().splitlines():
            u = json.loads(line)
            patches[u["id"]] = {"raw": u["old"], "_expect_key": u["key"]}
        print(f"RESTORED: {write(patches):,}" if args.apply else f"DRY RUN: {len(patches):,} rows.")
        return 0
    conn = board_db.connect_ro(board_db.db_path())
    shared = board_db._Shared(conn)
    patches, undo, rescore, c, tiers = {}, [], [], Counter(), Counter()
    for lid, key, doc, refs in conn.execute(
            "SELECT id, dedupe_key, doc, shared_refs FROM listings"
            " WHERE doc LIKE '%mail_state%' OR shared_refs LIKE '%owner_mailing%'"):
        row = shared.inflate(json.loads(doc), refs)
        stack = (row.get("raw") or {}).get("distress_stack") or {}
        patch, old = change(row)
        if not patch:
            continue
        patches[lid] = {"raw": patch, "_expect_key": key}
        undo.append({"id": lid, "key": key, "old": old})
        tiers[stack.get("tier")] += 1
        c.update(patch.keys())
        if stack.get("out_of_state") and row.get("source") != HEIR:
            rescore.append(lid)
    print(f"{len(patches):,} rows; by tier {dict(tiers)}; blocks changed {dict(c)}")
    print(f"rows to rescore (stored stack says out of state): {len(rescore):,}")
    if args.ids_out:
        Path(args.ids_out).write_text(json.dumps(sorted(rescore)))
    if not args.apply:
        print("DRY RUN: nothing written.")
        return 0
    UNDO_DIR.mkdir(parents=True, exist_ok=True)
    path = UNDO_DIR / f"fix_false_out_of_state_{time.strftime('%Y%m%dT%H%M%S')}.jsonl"
    path.write_text("".join(json.dumps(u, default=str) + "\n" for u in undo))
    print(f"undo file: {path}")
    print(f"APPLIED: {write(patches):,} rows.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
