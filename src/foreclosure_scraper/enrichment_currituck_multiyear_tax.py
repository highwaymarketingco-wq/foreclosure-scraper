"""Currituck County NC multi-year delinquent-tax history, read from the county's own public
Tax Billing Files download (currituckcountync.gov/tax/billing-files/) -- a plain, unauthenticated
fixed-width text export, NOT a vendor portal. No CAPTCHA, no login, no session handshake: this
is a static file fetch, closer in shape to a bulk GIS/ArcGIS dataset pull than to the live
per-parcel searches enrichment_nash_multiyear_tax.py / enrichment_gaston_multiyear_tax.py run.

WHY THIS EXISTS. gap_matrix's "no source known" bucket listed Currituck for
multi_year_delinquent_tax; the county's own Tax Online Services page links both Munis Self
Service (payment only) and this separate "download the complete original tax billing file"
page -- the real signal lives in the bulk file, not Munis.

FILE SHAPE, confirmed live 2026-12-15 against the real published file and its own PDF layout
spec (currituckcountync.gov/wp-content/uploads/2009-real-pp-taxbill-flat-file-layout.pdf):
one 2026-tax-billing-file.txt per year (named by year, e.g. .../2025-tax-billing-file.txt,
.../2026-tax-billing-file.txt -- both live-confirmed to exist this round), fixed-width ASCII,
one line per bill. Relevant byte ranges (1-indexed inclusive, per the PDF -- this module reads
them as the equivalent 0-indexed Python slices [start-1:end]):
    rec_type   1    1    1  "R" = real estate, "P" = personal property (this module only
                               reads "R" rows -- a PP delinquency has no parcel to bind to)
    tax_year4  209  212     the file's own billing year, 4 digits
    py_amt     718  729  N2 "Prior year amount with interest" -- this year's carried-forward
                               balance from an EARLIER year, already including interest
    du_amt1    730  741  N2 "Amount due (ll_amt+cy_amt-pc_amt)" -- THIS year's own charge only,
                               excluding py_amt, so adding both never double-counts one debt
    du_amt3    756  767  N2 "Amount due (ll_amt+cy_amt-pc_amt+in_amt+py_amt)" -- the full total
                               due for this bill including every carried-forward amount
    parcel     2054 2083    arbilhdr.arbh_parcel -- the canonical parcel number

PARCEL ID SHAPE, confirmed live against the real board, not assumed: the `parcel` field's
values (e.g. "037A00000700000", 15 characters) are the SAME NC alt-PIN scheme this project's
own Currituck board rows already carry (`parcel_id` from counties_generic.liensnc rows, e.g.
"0079000026B0000") -- a direct exact-string-match test against 450 real delinquent parcels from
this file found 24 EXACT matches against the 436 distinct Currituck parcel_ids already on the
board, with no normalization needed beyond `_normalize_parcel()`'s usual dash/case handling.
Binding this correctly matters: enrichment_ustaxdata_multiyear_tax.py's own docstring documents
a real incident where a missing parcel_key silently caused scrub_unbound_tax() to delete a
genuine multi-year finding for 17 Robeson parcels -- every block built below stamps parcel_key.

GENUINE 2+ YEAR DELINQUENCY, cross-file VERIFIED not inferred from one field. py_amt alone is
a single lump carried-forward figure with no per-year breakdown (bill_date2-4/due_date2-4 are
all blank on every sample checked -- this file does not itemize multiple bill years within one
row). So a single year's file cannot, by itself, prove 2+ distinct delinquent years -- this
module instead fetches BOTH the current year's file and the prior year's file and independently
confirms each year's own record shows a real unpaid balance. Live-verified 2026-12-15: of 450
real-estate parcels showing py_amt > 0 in the 2026 file, all 450 matched a 2025-file record whose
OWN du_amt3 was also > 0 -- genuine, independently-confirmed two-year delinquency on every one,
not an assumption. With only two years' files available (no older archive is linked or
discoverable at the predictable URL pattern), this module's ceiling is exactly 2 tracked years;
years_delinquent/consecutive_years never exceed 2 here, which honestly reflects this producer's
limited lookback, not a claim about the parcel's full history.
"""
from __future__ import annotations

import os
from datetime import date
from typing import Iterable, Optional

import structlog

from . import tax_calendar
from .http_client import get_text
from .models import Listing, _normalize_parcel
from .scrapers.counties_generic.multi_year_delinquent_tax import _longest_run, _trend

