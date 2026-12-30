#!/usr/bin/env python3
"""Which rows would take their parcel's cleared tax verdict (tax_binding.share_parcel_verdicts).

Read only: opens board.db and the verification ledgers, writes nothing but the two plan files.
The change itself is made by score_board_streaming.py, which attaches the verdicts, restores the
county's balance, rescores the whole parcel and keeps an undo file:

  scripts/plan_sibling_verdicts.py --ledger-dir docs/handoff/verification \\
      --ids-out data/plans/sibling_verdict_ids.json --plan-out data/plans/sibling_verdicts.jsonl
  scripts/score_board_streaming.py --ledger-dir docs/handoff/verification \\
      --only-ids data/plans/sibling_verdict_ids.json --by-id --apply
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from collections import Counter, defaultdict
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))
sys.path.insert(0, str(REPO / "scripts"))

from foreclosure_scraper import board_db  # noqa: E402
from foreclosure_scraper.tax_binding import SHARED_PARCEL  # noqa: E402
from foreclosure_scraper.verification import apply as vapply  # noqa: E402
from foreclosure_scraper.verification.core import records_of, row_keys  # noqa: E402
from score_board_streaming import hydrate, read_batch  # noqa: E402


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--ledger-dir", default=str(REPO / "docs" / "handoff" / "verification"))
    ap.add_argument("--ids-out", required=True)
    ap.add_argument("--plan-out", required=True)
    args = ap.parse_args(argv)
    conn = board_db.connect_ro(board_db.db_path())
    shared = board_db._Shared(conn)
    groups = defaultdict(list)
    for lid, state, county, parcel in conn.execute("SELECT id, state, county, parcel_id FROM listings"):
        if not parcel:
            continue
        key = row_keys({"state": state, "county": county, "parcel_id": parcel})[0]
        if key.startswith("parcel:"):
            groups[key].append(lid)
    groups = [g for g in groups.values() if len(g) > 1]
    print(f"parcels with two or more rows: {len(groups):,}")

    loaded = vapply.load_all(Path(args.ledger_dir))        # once, not once per batch
    vapply.load_all = lambda _d: loaded
    c, ids, lines = Counter(), [], []
    batch: list[int] = []

    def run():
        if not batch:
            return
        lis = {}
        for lid, rec in read_batch(conn, shared, batch):
            li = hydrate(rec)
            if li is not None:
                lis[lid] = li
        stats = vapply.apply_verification(list(lis.values()), Path(args.ledger_dir))["parcel_shared"]
        c.update(stats)
        for lid, li in lis.items():
            raw = li.raw if isinstance(li.raw, dict) else {}
            rec = next((r for r in records_of(raw) if r.get("signal") == "tax_lien" and r.get(SHARED_PARCEL)), None)
            if rec is None:
                continue
            ds = raw.get("distress_stack") or {}
            owed = raw.get("tax_owed") or {}
            ids.append(lid)
            lines.append({"id": lid, "county": f"{li.state}:{li.county}", "source": li.source,
                          "verdict": rec.get("verdict"), "checked_at": rec.get("checked_at"),
                          "tier_now": ds.get("tier"), "signals_now": ds.get("signals"),
                          "balance_now": owed.get("balance"), "year": owed.get("year"),
                          "evidence": {k: rec["evidence"].get(k) for k in
                                       ("amount_due", "bill_year", "not_yet_delinquent_due", "claimed_years")}})
        batch.clear()

    for g in groups:
        batch.extend(g)
        if len(batch) >= 5000:
            run()
    run()
    Path(args.ids_out).write_text(json.dumps(sorted(ids)))
    Path(args.plan_out).write_text("".join(json.dumps(x, default=str) + "\n" for x in lines))
    print(dict(c), f"rows: {len(ids):,}")
    for name, key in (("verdict", "verdict"), ("tier now", "tier_now"), ("source", "source")):
        print(name, Counter(x[key] for x in lines).most_common(20))
    taxed = [x for x in lines if set(x["signals_now"] or []) & {"tax_lien", "tax_sale", "tax_lien_chronic"}]
    print(f"scoring a tax signal now: {len(taxed):,}", Counter(x['tier_now'] for x in taxed))
    print(f"showing a balance now: {sum(1 for x in lines if x['balance_now']):,}")
    return 0


if __name__ == "__main__":
    os.environ.setdefault("PYTHONWARNINGS", "ignore")
    raise SystemExit(main())
