#!/usr/bin/env python3
"""One-shot catch-up: run the EXISTING, proven BT TaxPayer Portal enrichers
(enrichment_bt_appraisal_card.py / enrichment_bt_parcel_info.py) for Yadkin and
Person NC -- both already verified TENANTS entries ("YK"/"PR", confirmed live
2026-09-11) that have simply never been reached by the regular generic sweep.

WHY THIS EXISTS (2026-11-29). The generic sweep (enrichment_tail_extras.run_bt_cards /
run_bt_parcel_info) shares ONE MAX_CARDS=300 / MAX_LISTINGS=300 budget across all 14
TENANTS counties every run, sorted HOT/WARM tier first. Confirmed live: 0 of 1,756
Yadkin rows and 0 of 1,699 Person rows carry bt_appraisal_card or bt_parcel_info,
despite 1,387+760=2,147 rows eligible for the card and 927+484=1,411 eligible for the
parcel-info panel -- the backlog across the other 12 counties has apparently never
let the shared budget reach these two. This is NOT a new vendor, NOT new code, and NOT
the "atty_tax_verified_confirmed"/tax-payment cluster enrichment_bt_parcel_info.py's own
docstring already proved this vendor can't answer (2026-10-16, Warren County) -- this is
purely the legal_description/deed_book/deed_page/deed_date/account_number/mailing_address
panel plus the HEATED AREA/APPRAISED VALUE/beds-baths/SALES DATA PDF card, both of which
this vendor genuinely has for every TENANTS county.

Reuses bt_targets()/bt_parcel_info_targets() (enrichment_tail_extras.py) unmodified for
eligibility, just with the two counties pre-filtered and the shared caps raised for this
one-time run -- not altering the modules' own per-cycle caps.

Usage:
    python scripts/backfill_yadkin_person_bt.py --dry-run
    python scripts/backfill_yadkin_person_bt.py --allow-large
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import os
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))

from foreclosure_scraper.board_stream import iter_board_rows  # noqa: E402
from foreclosure_scraper.models import Listing  # noqa: E402
from foreclosure_scraper.web_artifact import (  # noqa: E402
    board_lock, board_patch_size_state, patch_existing_rows,
)

_SIG_FIELDS = ("state", "county", "parcel_id", "street_address", "zip_code",
              "case_number", "source_url", "listing_type")
COUNTIES = {"Yadkin", "Person"}
_WATCH_CARD = ("bt_appraisal_card",)
_WATCH_PINFO = ("bt_parcel_info",)


def _dedupe_key(rec: dict) -> Optional[str]:
    light = Listing.model_construct(**{k: rec.get(k) for k in _SIG_FIELDS})
    try:
        return light.dedupe_key()
    except Exception:  # noqa: BLE001
        return None


def _candidate(rec: dict) -> Listing:
    return Listing.model_construct(
        state=rec.get("state"), county=rec.get("county"), source=rec.get("source"),
        listing_type=rec.get("listing_type"), parcel_id=rec.get("parcel_id"),
        owner_name=rec.get("owner_name"), street_address=rec.get("street_address"),
        living_sqft=rec.get("living_sqft"), raw=rec.get("raw") or {})


async def _run(targets_by_key: dict, args: argparse.Namespace) -> dict:
    from foreclosure_scraper import enrichment_bt_appraisal_card as BT
    from foreclosure_scraper import enrichment_bt_parcel_info as BTP
    from foreclosure_scraper import enrichment_tail_extras as TAIL

    now = datetime.now(timezone.utc)
    listings = list(targets_by_key.values())

    card_targets = TAIL.bt_targets(listings, now)
    pinfo_targets = TAIL.bt_parcel_info_targets(listings, now)
    print(f"card-eligible: {len(card_targets)} | parcel-info-eligible: {len(pinfo_targets)}")

    if args.dry_run:
        return {}

    # Raise the shared per-cycle caps for this one-time scoped run only -- the
    # modules' own default caps (300) exist to budget the regular ALL-14-counties
    # sweep, not a run already pre-scoped to 2 small counties.
    BT.MAX_CARDS = max(BT.MAX_CARDS, len(card_targets) + 10)
    BTP.MAX_LISTINGS = max(BTP.MAX_LISTINGS, len(pinfo_targets) + 10)

    card_stats = await BT.enrich_bt_appraisal_card(card_targets) if card_targets else {}
    pinfo_stats = await BTP.enrich_bt_parcel_info(pinfo_targets) if pinfo_targets else {}
    print(f"card stats: {card_stats}")
    print(f"parcel-info stats: {pinfo_stats}")
    return {"card": card_stats, "pinfo": pinfo_stats}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--allow-large", action="store_true")
    args = ap.parse_args()

    docs = REPO / "docs"
    lock = contextlib.nullcontext() if args.dry_run else board_lock(
        REPO, owner="backfill_yadkin_person_bt", wait=600, poll=10)

    with lock:
        key_counts: Counter = Counter()
        targets_by_key: dict[str, Listing] = {}
        scanned = in_scope = 0

        for rec in iter_board_rows(docs / "listings.json.gz"):
            scanned += 1
            key = _dedupe_key(rec)
            if key is not None:
                key_counts[key] += 1

            county = (rec.get("county") or "").replace(" County", "").strip()
            if county not in COUNTIES or (rec.get("state") or "").upper() != "NC":
                continue
            in_scope += 1
            if key is None or key_counts[key] > 1:
                continue
            targets_by_key[key] = _candidate(rec)

        print(f"scanned {scanned:,} board rows | Yadkin+Person NC in scope: {in_scope:,} | "
              f"unique-keyed candidates: {len(targets_by_key):,}")

        before = {k: dict((rk, v.raw.get(rk)) for rk in (*_WATCH_CARD, *_WATCH_PINFO))
                  for k, v in targets_by_key.items()}

        asyncio.run(_run(targets_by_key, args))

        if args.dry_run:
            print("\nDRY RUN -- nothing written.")
            return 0

        patches: dict[str, dict] = {}
        filled_card = filled_pinfo = 0
        for key, li in targets_by_key.items():
            raw_patch = {}
            for rk in _WATCH_CARD:
                if li.raw.get(rk) and li.raw.get(rk) != before[key].get(rk):
                    raw_patch[rk] = li.raw[rk]
                    filled_card += 1
            for rk in _WATCH_PINFO:
                if li.raw.get(rk) and li.raw.get(rk) != before[key].get(rk):
                    raw_patch[rk] = li.raw[rk]
                    filled_pinfo += 1
            if raw_patch:
                patches[key] = {"raw": raw_patch}

        print(f"\nnewly filled this run: card={filled_card:,} parcel_info={filled_pinfo:,} "
              f"(total patches: {len(patches):,})")

        if not patches:
            print("\nnothing to write.")
            return 0

        size_state = board_patch_size_state(docs)
        _allow_large = args.allow_large or os.environ.get(
            "BOARD_PATCH_ALLOW_LARGE", "").strip().lower() in ("1", "true", "yes")
        if not size_state["ok"] and not _allow_large:
            print(f"\nREFUSING: {size_state['reason']}. Re-run with --allow-large.")
            return 1
        if _allow_large:
            os.environ["BOARD_PATCH_ALLOW_LARGE"] = "1"

        result = patch_existing_rows(patches, {"filled_card": filled_card, "filled_pinfo": filled_pinfo},
                                      docs_dir=docs)
        print(f"\nwrote board: patched {result['applied']}/{len(patches)} rows "
              f"(existing: {result['existing']:,}, not_found: {result['not_found']})")
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
