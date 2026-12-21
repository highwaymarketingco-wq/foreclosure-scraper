#!/usr/bin/env python3
"""Backfill raw['two_year_delinquent'] / raw['multi_year_delinquent_tax'] on York County SC rows
from the York Treasurer's tax-record search.

THE "WALL" (2026-12-08, live). www.yorkcountysc.gov (Cloudflare, plain 403) is the county's
brochure site, NOT where the tax data lives. Its own Treasurer link (yorkcountygov.com/taxes ->
302) lands on https://www.secured-server.biz/YorkCounty/HP/ -- a CivicPlus/servlet "Search Tax
Records" page with NO Cloudflare, NO CAPTCHA, answering plain curl/urllib. The page's own JS
POSTs (form-encoded) to /YorkCounty/HP/:

    command=SEARCH_TAX_RECORDS&searchQuery=<TMS>&page=1&pageSize=100&sortColumn=year
    &sortDirection=desc&yearFilter=All&typeFilter=All&statusFilter=All

and gets JSON back: {totalRecords, records:[{taxYear, recordType (Property/Delinquent/Mobile
Home/Vehicle/Watercraft), paymentStatus (Unpaid/Paid/Paid by Overage/Refund/Tax Sale/Nulla
Bono), amountPaid, receiptNumber, ownerName1, propertyDescription, lastPaymentDate}]}.
The flat 10-digit TMS on the board (e.g. 5550000151) matches exactly; a bare prefix matches
nothing. The amount DUE is not exposed (only amountPaid), so no dollar balance is written,
only the unpaid-year history. Example: TMS 5550000151 returns 15 rows, tax years 2025 and
2024 "Delinquent"/"Unpaid", 2021-2023 Paid (auction/redeemed notes in ownerName2).

A parcel with zero records (some TMS shapes, e.g. 6320204009) is a real "not found" and is
left untouched. Results are appended to a checkpoint JSONL so a re-run resumes.

    .venv/bin/python scripts/backfill_york_tax.py --limit 300 --dry-run
    scripts/with_board_lock.sh york_tax -- env BOARD_PATCH_ALLOW_LARGE=1 \\
        .venv/bin/python scripts/backfill_york_tax.py --limit 3000
"""
from __future__ import annotations

import argparse
import asyncio
import collections
import contextlib
import json
import re
import sys
import time
from datetime import date
from pathlib import Path
from typing import Optional

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))

import httpx  # noqa: E402

from foreclosure_scraper import tax_calendar  # noqa: E402
from foreclosure_scraper.board_stream import iter_board_rows  # noqa: E402
from foreclosure_scraper.models import Listing, _normalize_parcel  # noqa: E402
from foreclosure_scraper.scrapers.counties_generic.multi_year_delinquent_tax import (  # noqa: E402
    _longest_run,
)
from foreclosure_scraper.web_artifact import BoardLockBusy, board_lock, patch_existing_rows  # noqa: E402

URL = "https://www.secured-server.biz/YorkCounty/HP/"
STATE, COUNTY = "SC", "York"
SOURCE_SLUG = "backfill_york_tax"
MULTIYEAR_KEY, TWO_YEAR_KEY = "multi_year_delinquent_tax", "two_year_delinquent"
CHECKPOINT = REPO / "docs" / "york_tax_checkpoint.jsonl"
_LIGHT_FIELDS = ("state", "county", "parcel_id", "street_address", "zip_code",
                 "case_number", "source_url", "listing_type", "source", "raw")
_UNPAID = {"unpaid", "tax sale"}
_REAL_TYPES = {"property", "delinquent", "mobile home"}  # a vehicle/boat bill is not the parcel's


def _digits(s) -> str:
    return re.sub(r"\D", "", str(s or ""))


def unpaid_years(records: list[dict]) -> tuple[list[int], int]:
    """(sorted unpaid levy years, total real-property records considered)."""
    yrs, seen = set(), 0
    for r in records:
        if (r.get("recordType") or "").strip().lower() not in _REAL_TYPES:
            continue
        seen += 1
        if (r.get("paymentStatus") or "").strip().lower() in _UNPAID:
            y = tax_calendar.levy_year(r.get("taxYear"))
            if y:
                yrs.add(y)
    return sorted(yrs), seen


def build_blocks(years: list[int], parcel_id: str, today: Optional[date] = None):
    today = today or date.today()
    matured = tax_calendar.completed_delinquent_years(years, STATE, COUNTY, today)
    two = {"is_two_year_plus": len(matured) >= 2, "years": len(matured),
           "oldest_year": min(matured) if matured else None, "source": SOURCE_SLUG}
    multi = None
    if len(years) >= 2 and matured:
        current = [y for y in years if y not in matured]
        multi = {
            "years": years, "years_delinquent": len(matured), "unpaid_bill_years": len(years),
            "matured_years": matured, "matured_years_delinquent": len(matured),
            "consecutive_years": _longest_run(years), "first_year": years[0],
            "latest_year": years[-1], "latest_matured_year": max(matured),
            "current_levy_year": (current[-1] if current else None),
            "in_current_levy": bool(current), "year": years[-1],
            "amount_basis": "unpaid_year_only",  # amount due is not published by this portal
            "layers": [SOURCE_SLUG], "parcel_key": _normalize_parcel(parcel_id),
        }
    return two, multi


class QueryFailed(Exception):
    """One TMS lookup failed; str() is the short reason shown in the run's failure summary."""


