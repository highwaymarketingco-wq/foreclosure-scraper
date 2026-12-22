#!/usr/bin/env python3
"""Report-only: real bucket breakdown for the two distinct Rutherford NC tax sources the
2026-12-22 classification report may have conflated.

1. counties_nc.rutherford_wildfire_tax -- the Sturgis/Avalon Wildfire reader. Its raw block
   (rutherford_wildfire) already names every unpaid levy year in tax_years; the only reason
   it ever looked like "latest year only" is that unpaid_levy_years() couldn't see the block
   (fixed 2026-12-22, commit 944bd00be). This reports the REAL bucket breakdown read
   straight from tax_years, which should now also match tax_ingest_guard.unpaid_years().

2. counties_nc.rutherford_tax -- the TR-452 report reader, the 9,143-row source the
   classification report actually named. Its own raw block (rutherford_tax) carries only a
   single scalar tax_year (the report's banner year, not per-bill) PLUS a bill_numbers list
   whose own strings encode a year (e.g. "0000000022-2025-2025-0000-00-REG"). This checks,
   per row, whether that embedded year ever actually DIFFERS across a parcel's bills -- i.e.
   whether extracting it would surface any real multi-year signal, or whether (as the one
   real 2-bill fixture sampled 2026-08-03 showed: same year, split sequence 00/01, likely a
   supplemental-assessment split, not a second year) multi-bill parcels are overwhelmingly
   same-year splits.

No board write.

  BOARD_DB=/home/opc/board.db .venv/bin/python3.12 scripts/report_rutherford_year_classification.py
"""
from __future__ import annotations

import re
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from foreclosure_scraper import tax_calendar as _cal  # noqa: E402
from foreclosure_scraper import tax_ingest_guard  # noqa: E402
from foreclosure_scraper.board_stream import iter_board_rows  # noqa: E402

_BILL_YEAR_RE = re.compile(r"^\d{8,12}-(\d{4})-(\d{4})-\d{4}-\d{2}")


def _bucket(matured: int) -> str:
    if matured == 0:
        return "not_due"
    if matured == 1:
        return "one_year"
    if matured <= 4:
        return "two_to_four"
    return "five_plus"


def _as_row_obj(row: dict):
    from foreclosure_scraper.models import Listing
    try:
        return Listing.model_validate(row)
    except Exception:  # noqa: BLE001
        return None


def report_wildfire(docs) -> None:
    print("=== counties_nc.rutherford_wildfire_tax ===")
    total = 0
    buckets = Counter()
    guard_agrees = 0
    guard_rows_checked = 0
    for row in iter_board_rows(docs):
        if row.get("source") != "counties_nc.rutherford_wildfire_tax":
            continue
        total += 1
        blk = (row.get("raw") or {}).get("rutherford_wildfire", {})
        years = blk.get("tax_years") or []
        state, county = row.get("state"), row.get("county")
        matured = len(_cal.completed_delinquent_years(years, state, county))
        buckets[_bucket(matured)] += 1
        li = _as_row_obj(row)
        if li is not None:
            guard_rows_checked += 1
            if sorted(set(tax_ingest_guard.unpaid_years(li))) == sorted(set(years)):
                guard_agrees += 1
    print(f"rows: {total}")
    print(f"bucket breakdown (read direct from tax_years): {dict(buckets)}")
    print(f"tax_ingest_guard.unpaid_years() now agrees with raw tax_years on "
          f"{guard_agrees}/{guard_rows_checked} checked rows")


def report_tr452(docs) -> None:
    print("\n=== counties_nc.rutherford_tax (TR-452) ===")
    total = 0
    single_bill = 0
    multi_bill_same_year = 0
    multi_bill_diff_year = 0
    buckets_as_reported = Counter()   # using the single scalar tax_year today
    buckets_if_extracted = Counter()  # using years extracted from bill_numbers
    examples_diff_year: list[dict] = []
    for row in iter_board_rows(docs):
        if row.get("source") != "counties_nc.rutherford_tax":
            continue
        total += 1
        blk = (row.get("raw") or {}).get("rutherford_tax", {})
        bill_numbers = blk.get("bill_numbers") or []
        scalar_year = blk.get("tax_year")
        state, county = row.get("state"), row.get("county")

        scalar_years = [int(scalar_year)] if (scalar_year and str(scalar_year).isdigit()) else []
        matured_scalar = len(_cal.completed_delinquent_years(scalar_years, state, county))
        buckets_as_reported[_bucket(matured_scalar)] += 1

        extracted = set()
        for b in bill_numbers:
            m = _BILL_YEAR_RE.match(str(b))
            if m:
                extracted.add(int(m.group(1)))
        if len(bill_numbers) <= 1:
            single_bill += 1
        elif len(extracted) <= 1:
            multi_bill_same_year += 1
        else:
            multi_bill_diff_year += 1
            if len(examples_diff_year) < 5:
                examples_diff_year.append({"parcel": blk.get("parcel"),
                                            "bill_numbers": bill_numbers,
                                            "years": sorted(extracted)})
        matured_extracted = len(_cal.completed_delinquent_years(sorted(extracted) or scalar_years,
                                                                 state, county))
        buckets_if_extracted[_bucket(matured_extracted)] += 1

    print(f"rows: {total}")
    print(f"single-bill parcels: {single_bill}")
    print(f"multi-bill, all bills same embedded year (splits, not multi-year): "
          f"{multi_bill_same_year}")
    print(f"multi-bill, bills span DIFFERENT embedded years (real multi-year signal): "
          f"{multi_bill_diff_year}")
    print(f"bucket breakdown AS REPORTED TODAY (single scalar tax_year): "
          f"{dict(buckets_as_reported)}")
    print(f"bucket breakdown IF bill_numbers' own years were extracted: "
          f"{dict(buckets_if_extracted)}")
    print(f"sample of differing-year parcels (up to 5): {examples_diff_year}")


def main() -> int:
    docs = ROOT / "docs" / "listings.json.gz"
    report_wildfire(docs)
    report_tr452(docs)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
