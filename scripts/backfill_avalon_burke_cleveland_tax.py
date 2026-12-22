#!/usr/bin/env python3
"""Burke/Cleveland NC delinquent tax backfill via the Avalon Wildfire API.

Runs the scraper in src/foreclosure_scraper/scrapers/counties_nc/avalon_burke_cleveland_tax.py
(ENABLED only via BURKE_CLEVELAND_WILDFIRE_TAX=1, set here, since main.py's own Mac-driven
run must never attempt this -- the Mac's IP is CloudFront-blocked for this client_id).
VM-ONLY. Dry run by default; --apply lands the rows via web_artifact.append_new_rows under
board_lock, with the tax intake guard already in that path (web_artifact.append_new_rows ->
dedupe -> enrich_tax_owed; the ingest guard itself runs inside main.py's own filter chain and
inside append_new_rows's caller here before landing, see below).

  BURKE_CLEVELAND_WILDFIRE_TAX=1 .venv/bin/python3.12 scripts/backfill_avalon_burke_cleveland_tax.py --county Burke --limit 60
  BURKE_CLEVELAND_WILDFIRE_TAX=1 .venv/bin/python3.12 scripts/backfill_avalon_burke_cleveland_tax.py --county Burke
  BURKE_CLEVELAND_WILDFIRE_TAX=1 .venv/bin/python3.12 scripts/backfill_avalon_burke_cleveland_tax.py --county Burke --apply

Writes an undo file (data/undo/avalon_<county>_<timestamp>.json, the list of dedupe keys this
run added) before applying, so a bad landing can be identified and removed by key.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

os.environ.setdefault("BURKE_CLEVELAND_WILDFIRE_TAX", "1")

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from foreclosure_scraper import tax_ingest_guard  # noqa: E402
from foreclosure_scraper.scrapers.counties_nc import avalon_burke_cleveland_tax as m  # noqa: E402

SCRAPERS = {"Burke": m.BurkeWildfireTax, "Cleveland": m.ClevelandWildfireTax}


def bucket_report(rows) -> dict:
    """not_due / one_year / two_to_four / five_plus / no_year, per tax_ingest_guard's own
    verdict()/unpaid_years() -- the same definitions main.py's filter chain and
    append_new_rows's caller use, so this report matches what would actually land."""
    buckets = Counter()
    for li in rows:
        v = tax_ingest_guard.verdict(li)
        if v == "not_yet_due":
            buckets["not_due"] += 1
            continue
        years = tax_ingest_guard.unpaid_years(li)
        matured = len(years)
        if v == "no_year" or matured == 0:
            buckets["no_year"] += 1
        elif matured == 1:
            buckets["one_year"] += 1
        elif matured <= 4:
            buckets["two_to_four"] += 1
        else:
            buckets["five_plus"] += 1
    return dict(buckets)


async def fetch_county(county: str, limit: int | None) -> list:
    scraper = SCRAPERS[county]()
    if limit:
        scraper.apply_row_limit(limit)
    rows = await scraper.fetch()
    return list(rows)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--county", required=True, choices=sorted(SCRAPERS))
    ap.add_argument("--limit", type=int, default=None,
                    help="cap the sweep at roughly this many parcel leads (apply_row_limit)")
    ap.add_argument("--apply", action="store_true", help="land the rows; default is dry-run only")
    args = ap.parse_args()

    print(f"[{args.county}] fetching (limit={args.limit})...", flush=True)
    try:
        rows = asyncio.run(fetch_county(args.county, args.limit))
    except Exception as exc:  # noqa: BLE001
        msg = str(exc)
        if "wildfire wall" in msg.lower() or "403" in msg:
            print(f"[{args.county}] WALLED: {msg}. STOPPING -- per the owner's compliance "
                  f"line this is reported, not worked around.")
            return 1
        raise
    print(f"[{args.county}] parcels fetched: {len(rows)}")
    total_owed = round(sum(li.judgment_amount or 0.0 for li in rows), 2)
    with_payments = sum(1 for li in rows
                         if (li.raw or {}).get("avalon_wildfire", {}).get("has_payment_history"))
    print(f"[{args.county}] total owed across all parcels: ${total_owed:,.2f}")
    print(f"[{args.county}] parcels with a real payment-history entry: {with_payments}")
    print(f"[{args.county}] tax-intake-guard bucket breakdown (BEFORE applying): "
          f"{bucket_report(rows)}")

    if not args.apply:
        print(f"[{args.county}] DRY RUN ONLY -- nothing written. Re-run with --apply to land.")
        return 0

    keys_before = sorted({li.dedupe_key() for li in rows})
    undo_dir = ROOT / "data" / "undo"
    undo_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    undo_path = undo_dir / f"avalon_{args.county.lower()}_{stamp}.json"
    undo_path.write_text(json.dumps({"county": args.county, "at": stamp,
                                      "dedupe_keys": keys_before}, indent=2))
    print(f"[{args.county}] undo file written: {undo_path}")

    sys.path.insert(0, str(ROOT / "scripts"))
    from run_scoped_scrapers import apply_rows_streaming  # noqa: E402
    from foreclosure_scraper.web_artifact import board_lock  # noqa: E402

    with board_lock(owner="backfill_avalon_burke_cleveland_tax", max_runtime=7200, wait=3600):
        stats = apply_rows_streaming(
            rows, docs_dir=ROOT / "docs", write=True, score=True,
            note=f"Avalon Wildfire backfill: {args.county} NC delinquent tax")
    print(f"[{args.county}] applied: {json.dumps(stats, default=str, indent=2)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