async def query(client: httpx.AsyncClient, tms: str) -> list[dict]:
    """Records for one TMS. Raises QueryFailed with the reason on a transport/shape failure
    (never a silent empty)."""
    data = {"command": "SEARCH_TAX_RECORDS", "searchQuery": tms, "page": "1", "pageSize": "100",
            "sortColumn": "year", "sortDirection": "desc", "yearFilter": "All",
            "typeFilter": "All", "statusFilter": "All"}
    try:
        r = await client.post(URL, data=data)
    except httpx.HTTPError as exc:
        raise QueryFailed(f"transport {type(exc).__name__}") from exc
    if r.status_code != 200:
        raise QueryFailed(f"HTTP {r.status_code}")
    try:
        j = r.json()
    except ValueError:
        raise QueryFailed("response is not JSON") from None
    if not isinstance(j, dict) or "records" not in j or "totalRecords" not in j:
        raise QueryFailed("JSON without records/totalRecords")
    if j["totalRecords"] > len(j["records"]):  # paged past pageSize: refuse a truncated history
        raise QueryFailed("more records than one page")
    return j["records"]


BREAKER = 15  # consecutive failed lookups that stop a run


async def run(targets: list[tuple[str, str]], conc: int, pace: float
              ) -> tuple[dict[str, dict], collections.Counter, bool]:
    """(answers by key, failure reasons with counts, whether the circuit breaker stopped the run)."""
    done: dict[str, dict] = {}
    reasons: collections.Counter = collections.Counter()
    q: asyncio.Queue = asyncio.Queue()
    for t in targets:
        q.put_nowait(t)
    fails = 0

    async def worker(client):
        nonlocal fails
        while not q.empty() and fails < BREAKER:
            key, pid = q.get_nowait()
            try:
                recs = await query(client, _digits(pid))
            except QueryFailed as exc:
                reasons[str(exc)] += 1
                recs = None
            except Exception as exc:  # noqa: BLE001 - counted and reported, never silent
                reasons[f"unexpected {type(exc).__name__}: {exc}"[:120]] += 1
                recs = None
            if recs is None:
                fails += 1
            else:
                fails = 0
                ys, seen = unpaid_years(recs)
                done[key] = {"parcel_id": pid, "records": seen, "unpaid_years": ys}
                with CHECKPOINT.open("a") as f:
                    f.write(json.dumps({"key": key, **done[key]}) + "\n")
            await asyncio.sleep(pace)

    async with httpx.AsyncClient(timeout=30, headers={"User-Agent": "Mozilla/5.0"}) as c:
        await asyncio.gather(*(worker(c) for _ in range(conc)))
    return done, reasons, fails >= BREAKER


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=300)
    ap.add_argument("--concurrency", type=int, default=4)
    ap.add_argument("--pace", type=float, default=0.3)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    docs = REPO / "docs"

    prior: dict[str, dict] = {}
    if CHECKPOINT.exists():
        for line in CHECKPOINT.read_text().splitlines():
            with contextlib.suppress(ValueError):
                d = json.loads(line)
                prior[d["key"]] = d

    rows: dict[str, str] = {}
    dup: set[str] = set()
    for rec in iter_board_rows(docs / "listings.json.gz"):
        if (rec.get("state") or "").strip().upper() != STATE or (rec.get("county") or "").strip() != COUNTY:
            continue
        li = Listing.model_construct(**{k: rec.get(k) for k in _LIGHT_FIELDS})
        raw = li.raw if isinstance(li.raw, dict) else {}
        if TWO_YEAR_KEY in raw or MULTIYEAR_KEY in raw or len(_digits(li.parcel_id)) < 8:
            continue
        try:
            k = li.dedupe_key()
        except Exception:  # noqa: BLE001
            continue
        if k in rows:
            dup.add(k)
        rows[k] = str(li.parcel_id)
    for k in dup:
        rows.pop(k, None)
    todo = [(k, p) for k, p in rows.items() if k not in prior][: args.limit]
    print(f"York/SC eligible: {len(rows):,}; checkpointed: {len(prior):,}; querying now: {len(todo):,}")

    t0 = time.time()
    done, reasons, tripped = (asyncio.run(run(todo, args.concurrency, args.pace)) if todo
                              else ({}, collections.Counter(), False))
    print(f"queried {len(done):,} in {time.time() - t0:.0f}s")
    if reasons:
        print("failed lookups: " + "; ".join(f"{r} x{n}" for r, n in reasons.most_common()))
    if tripped:
        print(f"SOURCE FAILING: circuit breaker tripped ({BREAKER} consecutive failures) at {URL}; "
              f"this run exits 2 after saving what it did fetch", file=sys.stderr)
    prior.update(done)

    patches: dict[str, dict] = {}
    nmulti = 0
    for k, d in prior.items():
        if k not in rows or d["records"] == 0:  # not on board now / portal had no record: no claim
            continue
        two, multi = build_blocks(d["unpaid_years"], d["parcel_id"])
        raw = {TWO_YEAR_KEY: two}
        if multi:
            raw[MULTIYEAR_KEY] = multi
            nmulti += 1
        patches[k] = {"raw": raw}
    print(f"patches staged: {len(patches):,} (two_year_delinquent block on all; "
          f"multi_year qualifying: {nmulti:,}; two_year_plus: "
          f"{sum(p['raw'][TWO_YEAR_KEY]['is_two_year_plus'] for p in patches.values()):,})")
    if args.dry_run or not patches:
        return 2 if tripped else 0
    try:
        with board_lock(REPO, owner="backfill_york_tax", wait=3600, poll=10):
            print("patch_existing_rows:", patch_existing_rows(
                patches, {"backfill_york_tax": f"n={len(patches)}"}, docs_dir=docs))
    except BoardLockBusy as exc:
        print(f"{exc} -- refusing to write")
        return 1
    return 2 if tripped else 0


if __name__ == "__main__":
    raise SystemExit(main())
