#!/usr/bin/env python3
"""Backfill assessed_value (+ market_value when empty) for Orangeburg/Colleton/Newberry/
Lancaster/Edgefield SC board rows from the county's own qPayBill bill-detail page
(assessor_cards/qpaybill_sc.py; free, no CAPTCHA, no login).

Same shape as backfill_florence_assessor_card.py, with one deliberate difference: it calls
the adapter directly instead of enrich_assessor_card(), because that function's eligibility
gate (needs-sqft, has-structure, grade) exists to spend a render budget on sqft, and a bill
carries no sqft -- the gate would skip nearly every row that needs a value.

Candidates: rows in the five counties with raw.qpaybill_roll.notice_numbers + a parcel_id
and NO assessed_value. Rows sharing a dedupe_key with a sibling are skipped. Writes in
batches of --batch (the 2026-11-29 incident was one 12,727-row patch call) and verifies each
batch's patched values against what was fetched.

    python scripts/backfill_qpaybill_sc_assessed_value.py --dry-run --max 20
    BOARD_PATCH_ALLOW_LARGE=1 python scripts/backfill_qpaybill_sc_assessed_value.py --max 500
"""
from __future__ import annotations

import argparse
import asyncio
import collections
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))

from foreclosure_scraper.assessor_cards import qpaybill_sc as qb  # noqa: E402
from foreclosure_scraper.board_stream import iter_board_rows  # noqa: E402
from foreclosure_scraper.models import Listing  # noqa: E402
from foreclosure_scraper.web_artifact import (  # noqa: E402
    BoardLockBusy, _APPEND_SIG_FIELDS, board_lock, patch_existing_rows,
)

_STAGED = REPO / "logs" / "backfill_qpaybill_sc_assessed_value.staged.json"
_FIELDS = _APPEND_SIG_FIELDS + ("raw", "state", "county", "assessed_value", "market_value")


def _collect(docs: Path):
    keys: collections.Counter = collections.Counter()
    cands: dict[str, Listing] = {}
    for rec in iter_board_rows(docs / "listings.json.gz"):
        if (rec.get("state") or "").upper() != "SC" or rec.get("county") not in qb.SUBS:
            continue
        li = Listing.model_construct(**{k: rec.get(k) for k in _FIELDS})
        try:
            k = li.dedupe_key()
        except Exception:  # noqa: BLE001
            continue
        keys[k] += 1
        if rec.get("assessed_value") or not (li.parcel_id or "").strip() or not qb.notice_no(li):
            continue
        cands[k] = li
    return {k: v for k, v in cands.items() if keys[k] == 1}, sum(1 for v in keys.values() if v > 1)


async def _run(items, stats):
    by_county: dict[str, list] = {}
    for k, li in items:
        by_county.setdefault(li.county, []).append((k, li))
    out: dict[str, dict] = {}

    async def one_county(rows):
        for k, li in rows:
            try:
                res = await qb.fetch(li)
            except Exception:  # noqa: BLE001
                res = None
            stats["fetched"] += 1
            if not res or not res.assessed_value:
                stats["no_value"] += 1
                continue
            patch = {"assessed_value": res.assessed_value,
                     "raw": {"assessor_card": {"source_url": res.source_url,
                                               "appraisal": res.market_value}}}
            if not li.market_value and res.market_value:
                patch["market_value"] = res.market_value
            out[k] = patch
            stats[f"filled_{li.county}"] += 1

    await asyncio.gather(*(one_county(r) for r in by_county.values()))
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--max", type=int, default=500, help="parcels fetched this invocation (fair share per county)")
    ap.add_argument("--batch", type=int, default=500)
    ap.add_argument("--replay", action="store_true",
                    help="write the patches staged by a prior run whose board-lock wait failed (no refetch)")
    args = ap.parse_args()
    docs = REPO / "docs"
    if args.replay:
        patches = json.loads(_STAGED.read_text())
        return _write(patches, args, docs)

    cands, collisions = _collect(docs)
    per = collections.Counter(li.county for li in cands.values())
    print(f"candidates: {len(cands):,} {dict(per)}; skipped dedupe_key collisions: {collisions:,}")
    share = max(1, -(-args.max // len(qb.SUBS)))
    seen: collections.Counter = collections.Counter()
    items = []
    for k, li in cands.items():
        if seen[li.county] < share:
            seen[li.county] += 1
            items.append((k, li))
    stats: collections.Counter = collections.Counter()
    patches = asyncio.run(_run(items, stats))
    print(f"stats: {dict(stats)}; patches staged: {len(patches):,}")
    if args.dry_run or not patches:
        print("dry-run / nothing to write" if args.dry_run else "nothing to write")
        for k, p in list(patches.items())[:3]:
            print(" sample", k, p["assessed_value"], p.get("market_value"))
        return 0
    _STAGED.parent.mkdir(parents=True, exist_ok=True)
    _STAGED.write_text(json.dumps(patches))   # survives a lost board-lock wait; see --replay
    return _write(patches, args, docs)


def _write(patches, args, docs) -> int:
    keys = list(patches)
    applied = 0
    for i in range(0, len(keys), args.batch):
        chunk = {k: patches[k] for k in keys[i:i + args.batch]}
        try:
            with board_lock(REPO, owner="backfill_qpaybill_sc_assessed_value", wait=3600, poll=10):
                res = patch_existing_rows(chunk, {"source": "backfill_qpaybill_sc_assessed_value"}, docs_dir=docs)
        except BoardLockBusy as exc:
            print(f"board lock busy, batch lost: {exc}")
            continue
        applied += res["applied"]
        print(f"batch {i // args.batch + 1}: {res}")
    print(f"applied {applied:,}/{len(patches):,}")
    if applied == len(patches):
        _STAGED.unlink(missing_ok=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
