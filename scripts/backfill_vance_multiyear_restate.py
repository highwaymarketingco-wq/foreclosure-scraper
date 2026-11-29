#!/usr/bin/env python3
"""One-off backfill: run enrichment_ustaxdata_multiyear_tax.enrich_ustaxdata_multiyear_tax()
over Vance NC rows that ALREADY carry raw['ustaxdata_delinquent_tax'] (with its stored
bills[]) but never got multi_year_delinquent_tax/two_year_delinquent restated from it.

WHY THIS EXISTS (2026-11-29). backfill_vance_ustaxdata_tax.py's own _run_one_batch() never
called this restatement at all until today -- unlike backfill_robeson_alexander_ustaxdata_tax.py,
which always has. Confirmed live: 0 of 469 Vance NC rows carrying a real ustaxdata_delinquent_tax
block had multi_year_delinquent_tax, despite enrich_ustaxdata's own per-fetch stats repeatedly
showing real multi-year delinquency among them (31+19 in one same-day backfill run alone). Fixed
going forward in backfill_vance_ustaxdata_tax.py itself; this script is the one-shot catch-up for
rows that were already fetched before that fix existed, so they are never revisited by that
script again (its own eligibility gate skips any row that already carries
raw['ustaxdata_delinquent_tax']).

Pure compute, no network: enrich_ustaxdata_multiyear_tax() reads raw['ustaxdata_delinquent_tax']
['bills'] (already on the row) and is STATUS-based, not amount-based (enrichment_ustaxdata_
multiyear_tax.py's own docstring) -- it needs no real dollar amount, so it works even though
Vance's own bill-detail hop is walled (confirmed live HTTP 500, see enrichment_ustaxdata_tax_
search.py's _DETAIL_WALLED_TENANTS). Idempotent and additive-only: _eligible() inside that
function already skips a row that carries multi_year_delinquent_tax already, so a second run is
a no-op for rows this one already landed.

Usage:
    python scripts/backfill_vance_multiyear_restate.py --dry-run
    python scripts/backfill_vance_multiyear_restate.py --allow-large
"""
from __future__ import annotations

import argparse
import contextlib
import os
import sys
from collections import Counter
from pathlib import Path
from typing import Optional

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))

from foreclosure_scraper.board_stream import iter_board_rows  # noqa: E402
from foreclosure_scraper.enrichment_ustaxdata_multiyear_tax import (  # noqa: E402
    enrich_ustaxdata_multiyear_tax,
)
from foreclosure_scraper.models import Listing  # noqa: E402
from foreclosure_scraper.web_artifact import (  # noqa: E402
    board_lock, board_patch_size_state, patch_existing_rows,
)

_SIG_FIELDS = ("state", "county", "parcel_id", "street_address", "zip_code",
              "case_number", "source_url", "listing_type")
_WATCH_KEYS = ("multi_year_delinquent_tax", "two_year_delinquent")
COUNTY = "Vance"


def _dedupe_key(rec: dict) -> Optional[str]:
    light = Listing.model_construct(**{k: rec.get(k) for k in _SIG_FIELDS})
    try:
        return light.dedupe_key()
    except Exception:  # noqa: BLE001 - a row too malformed to key is simply skipped
        return None


def _candidate(rec: dict) -> Optional[Listing]:
    raw = rec.get("raw")
    if not isinstance(raw, dict) or not isinstance(raw.get("ustaxdata_delinquent_tax"), dict):
        return None
    return Listing.model_construct(
        state=rec.get("state"), county=rec.get("county"), source=rec.get("source"),
        listing_type=rec.get("listing_type"), parcel_id=rec.get("parcel_id"), raw=raw)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--allow-large", action="store_true")
    args = ap.parse_args()

    docs = REPO / "docs"
    lock = contextlib.nullcontext() if args.dry_run else board_lock(
        REPO, owner="backfill_vance_multiyear_restate", wait=600, poll=10)

    with lock:
        key_counts: Counter = Counter()
        patches: dict[str, dict] = {}
        scanned = in_scope = already_had_it = no_udt_block = qualified = 0

        for rec in iter_board_rows(docs / "listings.json.gz"):
            scanned += 1
            key = _dedupe_key(rec)
            if key is not None:
                key_counts[key] += 1

            if (rec.get("county") or "").replace(" County", "").strip().lower() != COUNTY.lower() \
                    or (rec.get("state") or "").upper() != "NC":
                continue
            in_scope += 1
            raw = rec.get("raw") or {}
            if not isinstance(raw, dict) or not isinstance(raw.get("ustaxdata_delinquent_tax"), dict):
                no_udt_block += 1
                continue
            if raw.get("multi_year_delinquent_tax"):
                already_had_it += 1
                continue
            if key is None:
                continue
            li = _candidate(rec)
            if li is None:
                continue
            # li.raw IS raw (same dict object, not a copy, matching backfill_tax_aging_
            # surfaced.py's own _candidate() convention) -- already confirmed above that
            # multi_year_delinquent_tax was absent before this call, so whatever the function
            # just wrote is new by construction; no before/after diff needed (one would always
            # compare the mutated dict to itself and find nothing changed).
            enrich_ustaxdata_multiyear_tax([li])
            raw_patch = {k: li.raw[k] for k in _WATCH_KEYS if li.raw.get(k)}
            if raw_patch:
                patches[key] = {"raw": raw_patch}
                if raw_patch.get("multi_year_delinquent_tax"):
                    qualified += 1

        collisions = {k for k in patches if key_counts[k] > 1}
        for k in collisions:
            del patches[k]

        print(f"scanned {scanned:,} board rows | {COUNTY} NC rows: {in_scope:,} | "
              f"no ustaxdata_delinquent_tax block: {no_udt_block:,} | "
              f"already carried multi_year_delinquent_tax: {already_had_it:,}")
        print(f"newly restated this run (dedupe-safe): {len(patches):,} "
              f"(of which {qualified:,} carry a real multi_year_delinquent_tax, the rest only "
              f"a confirmed-not-two-year-plus two_year_delinquent) "
              f"| dropped as dedupe_key collisions: {len(collisions):,}")

        if args.dry_run:
            print("\nDRY RUN -- nothing written.")
            return 0
        if not patches:
            print("\nnothing to do.")
            return 0

        size_state = board_patch_size_state(docs)
        _allow_large = args.allow_large or os.environ.get(
            "BOARD_PATCH_ALLOW_LARGE", "").strip().lower() in ("1", "true", "yes")
        if not size_state["ok"] and not _allow_large:
            print(f"\nREFUSING: {size_state['reason']}. Re-run with --allow-large.")
            return 1
        if _allow_large:
            os.environ["BOARD_PATCH_ALLOW_LARGE"] = "1"

        result = patch_existing_rows(patches, {"qualified": qualified}, docs_dir=docs)
        print(f"\nwrote board: patched {result['applied']}/{len(patches)} rows "
              f"(existing: {result['existing']:,}, not_found: {result['not_found']})")
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
