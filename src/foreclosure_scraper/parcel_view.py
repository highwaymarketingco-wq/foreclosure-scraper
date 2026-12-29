"""One row per parcel in the lead view (DPA rules 6.4 gate: "one row per parcel, joined on
parcel ID", per-year delinquent lines kept as a list). Burndown item R19.

Nothing is merged or deleted: the board keeps every row. The publish path stamps two derived
keys on rows that share a parcel, and docs/dashboard.js shows one of them per parcel with the
others listed under it:

  raw['parcel_group']      "ST|county|parcel[|unit:x]", only when 2+ published rows carry it
  raw['parcel_tax_lines']  [{"year", "amount" or None, "source"}] this row's own unpaid years;
                           "current": True marks a Wildfire live amount_due, which the
                           dashboard shows over another row's older figure for that year

A parcel id is not trusted as a grouping key when placeholder_twins.parcel_key() rejects it
(short, repeated character, document-number pattern), when a geocoder fallback point attached
it, or when its rows carry two or more different real house numbers (a master-tract or wrongly
joined id). Units of one parcel stay separate rows.
"""
from __future__ import annotations

from typing import Any, Iterable, Optional

# placeholder_twins imports web_artifact, which imports this module: import it on first use
from .enrichment_tax_owed import ptscloud_levy_year
from .models import _UNIT_RE
from .tax_ingest_guard import unpaid_years

GROUP_KEY = "parcel_group"
LINES_KEY = "parcel_tax_lines"


def key_for(state: Any, county: Any, parcel_id: Any, street: Any = None,
            raw: Any = None) -> Optional[str]:
    """The grouping key of one row, or None when its parcel id cannot be trusted."""
    from .placeholder_twins import fallback_point_parcel, parcel_key

    county = str(county or "").strip()
    if county.lower().endswith(" county"):
        county = county[:-7]
    key = parcel_key(state, county, parcel_id)
    if key is None or fallback_point_parcel(raw):
        return None
    unit = _UNIT_RE.search(street.strip()) if isinstance(street, str) else None
    return f"{key}|unit:{unit.group(1).lower()}" if unit else key


def rec_key(rec: dict) -> Optional[str]:
    return key_for(rec.get("state"), rec.get("county"), rec.get("parcel_id"),
                   rec.get("street_address"), rec.get("raw"))


def groupable_keys(pairs: Iterable[tuple[Optional[str], Any]]) -> frozenset:
    """From (key_for(), street_address) of every row: the keys 2+ rows share and whose rows do
    not carry two different real house numbers."""
    from .placeholder_twins import real_house_no

    count: dict[str, int] = {}
    numbers: dict[str, set] = {}
    for key, street in pairs:
        if key is None:
            continue
        count[key] = count.get(key, 0) + 1
        hn = real_house_no(street)
        if hn:
            numbers.setdefault(key, set()).add(hn)
    return frozenset(k for k, n in count.items() if n > 1 and len(numbers.get(k, ())) < 2)


def _money(v: Any) -> Optional[float]:
    try:
        f = float(str(v).replace(",", "").replace("$", ""))
    except (TypeError, ValueError):
        return None
    return round(f, 2) if f > 0 else None


def _year(v: Any) -> Optional[int]:
    try:
        y = int(str(v).strip()[:4])
    except (TypeError, ValueError):
        return None
    return y if 1980 <= y <= 2100 else None


#: the county's live bill roll: what is due today
_WILDFIRE_BLOCKS = ("rutherford_wildfire", "avalon_wildfire")
#: (block, list key, year of a bill, amount key, drop a repeated bill). Union's list carries no
#: bill number, so two equal entries are two bills and both count.
_BILL_BLOCKS = (
    *((b, "years_detail", "year", "amount_due", True) for b in _WILDFIRE_BLOCKS),
    ("nc_its_public_tax", "bills", "year", "balance", True),
    ("nc_columbus_tax", "by_year", "tax_year", "amount_due", True),
    ("greenville_tax_history", "bills", "year", "owed", True),
    ("greenwood_corebtpay_delinquent_tax", "bills", "year", "amount", True),
    ("union_delinquent_tax", "by_year", "tax_year", "total_due", False),
    ("nc_ptscloud_delinquent_tax", "by_year", ptscloud_levy_year, "total_due", True),
)


def _bill_amounts(raw: dict, only: Optional[tuple] = None) -> dict[int, float]:
    """Per-year balances from the blocks that list them bill by bill. The first block that
    speaks for a year wins (two reads of one bill are never added together), Wildfire first.
    `only` limits the read to those blocks."""
    out: dict[int, float] = {}
    for block, rows_key, year_key, amount_key, dedupe in _BILL_BLOCKS:
        if only is not None and block not in only:
            continue
        blk = raw.get(block)
        if not isinstance(blk, dict) or not isinstance(blk.get(rows_key), list):
            continue
        sums: dict[int, float] = {}
        seen = set()
        for bill in blk[rows_key]:
            if not isinstance(bill, dict) or str(bill.get("status") or "").lower() == "paid":
                continue
            y = _year(year_key(bill) if callable(year_key) else bill.get(year_key))
            amt = _money(bill.get(amount_key))
            # the Greenwood roll repeats one bill many times
            ident = (y, amt, bill.get("account") or bill.get("receipt") or bill.get("bill")
                     or bill.get("bill_number"))
            if y is None or amt is None or (dedupe and ident in seen):
                continue
            seen.add(ident)
            sums[y] = round(sums.get(y, 0.0) + amt, 2)
        for y, amt in sums.items():
            out.setdefault(y, amt)
    return out


def tax_lines(rec: dict) -> list[dict]:
    """This row's unpaid levy years (tax_ingest_guard.unpaid_years), with the balance of a year
    only where a source states that year's own balance."""
    raw = rec.get("raw")
    if not isinstance(raw, dict):
        return []
    years = unpaid_years(rec)
    if not years:
        return []
    amounts = _bill_amounts(raw)
    # other sources carry an older copy of the wildfire block: only the live source is current
    current = (_bill_amounts(raw, only=_WILDFIRE_BLOCKS)
               if "wildfire" in str(rec.get("source") or "") else {})
    owed = raw.get("tax_owed")
    # a single-year balance only: a multi-year total is not one year's line
    if len(years) == 1 and isinstance(owed, dict) and _year(owed.get("year")) == years[0]:
        amt = _money(owed.get("balance"))
        if amt is not None:
            amounts.setdefault(years[0], amt)
    source = str(rec.get("source") or "")
    return [{"year": y, "amount": amounts.get(y), "source": source,
             **({"current": True} if y in current else {})} for y in years]


def stamp(rec: dict, groupable: frozenset) -> None:
    """Set (or clear) the two derived keys on a published row dict."""
    raw = rec.get("raw")
    if not isinstance(raw, dict):
        return
    key = rec_key(rec)
    if key is not None and key in groupable:
        raw[GROUP_KEY] = key
        lines = tax_lines(rec)
        if lines:
            raw[LINES_KEY] = lines
        else:
            raw.pop(LINES_KEY, None)
    else:
        raw.pop(GROUP_KEY, None)
        raw.pop(LINES_KEY, None)
