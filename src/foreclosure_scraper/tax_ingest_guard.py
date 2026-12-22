"""Ingest guard: a tax row whose only unpaid bill is the current one, before its due date, is
not a delinquency and is not let onto the board as one.

WHY (2026-12-22). Two sources put 261,598 rows on the board typed tax_lien that were this
year's bills, not yet due: the Greenville unpaid-tax ArcGIS layer (filter "tax owed and no paid
date") and the Greenwood corebtpay roll (every "Unpaid" bill, read in December). South Carolina
bills go out in October and are due January 15; North Carolina's are payable at par through
January 5. Between the bill going out and that date, "unpaid" is not "late". Live checks of a
random 400 Greenville rows found 0 delinquent; of a random 100 Greenwood rows, 2.

THE RULE, in one place. The due dates are tax_calendar's (STATE_RULES / COUNTY_RULES, one
table, tested in tests/test_tax_calendar.py). A row is withheld when ALL of these hold:
  * it is typed tax_lien or tax_sale by a property-tax source (an IRS, state or lien-agent row
    is not a county bill: _tax_common.other_lien_listing);
  * the row names at least one unpaid levy year (enrichment_tax_owed.unpaid_levy_years, the
    row's tax_owed.year, or the billing year a source carries in its account number);
  * none of those years is late yet on `today`.
A row that names no year is NOT withheld (unknown is not "current"), and is counted so a
source that never states a year is visible.

WHERE IT RUNS. main.run()'s filter chain (every pipeline scraper) and
web_artifact.append_new_rows() (every standalone script that adds rows). Both log the counts
by source. TAX_INGEST_GUARD=0 turns it off.

The rows come back by themselves: the day after the due date the same source's still-unpaid
bill is late, the rule no longer matches, and the row is ingested as a real delinquency.
"""
from __future__ import annotations

import os
from collections import Counter
from datetime import date
from typing import Any, Iterable, Optional

import structlog

from . import tax_calendar as _cal

log = structlog.get_logger()

TAX_TYPES = ("tax_lien", "tax_sale")
#: sources whose bill's levy year is the leading four digits of an account number:
#: source-slug fragment -> (raw block, field). Evidence for each beside its entry.
ACCOUNT_YEAR_FIELDS = {
    # ACCTNO "202600028178377001" = 2026 cycle; live-confirmed 2026-12-21 (arcgis_distress_layers
    # greenville note) and on 400 sampled rows 2026-12-22 (399 start 2026, 1 starts 2025).
    "greenville_unpaid_tax_parcels": ("arcgis_distress", "ACCTNO"),
}


def _get(row: Any, name: str):
    return row.get(name) if isinstance(row, dict) else getattr(row, name, None)


def _ltype(row: Any) -> str:
    v = _get(row, "listing_type")
    return str(getattr(v, "value", v) or "")


def unpaid_years(row: Any) -> list[int]:
    """Every unpaid levy year this row names, oldest first; [] when it names none."""
    from .enrichment_tax_owed import unpaid_levy_years
    raw = _get(row, "raw")
    raw = raw if isinstance(raw, dict) else {}
    years = set(unpaid_levy_years(raw))
    owed = raw.get("tax_owed")
    if isinstance(owed, dict):
        y = _cal.levy_year(owed.get("year"))
        if y is not None:
            years.add(y)
    src = str(_get(row, "source") or "")
    for frag, (block, field) in ACCOUNT_YEAR_FIELDS.items():
        if frag in src and isinstance(raw.get(block), dict):
            y = _cal.levy_year(raw[block].get(field))
            if y is not None:
                years.add(y)
    return sorted(years)


def verdict(row: Any, today: Optional[date] = None) -> str:
    """'not_tax' | 'other_lien' | 'no_year' | 'late' | 'not_yet_due'. Only 'not_yet_due' is withheld."""
    if _ltype(row) not in TAX_TYPES:
        return "not_tax"
    from .verification.verifiers._tax_common import other_lien_listing
    if other_lien_listing(row):
        return "other_lien"
    years = unpaid_years(row)
    if not years:
        return "no_year"
    st, co = _get(row, "state"), _get(row, "county")
    if _cal.completed_delinquent_years(years, st, co, today):
        return "late"
    return "not_yet_due"


def first_late_day(row: Any) -> Optional[date]:
    """The first day this row's newest unpaid bill is late (None when it names no year)."""
    years = unpaid_years(row)
    return _cal.delinquent_after(max(years), _get(row, "state"), _get(row, "county")) if years else None


def enabled() -> bool:
    return os.environ.get("TAX_INGEST_GUARD", "1").strip().lower() not in ("0", "false", "no")


def withhold(rows: Iterable[Any], today: Optional[date] = None, where: str = "") -> tuple[list, dict]:
    """(rows kept, {"withheld": {source: n}, "no_year": {source: n}}). Logs when anything is
    withheld. A row that cannot be judged (any error) is kept."""
    rows = list(rows)
    if not enabled():
        return rows, {"withheld": {}, "no_year": {}, "enabled": False}
    kept, held, no_year = [], Counter(), Counter()
    for r in rows:
        try:
            v = verdict(r, today)
        except Exception:  # noqa: BLE001 - a guard never drops a row it cannot read
            v = "error"
        if v == "not_yet_due":
            held[str(_get(r, "source") or "")] += 1
            continue
        if v == "no_year":
            no_year[str(_get(r, "source") or "")] += 1
        kept.append(r)
    if held:
        log.warning("tax_ingest_guard.withheld", where=where, rows=sum(held.values()),
                    by_source=dict(held.most_common(20)),
                    note="current-cycle bill before its due date: not a delinquency yet")
    return kept, {"withheld": dict(held), "no_year": dict(no_year)}
