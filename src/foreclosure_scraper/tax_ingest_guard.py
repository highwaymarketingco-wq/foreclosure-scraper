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
#: The types a tax_lien row carries while it is not a tax lead (models.ListingType). OWNER
#: DECISION 2026-12-22: a tax lead needs 2 or more COMPLETED delinquent years
#: (tax_calendar.TAX_LEAD_MIN_COMPLETED_YEARS; the NC/SC legal timeline is unconfirmed).
#: A row whose only unpaid bill is not late yet is "tax_bill_not_due"; a row with exactly one
#: completed late year is "tax_one_year_late", a watch list. Neither scores.
LABEL_TYPES = ("tax_bill_not_due", "tax_one_year_late")
MARK = "tax_label"            # raw[MARK] = {label, was_type, years_late, marked_at, rule}
RULE = "tax lead = 2+ completed delinquent years (owner decision 2026-12-22)"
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
    # a row already relabelled (LABEL_TYPES) is still a tax row: its bill is judged the same way,
    # so the scorer keeps giving a not-yet-due balance no credit after the type changes
    if _ltype(row) not in TAX_TYPES + LABEL_TYPES:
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


def _as_listing(row: Any):
    from .models import Listing
    return row if isinstance(row, Listing) else Listing.model_validate(row)


def label_for(row: Any, today: Optional[date] = None) -> Optional[tuple[str, Optional[int]]]:
    """(label type, completed late years) a tax_lien or tax_sale row should carry instead of its
    own type, or None when it should be (or go back to) its own type (raw[MARK].was_type). One definition for intake and for
    scripts/tax_label_sync.py: the scorer's own reading of the row (distress_score._collect), so
    a row is labelled exactly when the scorer gives its tax claim no credit for that reason.

    Never labelled: another agency's lien (other_lien_listing), a row whose
    year count is unknown, a row with a sale still ahead, and a row the county check found
    paid or not owed (that row needs its verdict read, not a watch-list label)."""
    from . import distress_score as _ds
    from .verification.core import records_of
    li = _as_listing(row)
    cur = li.listing_type.value if hasattr(li.listing_type, "value") else str(li.listing_type or "")
    raw = li.raw if isinstance(li.raw, dict) else {}
    if cur in LABEL_TYPES:
        mark = raw.get(MARK) if isinstance(raw.get(MARK), dict) else {}
        was = str(mark.get("was_type") or "tax_lien")
        li = li.model_copy(update={"listing_type": type(li.listing_type)(was)})
    elif cur not in TAX_TYPES:
        return None
    else:
        was = cur
    paid = any(isinstance(r, dict) and r.get("signal") == "tax_lien" and r.get("verdict") in ("stale", "refuted")
               for r in records_of(raw))
    if _ds.tax_record_is_foreign(li):
        return (cur, None) if cur in LABEL_TYPES else None    # a stranger's record: label neither way
    standing = _ds.tax_years_standing(li, today)
    if not standing or standing[0] not in _ds.TAX_LABELS:
        return None
    label = _ds.TAX_LABELS[standing[0]]
    if standing[0] == "one_year_late":
        # SCOPE GUARD (docs/DPA_LEAD_RULES.md 1.2): the year rule gates only a plain tax balance.
        # A row whose owner field names a death or an estate is a title lead: never relabelled.
        from .signal_freshness import owner_names_a_death
        if owner_names_a_death(li.owner_name):
            return None
    if paid:
        # found paid or not owed: not newly labelled (the row needs its verdict read), but a row
        # already labelled is not flipped back by the verdict arriving
        return (label, standing[1]) if cur == label else None
    col = _ds._collect(li, None, today or date.today())
    if any(n in ("tax_lien", "tax_sale", "tax_lien_chronic") for n, _c, _w, _e in col.signals):
        return None                      # the scorer still credits the claim (a sale ahead)
    return _ds.TAX_LABELS[standing[0]], standing[1]


def mark_block(label: str, was_type: str, years: Optional[int], today: Optional[date] = None) -> dict:
    return {"label": label, "was_type": was_type, "years_late": years,
            "marked_at": (today or date.today()).isoformat(), "rule": RULE}


