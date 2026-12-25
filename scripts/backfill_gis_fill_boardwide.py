#!/usr/bin/env python3
"""Board-wide driver for gis_fill.enrich_gis_fill() -- NC (one statewide OneMap service, all 100
counties) and the 16 SC_FILL counties, fills atty_deed_ref / atty_legal_description / assessed_value
/ market_value / acreage / street_address wherever a county's own free, open, no-CAPTCHA ArcGIS REST
parcel layer carries the fact and the row is still missing it. Same shape as
scripts/backfill_rowan_multiyear_tax.py: stream eligible candidates via gis_fill.needs(), batch, run
the real enrich_gis_fill() once per round, patch only what changed. apply_one() always stamps
raw['gis_fill'] (the dated screen) even on a non-match, so needs() correctly excludes an already-
screened row from the next round -- no re-fetching the same non-matching rows.

    BOARD_PATCH_ALLOW_LARGE=1 python scripts/backfill_gis_fill_boardwide.py --rounds 3 --batch-size 1500
"""
from __future__ import annotations

import argparse
import asyncio
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))

from foreclosure_scraper.board_stream import iter_board_rows  # noqa: E402
from foreclosure_scraper.gis_fill import needs, enrich_gis_fill  # noqa: E402
from foreclosure_scraper.models import Listing  # noqa: E402
from foreclosure_scraper.web_artifact import (  # noqa: E402
    board_patch_size_state, patch_existing_rows,
)

_FIELDS = ("state", "county", "parcel_id", "street_address", "zip_code", "case_number",
           "source_url", "listing_type", "source", "city", "raw", "owner_name",
           "assessed_value", "market_value", "acreage", "lot_size_sqft")


def _snapshot(li: Listing) -> dict:
    return {
        "raw_gis_fill": dict((li.raw or {}).get("gis_fill") or {}),
        "raw_deed": dict((li.raw or {}).get("county_deed_ref") or {}),
        "raw_legal": dict((li.raw or {}).get("county_legal") or {}),
        "assessed_value": li.assessed_value,
        "market_value": li.market_value,
        "acreage": li.acreage,
        "street_address": li.street_address,
    }


def _diff_patch(li: Listing, before: dict) -> dict:
    patch: dict = {}
    raw_patch: dict = {}
    if dict((li.raw or {}).get("gis_fill") or {}) != before["raw_gis_fill"]:
        raw_patch["gis_fill"] = li.raw.get("gis_fill")
    if dict((li.raw or {}).get("county_deed_ref") or {}) != before["raw_deed"]:
        raw_patch["county_deed_ref"] = li.raw.get("county_deed_ref")
    if dict((li.raw or {}).get("county_legal") or {}) != before["raw_legal"]:
        raw_patch["county_legal"] = li.raw.get("county_legal")
    if raw_patch:
        patch["raw"] = raw_patch
    # assessed_value / market_value / acreage ARE written (2026-12-25). They used to be left to
    # the gis_attrs lane, but apply_one() stamps raw['gis_fill'].value = "found" either way, so
    # the stamp said found while the figure was thrown away, and needs() then skipped the row
    # for RECHECK_DAYS. apply_one() fills a field only when the row had none, so this never
    # replaces a figure the row already carried when it was read.
    for f in ("street_address", "assessed_value", "market_value", "acreage"):
        if getattr(li, f) != before[f]:
            if f != "street_address" and before[f]:
                continue                      # belt and braces: never over a figure
            patch[f] = getattr(li, f)
    return patch


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--allow-large", action="store_true")
    ap.add_argument("--rounds", type=int, default=3)
    ap.add_argument("--batch-size", type=int, default=1500)
    ap.add_argument("--budget-s", type=float, default=240.0)
    args = ap.parse_args()

    docs_dir = REPO / "docs"
    if not args.dry_run:
        size_state = board_patch_size_state(docs_dir)
        if not size_state["ok"] and not args.allow_large:
            print(f"REFUSING: {size_state['reason']}. Re-run with --allow-large.")
            return 1
        if args.allow_large:
            os.environ["BOARD_PATCH_ALLOW_LARGE"] = "1"

    # Rows whose save is refused three passes running (a key several rows hold:
    # unsafe_identity_skipped, or two candidates of one key) rest for a day, then longer.
    # Without this the first --batch-size candidates in board order were the same refused
    # rows every round and nothing behind them was ever reached (2026-12-24: 467 applies of 0).
    from foreclosure_scraper.patch_identity import UnreachedRows
    unreached = UnreachedRows(REPO / "var" / "gis_fill_unreached.json")

    now = datetime.now(timezone.utc)
    cum = {"screened": 0, "deed": 0, "legal": 0, "value": 0, "acres": 0, "address": 0}
    for rnd in range(1, args.rounds + 1):
        candidates: list[Listing] = []
        scanned = 0
        resting_rows = 0
        for rec in iter_board_rows(docs_dir / "listings.json.gz"):
            scanned += 1
            if (rec.get("state") or "").upper() not in ("NC", "SC"):
                continue
            li = Listing.model_construct(**{k: rec.get(k) for k in _FIELDS if k != "raw"})
            li.raw = dict(rec.get("raw") or {})
            if needs(li, now):
                try:
                    if unreached.resting(li.dedupe_key()):
                        resting_rows += 1
                        continue
                except Exception:  # noqa: BLE001
                    pass
                candidates.append(li)
                if len(candidates) >= args.batch_size:
                    break
        print(f"round {rnd}/{args.rounds}: scanned {scanned}, eligible {len(candidates)}, "
              f"resting after three refused saves {resting_rows}")
        if not candidates:
            print("nothing left eligible.")
            break

        before = {li.dedupe_key(): _snapshot(li) for li in candidates}
        t0 = time.time()
        stats = asyncio.run(enrich_gis_fill(candidates, budget_s=args.budget_s))
        print(f"  {stats}  ({time.time() - t0:.1f}s)")
        for k in cum:
            cum[k] += stats.get(k, 0)

        patches: dict[str, dict] = {}
        dropped = 0
        collided: set = set()
        for li in candidates:
            key = li.dedupe_key()
            p = _diff_patch(li, before[key])
            if not p:
                continue
            if key in patches:
                dropped += 1
                collided.add(key)
                continue
            patches[key] = p
        print(f"patches staged: {len(patches)} (dropped as dedupe_key collisions: {dropped})")

        if args.dry_run:
            print("dry-run: not written.")
            continue
        refused = set(collided)
        if not patches:
            print("nothing to write.")
        else:
            result = patch_existing_rows(
                patches,
                {"gis_fill_boardwide": {"candidates": len(candidates), "matched": len(patches)}},
                docs_dir=docs_dir,
            )
            print("patch_existing_rows:", result)
            refused |= set(result.get("unsafe_identity_skipped") or [])
            if not result.get("written") and not result.get("applied"):
                refused |= set(patches)
        for key in {li.dedupe_key() for li in candidates}:
            unreached.record(key, finished=key in patches and key not in refused)
        unreached.save()

    print("cumulative:", cum)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
