#!/usr/bin/env python3
"""A county tax bill labelled as a court judgment (2026-12-30).

A merge copies a roll's balance into judgment_amount, so amount_owed reads `judgment` and the tax
rules (one late year, county check, trivial balance) never see it. Where the amount is, to the
cent, the row's own tax figure it becomes `tax_owed` and judgment_amount is cleared. A Rutherford
TR-452 copy (a one-year export as of 2026-01-31) also follows the county's unpaid-bill read, as
the roll rows do: removed where nothing is unpaid, the all-years total otherwise. State liens
(SC DEW / DOR) are liens in their own right and are left alone.

Dry run by default. --apply writes by row id with an undo file; --undo FILE [--apply] restores.
--ids-out lists changed rows for scripts/score_board_streaming.py --only-ids.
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
sys.path.insert(0, str(REPO / "scripts"))

from fix_rutherford_and_hot_rows import HOLD_FILES, Roll, checked_since, hold_ids, num  # noqa: E402
from foreclosure_scraper import board_db, rutherford_roll  # noqa: E402
from foreclosure_scraper.enrichment_amount_owed import _tax_owed_promotion  # noqa: E402
from foreclosure_scraper.web_artifact import board_lock, patch_rows_by_id  # noqa: E402

UNDO_DIR = REPO / "data" / "undo"
STATE_LIEN = ("counties_sc.sc_dew_lien_registry", "counties_sc.sc_state_tax_lien")


def change(row: dict, roll: Roll | None, held: bool) -> tuple[dict, dict, str]:
    """(patch, old values, what was done). Empty patch: not a tax bill labelled as a judgment."""
    raw = row.get("raw") if isinstance(row.get("raw"), dict) else {}
    ao = raw.get("amount_owed")
    if (not isinstance(ao, dict) or ao.get("source") != "judgment" or row.get("source") in STATE_LIEN
            or raw.get("sc_state_tax_lien") or raw.get("sc_dew_lien")):
        return {}, {}, ""
    new_owed = _tax_owed_promotion(raw, row)
    if not new_owed:
        return {}, {}, ""
    old = copy.deepcopy(row)
    block = raw.get("rutherford_tax") if isinstance(raw.get("rutherford_tax"), dict) else {}
    account = str(block.get("parcel") or "")
    what = "relabelled as tax"
    pid = str(row.get("parcel_id") or "").strip()
    here = (roll.by_pin.get(pid) or ({pid} if pid in roll.account else set())) if roll is not None else set()
    if (roll is not None and row.get("county") == "Rutherford" and account in roll.account
            and (not here or account in here)
            and not held and not checked_since(raw, roll.read)):
        raw[rutherford_roll.KEY] = m = dict(roll.marker([account]), merged=True)
        rutherford_roll.apply(row)
        total = sum(m["by_year"].values())
        what = ("county: no unpaid bill, figure removed" if not total else
                "county: same figure, relabelled" if abs(total - num(ao.get("value"))) < 1 else
                "county: all-years total")
    else:
        raw["amount_owed"] = new_owed
        row["judgment_amount"] = None
    old_raw = old.get("raw") or {}
    patch, undo = {}, {}
    if row.get("judgment_amount") != old.get("judgment_amount"):
        patch["judgment_amount"], undo["judgment_amount"] = row.get("judgment_amount"), old.get("judgment_amount")
    keys = [k for k in set(raw) | set(old_raw) if raw.get(k) != old_raw.get(k)]
    patch["raw"] = {k: raw[k] if k in raw else board_db.DELETE_RAW_FIELD for k in keys}
    undo["raw"] = {k: old_raw.get(k) for k in keys}
    return patch, undo, what


def write(patches: dict) -> int:
    with board_lock(REPO, owner="fix_judgment_tax_copies", wait=1800, poll=10, exclusive=True):
        res = patch_rows_by_id(patches, {"fix_judgment_tax_copies": f"{len(patches)} ids"}, docs_dir=REPO / "docs")
    return int(res.get("applied") or 0)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--undo", default="")
    ap.add_argument("--ids-out", default="")
    ap.add_argument("--roll", default=str(REPO / "data" / "rutherford_wildfire_bills.jsonl"))
    ap.add_argument("--roll-read", default="2026-11-25")
    ap.add_argument("--parcels", default=str(REPO / "data" / "plans" / "rutherford_parcels_2026-12-29.json"))
    ap.add_argument("--hold-ids", action="append", default=None)
    args = ap.parse_args(argv)
    if args.undo:
        patches = {}
        for line in Path(args.undo).read_text().splitlines():
            u = json.loads(line)
            old = dict(u["old"])
            old["raw"] = {k: board_db.DELETE_RAW_FIELD if v is None else v for k, v in old["raw"].items()}
            patches[u["id"]] = dict(old, _expect_key=u["key"])
        print(f"undo: {len(patches):,} rows")
        print(f"RESTORED: {write(patches):,}" if args.apply else "DRY RUN: nothing written.")
        return 0
    roll = Roll(json.loads(Path(args.parcels).read_text()), Path(args.roll), args.roll_read)
    hold = hold_ids(args.hold_ids or HOLD_FILES)
    conn = board_db.connect_ro(board_db.db_path())
    shared = board_db._Shared(conn)
    patches, undo, c = {}, [], Counter()
    for lid, key, doc, refs in conn.execute(
            "SELECT id, dedupe_key, doc, shared_refs FROM listings WHERE doc LIKE '%judgment%'"):
        row = shared.inflate(json.loads(doc), refs)
        patch, old, what = change(row, roll, lid in hold)
        if not patch:
            continue
        c[what] += 1
        patches[lid] = dict(patch, _expect_key=key)
        undo.append({"id": lid, "key": key, "old": old})
    for what, n in c.most_common():
        print(f"  {n:5,}  {what}")
    print(f"{len(patches):,} rows")
    if args.ids_out:
        Path(args.ids_out).write_text(json.dumps(sorted(patches)))
    if not args.apply:
        print("DRY RUN: nothing written.")
        return 0
    UNDO_DIR.mkdir(parents=True, exist_ok=True)
    path = UNDO_DIR / f"fix_judgment_tax_copies_{time.strftime('%Y%m%dT%H%M%S')}.jsonl"
    path.write_text("".join(json.dumps(u, default=str) + "\n" for u in undo))
    print(f"undo file: {path}")
    print(f"APPLIED: {write(patches):,} rows.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