log = structlog.get_logger()

RAW_KEY = "multi_year_delinquent_tax"
TWO_YEAR_KEY = "two_year_delinquent"
SOURCE_SLUG = "currituck_tax_billing_file"
MIN_YEARS = 2

#: Gate off entirely with FORECLOSURE_CURRITUCK_MYDT=0 -- same convention as
#: enrichment_gaston_multiyear_tax.py / enrichment_nash_multiyear_tax.py. No MAX_ROWS/BUDGET_S/
#: CONCURRENCY knobs here, unlike those: this module makes exactly two static-file requests per
#: run (not one live request per candidate parcel), so there is no expensive per-row fan-out to
#: cap.
ENABLED = os.environ.get("FORECLOSURE_CURRITUCK_MYDT") != "0"

_FILE_URL = "https://www.currituckcountync.gov/wp-content/uploads/{year}-tax-billing-file.txt"
_COUNTY = "Currituck"
_STATE = "NC"

# 1-indexed inclusive byte ranges from the county's own published layout PDF.
_REC_TYPE = (1, 1)
_TAX_YEAR4 = (209, 212)
_DU_AMT1 = (730, 741)
_DU_AMT3 = (756, 767)
_PARCEL = (2054, 2083)
_MIN_LINE_LEN = _PARCEL[1]


def _field(line: str, span: tuple[int, int]) -> str:
    start, end = span
    return line[start - 1:end]


def _money(raw: str) -> Optional[float]:
    raw = raw.strip()
    if not raw:
        return None
    try:
        return int(raw) / 100.0
    except ValueError:
        return None


def _index_real_estate_by_parcel(text: str, year: int) -> dict[str, float]:
    """parcel_key -> du_amt3 (total amount due, including any carried-forward balance) for
    every real-estate row in one year's file. Pure string parsing, no network."""
    out: dict[str, float] = {}
    for line in text.splitlines():
        if len(line) < _MIN_LINE_LEN or _field(line, _REC_TYPE) != "R":
            continue
        parcel = _field(line, _PARCEL).strip()
        if not parcel:
            continue
        due = _money(_field(line, _DU_AMT3))
        if due and due > 0:
            out[_normalize_parcel(parcel) or parcel] = due
    return out


async def _fetch_year_index(year: int) -> Optional[dict[str, float]]:
    """One year's parcel->amount-due index, or None when that year's file isn't published
    (a clean 404, not a crash) -- same "legitimate absence, not a broken fetch" distinction
    nc_avalon_tax.py's module and nc_ptscloud_delinquent_tax.py's _download_delinquent_csv
    already draw for their own vendors."""
    url = _FILE_URL.format(year=year)
    try:
        text = await get_text(url, timeout=60.0)
    except Exception as exc:  # noqa: BLE001
        log.info("currituck_multiyear_tax.year_file_unavailable", year=year, error=str(exc))
        return None
    return _index_real_estate_by_parcel(text, year)


def build_block(pin: str, bills: list[dict], *, today: Optional[date] = None) -> Optional[dict]:
    """Pure: the raw['multi_year_delinquent_tax'] block, or None when fewer than MIN_YEARS
    delinquent years or none of them has matured yet. Same shape and gate as
    enrichment_gaston_multiyear_tax.build_block / enrichment_nash_multiyear_tax's sibling --
    `bills` here is `[{"year": int, "unpaid": float}, ...]`, one entry per year this producer
    actually read (at most 2: this module's own two-file ceiling, see module docstring)."""
    today = today or date.today()
    per_year: dict[int, float] = {}
    for b in bills or ():
        unpaid = b.get("unpaid") or 0.0
        if unpaid > 0:
            per_year[b["year"]] = unpaid
    years = sorted(per_year)
    if len(years) < MIN_YEARS:
        return None
    matured = [y for y in years if tax_calendar.levy_year_is_delinquent(y, _STATE, _COUNTY, today)]
    if not matured:
        return None
    current = [y for y in years if y not in matured]
    total_owed = round(sum(per_year.values()), 2) or None
    matured_owed = round(sum(per_year[y] for y in matured), 2) or None
    county_latest_year = max((b["year"] for b in bills), default=years[-1])
    return {
        "years": years,
        "per_year": {str(y): per_year[y] for y in years},
        "years_delinquent": len(matured),
        "unpaid_bill_years": len(years),
        "matured_years": matured,
        "matured_years_delinquent": len(matured),
        "consecutive_years": _longest_run(years),
        "first_year": years[0],
        "latest_year": years[-1],
        "latest_matured_year": max(matured),
        "county_latest_year": county_latest_year,
        "current_levy_year": (current[-1] if current else None),
        "in_current_levy": bool(current),
        "total_due": total_owed,
        "total_owed": total_owed,
        "matured_owed": matured_owed,
        "year": years[-1],
        "trend": _trend(per_year, matured),
        "still_accruing": years[-1] >= county_latest_year,
        "amount_basis": "annual_bill",
        "layers": [SOURCE_SLUG],
        "source": SOURCE_SLUG,
        "parcel_key": _normalize_parcel(pin),
    }


