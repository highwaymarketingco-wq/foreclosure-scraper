#!/usr/bin/env python3
"""Court-filing rows showing a property-tax balance nothing backs (2026-12-30).

An eCourts row keeps its tax_owed only while a tax block on the row states it or a county check
confirmed it. Otherwise the pipeline's own rule applies (enrichment_tax_owed.drop_unbacked_tax),
and the amount_owed copied from it goes too.

Dry run by default. --apply writes by row id with an undo file; --undo FILE [--apply] restores.
--ids-out lists changed rows for scripts/score_board_streaming.py --only-ids.
"""
from __future__ import annotations

import argparse
import copy
import json
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))

from foreclosure_scraper import board_db  # noqa: E402
from foreclosure_scraper.enrichment_tax_owed import carried_balance_backed, drop_unbacked_tax  # noqa: E402
from foreclosure_scraper.models import Listing  # noqa: E402
from foreclosure_scraper.verification.core import records_of  # noqa: E402
from foreclosure_scraper.web_artifact import board_lock, patch_rows_by_id  # noqa: E402

UNDO_DIR = REPO / "data" / "undo"


def change(li: Listing) -> tuple[dict, dict]:
    """(raw patch, old raw values); empty when the balance is backed."""
    raw = li.raw if isinstance(li.raw, dict) else {}
    to = raw.get("tax_owed")
    if "nc_ecourts" not in (li.source or "") or not isinstance(to, dict) or not to.get("balance"):
        return {}, {}
    if any(r.get("signal") in ("tax_lien", "tax_sale") and r.get("verdict") == "confirmed" for r in records_of(raw)):
        return {}, {}
    if carried_balance_backed(li, float(to["balance"])):
        return {}, {}
    old = copy.deepcopy(raw)
    ao = raw.get("amount_owed")
    if isinstance(ao, dict) and ao.get("source") == "tax_owed":
        raw.pop("amount_owed")
    drop_unbacked_tax(raw)
    keys = [k for k in set(raw) | set(old) if raw.get(k) != old.get(k)]
    return ({k: raw[k] if k in raw else board_db.DELETE_RAW_FIELD for k in keys}, {k: old.get(k) for k in keys})


def write(patches: dict) -> int:
    with board_lock(REPO, owner="fix_unbacked_ecourts_tax", wait=1800, poll=10, exclusive=True):
        res = patch_rows_by_id(patches, {"fix_unbacked_ecourts_tax": f"{len(patches)} ids"}, docs_dir=REPO / "docs")
    return int(res.get("applied") or 0)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--undo", default="")
    ap.add_argument("--ids-out", default="")
    args = ap.parse_args(argv)
    if args.undo:
        patches = {}
        for line in Path(args.undo).read_text().splitlines():
            u = json.loads(line)
            patches[u["id"]] = {"raw": {k: board_db.DELETE_RAW_FIELD if v is None else v
                                        for k, v in u["old"].items()}, "_expect_key": u["key"]}
        print(f"RESTORED: {write(patches):,}" if args.apply else f"DRY RUN: {len(patches):,} rows.")
        return 0
    conn = board_db.connect_ro(board_db.db_path())
    shared = board_db._Shared(conn)
    patches, undo = {}, []
    for lid, key, doc, refs in conn.execute(
            "SELECT id, dedupe_key, doc, shared_refs FROM listings"
            " WHERE source LIKE '%nc_ecourts%' AND doc LIKE '%tax_owed%'"):
        patch, old = change(Listing.model_validate(shared.inflate(json.loads(doc), refs)))
        if not patch:
            continue
        print(f"  row {lid}: unbacked tax balance removed")
        patches[lid] = {"raw": patch, "_expect_key": key}
        undo.append({"id": lid, "key": key, "old": old})
    print(f"{len(patches):,} rows")
    if args.ids_out:
        Path(args.ids_out).write_text(json.dumps(sorted(patches)))
    if not args.apply:
        print("DRY RUN: nothing written.")
        return 0
    UNDO_DIR.mkdir(parents=True, exist_ok=True)
    path = UNDO_DIR / f"fix_unbacked_ecourts_tax_{time.strftime('%Y%m%dT%H%M%S')}.jsonl"
    path.write_text("".join(json.dumps(u, default=str) + "\n" for u in undo))
    print(f"undo file: {path}")
    print(f"APPLIED: {write(patches):,} rows.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