def _relabel_in_place(row: Any, label: str, years: Optional[int], today: Optional[date]) -> None:
    from .models import Listing, ListingType
    if isinstance(row, Listing):
        was = row.listing_type.value if hasattr(row.listing_type, "value") else str(row.listing_type)
        if not isinstance(row.raw, dict):
            row.raw = {}
        row.raw[MARK] = mark_block(label, was, years, today)
        row.listing_type = ListingType(label)
    else:
        was = str(row.get("listing_type"))
        row.setdefault("raw", {})
        if not isinstance(row["raw"], dict):
            row["raw"] = {}
        row["raw"][MARK] = mark_block(label, was, years, today)
        row["listing_type"] = label


def first_late_day(row: Any) -> Optional[date]:
    """The first day this row's newest unpaid bill is late (None when it names no year)."""
    years = unpaid_years(row)
    return _cal.delinquent_after(max(years), _get(row, "state"), _get(row, "county")) if years else None


def enabled() -> bool:
    return os.environ.get("TAX_INGEST_GUARD", "1").strip().lower() not in ("0", "false", "no")


def withhold(rows: Iterable[Any], today: Optional[date] = None, where: str = "") -> tuple[list, dict]:
    """(rows kept, {"withheld": {source: n}, "no_year": {source: n}, "one_year": {source: n},
    "unenumerated_sources": {source: n}}).
    Logs when anything is withheld. A row that cannot be judged (any error) is kept.

    A kept row with exactly one completed late year is retyped tax_one_year_late in place
    (label_for): its record is added, as a watch-list row that does not score.

    GUARD (2026-12-22, owner decision): a source that lists 2+ unpaid years on some row has
    demonstrated it enumerates every year, the same evidence distress_score.YEAR_ENUMERATING_
    SOURCES is hand-built from -- but until that source is actually added there, its OWN
    one-year rows silently read as years_unknown instead of tax_one_year_late, with nothing in
    the apply output to say so (found live this way for a brand-new source, 2026-12-22: no
    tax_ingest_guard.one_year_late line at all, easy to mistake for "no one-year rows exist").
    unenumerated_sources makes that visible every run, not just when someone happens to
    hand-check a sample."""
    rows = list(rows)
    if not enabled():
        return rows, {"withheld": {}, "no_year": {}, "enabled": False}
    from . import distress_score as _ds
    kept, held, no_year, one_year, unenumerated = [], Counter(), Counter(), Counter(), Counter()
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
        elif v == "late":
            src = str(_get(r, "source") or "")
            try:
                if src and src not in _ds.YEAR_ENUMERATING_SOURCES and len(unpaid_years(r)) >= 2:
                    unenumerated[src] += 1
            except Exception:  # noqa: BLE001 - the guard below still runs on a row this errors on
                pass
            try:
                lab = label_for(r, today)
                if lab and lab[0] == "tax_one_year_late":
                    _relabel_in_place(r, lab[0], lab[1], today)
                    one_year[str(_get(r, "source") or "")] += 1
            except Exception:  # noqa: BLE001 - a row the labeller cannot read is added as it is
                pass
        kept.append(r)
    if held:
        log.warning("tax_ingest_guard.withheld", where=where, rows=sum(held.values()),
                    by_source=dict(held.most_common(20)),
                    note="current-cycle bill before its due date: not a delinquency yet")
    if one_year:
        log.info("tax_ingest_guard.one_year_late", where=where, rows=sum(one_year.values()),
                 by_source=dict(one_year.most_common(20)),
                 note="one completed late year: added as a watch-list row, not a tax lead")
    if unenumerated:
        log.warning("tax_ingest_guard.unenumerated_multiyear_source", where=where,
                    rows=sum(unenumerated.values()), by_source=dict(unenumerated.most_common(20)),
                    note="this source lists 2+ unpaid years on some row but is not in "
                         "distress_score.YEAR_ENUMERATING_SOURCES -- its one-year rows read as "
                         "years_unknown, not tax_one_year_late, until that is an owner decision")
    return kept, {"withheld": dict(held), "no_year": dict(no_year), "one_year": dict(one_year),
                  "unenumerated_sources": dict(unenumerated)}