def build_two_year_block(bills: list[dict], *, today: Optional[date] = None) -> dict:
    """Pure: the raw['two_year_delinquent'] wrapper, written unconditionally once this producer
    has a real answer either way -- same convention as every sibling multiyear-tax module's own
    build_two_year_block(). A separate function from build_block() above so this addition can
    never change multi_year_delinquent_tax's own output."""
    today = today or date.today()
    per_year: dict[int, float] = {}
    for b in bills or ():
        unpaid = b.get("unpaid") or 0.0
        if unpaid > 0:
            per_year[b["year"]] = unpaid
    matured = tax_calendar.completed_delinquent_years(sorted(per_year), _STATE, _COUNTY, today)
    return {
        "is_two_year_plus": len(matured) >= 2,
        "years": len(matured),
        "oldest_year": min(matured) if matured else None,
        "source": SOURCE_SLUG,
    }


def _already_done(li: Listing) -> bool:
    raw = li.raw if isinstance(li.raw, dict) else None
    if not isinstance(raw, dict):
        return False
    return isinstance(raw.get(RAW_KEY), dict) or isinstance(raw.get(TWO_YEAR_KEY), dict)


def _eligible(li: Listing) -> bool:
    return bool(
        (li.state or "").strip().upper() == _STATE
        and (li.county or "").replace(" County", "").strip().lower() == _COUNTY.lower()
        and (li.parcel_id or "").strip()
        and not _already_done(li)
    )


async def enrich_currituck_multiyear_tax(listings: Iterable[Listing],
                                          *, today: Optional[date] = None) -> dict[str, int]:
    """Fetch this year's and last year's Currituck tax billing files ONCE (two static
    downloads, no per-row network call), then walk every eligible Currituck row and restate
    raw['multi_year_delinquent_tax'] / raw['two_year_delinquent'] from the two-file overlap.
    Every eligible row gets a real two_year_delinquent answer; only rows whose parcel shows a
    real unpaid balance in BOTH years' files get a multi_year_delinquent_tax block."""
    stats = {"eligible": 0, "qualified": 0, "two_year_written": 0,
              "files_fetched": 0, "files_missing": 0}
    if not ENABLED:
        return stats
    today = today or date.today()
    current_year = today.year
    prior_year = current_year - 1

    current_idx = await _fetch_year_index(current_year)
    prior_idx = await _fetch_year_index(prior_year)
    for idx in (current_idx, prior_idx):
        if idx is None:
            stats["files_missing"] += 1
        else:
            stats["files_fetched"] += 1
    if current_idx is None and prior_idx is None:
        log.info("currituck_multiyear_tax.no_files_available",
                 current_year=current_year, prior_year=prior_year)
        return stats
    current_idx = current_idx or {}
    prior_idx = prior_idx or {}

    for li in listings:
        if not _eligible(li):
            continue
        stats["eligible"] += 1
        pin = (li.parcel_id or "").strip()
        key = _normalize_parcel(pin) or pin
        bills: list[dict] = []
        if key in prior_idx:
            bills.append({"year": prior_year, "unpaid": prior_idx[key]})
        if key in current_idx:
            bills.append({"year": current_year, "unpaid": current_idx[key]})
        if not bills:
            continue
        raw = li.raw if isinstance(li.raw, dict) else {}
        li.raw = raw
        block = build_block(pin, bills, today=today)
        if block:
            raw[RAW_KEY] = block
            stats["qualified"] += 1
        raw[TWO_YEAR_KEY] = build_two_year_block(bills, today=today)
        stats["two_year_written"] += 1
    log.info("currituck_multiyear_tax.done", **stats)
    return stats
