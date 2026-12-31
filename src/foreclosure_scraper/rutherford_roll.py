"""Rutherford tax figures follow the county's complete unpaid real-estate roll.

The TR-452 export is a one-year levy as of 2026-01-31: later payments never reach it and earlier
unpaid years are not on it. The county's own unpaid-bill search, read in full (every year), says
both. scripts/fix_rutherford_and_hot_rows.py writes its answer to raw['rutherford_roll']:

    {"read": "YYYY-MM-DD", "account": <county account or None>, "accounts": [...],
     "by_year": {"2025": 56.89, ...}}            # empty by_year = no unpaid bill

apply() makes the row agree with that marker. enrich_tax_owed calls reassert(), so a re-read of
the old TR-452 file cannot put a paid debt back. A rutherford_wildfire block with no data_as_of is
a fresh county search by the scraper: it is newer than the marker, which then stands aside.
"""
from __future__ import annotations

from typing import Any

from .enrichment_amount_owed import _COURT_OR_LIEN_TYPES, _tax_owed_promotion, tax_bill_copy

KEY = "rutherford_roll"
SOURCES = frozenset({"counties_nc.rutherford_tax", "counties_nc.rutherford_wildfire_tax",
                     "counties_nc.nc_heir_estate_parcels"})
_DERIVED = ("tax_owed", "tax_aging_surfaced", "two_year_delinquent", "tax_county_check")


def marker(raw: Any) -> dict | None:
    m = raw.get(KEY) if isinstance(raw, dict) else None
    return m if isinstance(m, dict) and m.get("read") else None


def _searched_again(raw: dict) -> bool:
    b = raw.get("rutherford_wildfire")
    return isinstance(b, dict) and not b.get("data_as_of")


def says_nothing_unpaid(raw: Any) -> bool:
    m = marker(raw)
    return bool(m) and not m.get("by_year") and not _searched_again(raw)


def applies_to(source: str) -> bool:
    return str(source or "") in SOURCES


def covers(source: str, raw: Any) -> bool:
    """A Rutherford roll row, or a row whose merged copy of a roll bill was checked (marker
    "merged", scripts/fix_judgment_tax_copies.py)."""
    m = marker(raw)
    return applies_to(source) or bool(m and m.get("merged"))


def apply(row: dict) -> None:
    """Make one row dict agree with its marker. Idempotent."""
    raw = row.get("raw")
    m = marker(raw)
    if not m or not covers(row.get("source"), raw):
        return
    merged = bool(m.get("merged"))       # another record's row: never leave a judgment amount
    lt = str(row.get("listing_type") or "")
    court = lt in _COURT_OR_LIEN_TYPES and str(row.get("source")) == "counties_nc.nc_heir_estate_parcels"
    promoted = isinstance(raw.get("amount_owed"), dict) \
        and raw["amount_owed"].get("source") in ("tax_owed", "judgment")
    # on another record's row a judgment that is not the bill is a court's own: keep it
    ao = raw.get("amount_owed") if isinstance(raw.get("amount_owed"), dict) else {}
    real_amount = bool(merged and ao.get("source") == "judgment" and not tax_bill_copy(raw, ao.get("value")))
    real_judgment = bool(merged and row.get("judgment_amount") and not tax_bill_copy(raw, row["judgment_amount"]))
    promoted = promoted and not real_amount
    by_year = {str(y): round(float(v), 2) for y, v in (m.get("by_year") or {}).items()}
    raw.pop("rutherford_tax", None)
    for k in _DERIVED:
        raw.pop(k, None)
    if promoted and not court:
        raw.pop("amount_owed", None)
    if not by_year:
        raw.pop("rutherford_wildfire", None)
        if not court and not real_judgment:
            row["judgment_amount"] = None
        return
    total = round(sum(by_year.values()), 2)
    years = sorted((int(y) for y in by_year), reverse=True)
    block = raw.get("rutherford_wildfire") if isinstance(raw.get("rutherford_wildfire"), dict) else {}
    block = {k: v for k, v in block.items() if k not in ("years_detail", "bill_numbers", "bill_count")}
    pid = str(row.get("parcel_id") or "")
    if len(pid) == 10 and pid.isdigit():
        block["pin"] = pid                  # tax_binding ties the block to the row by it
    block.update(parcel=m.get("account"), amount_owed=total, tax_years=years, amount_by_year=by_year,
                 oldest_delinquent_year=years[-1], data_as_of=m["read"])
    raw["rutherford_wildfire"] = block
    raw["tax_owed"] = {
        "balance": total, "kind": "delinquent_tax", "source": row.get("source"), "year": years[0],
        "basis": "own_record", "parcel": row.get("parcel_id"), "years_delinquent": len(years),
        "delinquent_years": years, "unpaid_bill_years": len(years), "not_yet_late_years": [],
        "years_basis": "year_list", "balance_basis": "county_unpaid_roll"}
    if court:
        return
    owed = _tax_owed_promotion(dict(raw, amount_owed=None), row)
    if owed and not real_amount:
        raw["amount_owed"] = owed
    if not merged:
        row["judgment_amount"] = total
    elif not real_judgment:
        row["judgment_amount"] = None


def reassert(li: Any) -> None:
    """apply() on a Listing."""
    raw = li.raw if isinstance(getattr(li, "raw", None), dict) else None
    if not marker(raw) or not covers(li.source, raw) or _searched_again(raw):
        return
    lt = getattr(li.listing_type, "value", li.listing_type)
    row = {"raw": raw, "source": li.source, "listing_type": lt, "parcel_id": li.parcel_id,
           "judgment_amount": li.judgment_amount}
    apply(row)
    li.judgment_amount = row["judgment_amount"]
