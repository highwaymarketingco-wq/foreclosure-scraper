"""South Carolina tax-lead stage classification. Pure: no I/O, no clock unless `today` is
left out.

THE RULE (owner decision 2026-12-22, docs/DPA_LEAD_RULES.md section 1.0): "South Carolina
tax leads use stages, not years. Not due (before 16 Jan) / penalty (16 Jan to 16 Mar) / in
execution (17 Mar to the county's sale date) / sold, in redemption (sale date + 12 months)
/ held by the Forfeited Land Commission. The 2+ completed years rule applies to North
Carolina only." ``tax_calendar.completed_delinquent_years()`` is the NC-only rule; this
module is the SC-only replacement -- never call the NC rule on an SC tax row.

STATUTORY DATES (docs/law/SC_LAW_REFERENCE.md)
  Due              30 Sep Y to 15 Jan Y+1                      (S.C. Code 12-45-70)
  3% penalty       16 Jan Y+1                                   (12-45-180(A)(1))
  10% penalty      2 Feb Y+1 (cumulative)                       (12-45-180(A)(2))
  15% penalty /    17 Mar Y+1 (cumulative) -- the county may now
  execution        issue execution and advertise for sale        (12-45-180(A)(3))
  Sale             the county's own auction date. Usually Oct-Dec of Y+1, but it is never
                   derivable from the tax year alone -- it must come from the county's own
                   sale notice, roll or a proxy field a reader has independently confirmed
                   (see avalon sc shape below).
  Redemption       sale date + 12 months                        (12-51-90)
  FLC              the Forfeited Land Commission is the buyer of record when nobody
                   outbids its opening bid at sale. An FLC-bought parcel is STILL subject
                   to the same 12-month redemption window, so ``flc_held`` is reported
                   alongside the redemption deadline, not instead of it.

STAGES, in the order a parcel actually passes through them:
  not_due                        today is before the 16 Jan deadline for levy year ``tax_year``
  penalty                        16 Jan <= today < 17 Mar
  in_execution                   today >= 17 Mar and no sale date is known yet
  sale_scheduled                 the parcel is on a sale list whose date has not come yet
  on_sale_list_result_unknown    the list's sale date has passed and nothing on record says
                                  the parcel sold: a parcel on a list is often paid and taken
                                  off before the auction (Charleston, Nov 2026: about half the
                                  re-read rows were gone a week before the sale), so being
                                  listed is never read as sold
  sold_in_redemption             the sale is on record (``sale_confirmed``) and today is within
                                  12 months of it
  flc_held                       a sale date is known, the FLC is confirmed the buyer, and
                                  today is within 12 months of the sale (same redemption rule)
  past_redemption_unknown_sale_result
                                  a sale date is known and more than 12 months have passed:
                                  the county's own tax-deed, overage or roll record is the
                                  only way to learn what actually happened (deed issued,
                                  owner redeemed, still FLC-held) -- never guessed here

A stage is derived only from dates a caller actually has. Given a tax year alone (no sale
date), the stage tops out at ``in_execution`` once execution has issued -- this module never
invents a sale date. ``tax_year`` and ``sale_date`` are each optional, but at least one is
required or ``None`` comes back for every field.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Optional

from dateutil.relativedelta import relativedelta

from .verification.verifiers._tax_common import next_weekday

#: (month, day) of Y+1 for a levy-year-Y bill, each rolled to the next weekday per the SC
#: verifier's own convention (tax_calendar.py: "A deadline that falls on a weekend moves to
#: the Monday").
_DUE_MD = (1, 15)
_PENALTY_3_MD = (1, 16)
_PENALTY_10_MD = (2, 2)
_EXECUTION_MD = (3, 17)

REDEMPTION_MONTHS = 12


@dataclass(frozen=True)
class SCTaxStage:
    stage: Optional[str]
    tax_delinquent_from: Optional[date]  # 17 Mar Y+1: execution/penalty-15% date
    redemption_deadline: Optional[date]  # sale_date + 12 months, only when sale_date is known
    tax_deed_expected: Optional[date]  # ~30 days after redemption ends (12-51-90 pattern)

    def as_dict(self) -> dict:
        return {
            "sc_tax_stage": self.stage,
            "tax_delinquent_from": self.tax_delinquent_from.isoformat()
            if self.tax_delinquent_from else None,
            "redemption_deadline": self.redemption_deadline.isoformat()
            if self.redemption_deadline else None,
            "tax_deed_expected": self.tax_deed_expected.isoformat()
            if self.tax_deed_expected else None,
        }


def _execution_date(tax_year: int) -> date:
    return next_weekday(date(tax_year + 1, *_EXECUTION_MD))


def _penalty_3_date(tax_year: int) -> date:
    return next_weekday(date(tax_year + 1, *_PENALTY_3_MD))


def classify(
    tax_year: Optional[int] = None,
    *,
    today: Optional[date] = None,
    sale_date: Optional[date] = None,
    flc_held: bool = False,
    sale_confirmed: bool = False,
) -> SCTaxStage:
    """Classify one SC tax row into its stage. ``tax_year`` is the levy year the bill is for
    (``Year``/``LevyYear`` in the Avalon SC proxy shape); ``sale_date`` is the county's own
    confirmed auction date for this parcel, when a reader has one (None otherwise -- never
    guessed); ``flc_held`` is True only when the row itself names the Forfeited Land
    Commission as the buyer (e.g. Dorchester's ``FLCAcctsDelq == 'Y'``); ``sale_confirmed``
    is True only when a record says the parcel actually sold on ``sale_date`` (a results
    list, a bidder, a recorded tax-sale receipt). A row that is merely on the county's sale
    list is not that: without it the stage is ``sale_scheduled`` before the date and
    ``on_sale_list_result_unknown`` after it, and no redemption deadline is stated, since
    redemption runs only from a sale that happened.
    """
    today = today or date.today()

    tax_delinquent_from = _execution_date(tax_year) if tax_year is not None else None

    if sale_date is not None:
        redemption_deadline = sale_date + relativedelta(months=REDEMPTION_MONTHS)
        tax_deed_expected = redemption_deadline + relativedelta(days=30)
        if not (flc_held or sale_confirmed) and today <= redemption_deadline:
            stage = "sale_scheduled" if today < sale_date else "on_sale_list_result_unknown"
            return SCTaxStage(stage, tax_delinquent_from, None, None)
        if flc_held:
            stage = "flc_held"
        elif today <= redemption_deadline:
            stage = "sold_in_redemption"
        else:
            stage = "past_redemption_unknown_sale_result"
        return SCTaxStage(stage, tax_delinquent_from, redemption_deadline, tax_deed_expected)

    if flc_held:
        # On a Forfeited Land Commission list with no sale date on the row: the Commission
        # holds it, and the redemption clock cannot be stated without the sale date.
        return SCTaxStage("flc_held", tax_delinquent_from, None, None)

    if tax_year is None:
        return SCTaxStage(None, None, None, None)

    if today < _penalty_3_date(tax_year):
        stage = "not_due"
    elif today < tax_delinquent_from:
        stage = "penalty"
    else:
        stage = "in_execution"
    return SCTaxStage(stage, tax_delinquent_from, None, None)


# ---- one row's stored stage block (scripts/stamp_sc_tax_stage.py) ---------------------------

TAX_TYPES = ("tax_lien", "tax_sale", "tax_bill_not_due", "tax_one_year_late")
#: Not county property tax: a state agency's lien registry. Never staged.
NOT_COUNTY_TAX_SOURCES = ("sc_dew_lien_registry",)
#: Sources that are a Forfeited Land Commission's own list: the Commission is the holder.
FLC_SOURCE_MARKS = ("_flc", "forfeited_land")
BASIS = ("row's oldest unpaid bill (tax_ingest_guard.unpaid_years) and, on a sale row, its own "
         "sale date; a listed sale is not read as sold")


def is_flc_source(source: str) -> bool:
    last = str(source or "").rsplit(".", 1)[-1]
    return any(m in last for m in FLC_SOURCE_MARKS)


def _day(v) -> Optional[date]:
    from datetime import datetime
    try:
        return datetime.fromisoformat(str(v)[:10]).date()
    except (TypeError, ValueError):
        return None


def stage_block(row: dict, today: date, *, sale_list_verdict: Optional[str] = None
                ) -> tuple[Optional[dict], str]:
    """(block to store as raw.sc_tax_stage or None, why). `row` is a stored board row (dict).
    `sale_list_verdict` is the tax verification verdict for a row of a county sale list, when
    the caller has one: 'stale' means the county no longer listed the parcel when re-read, so
    the row gets no stage (taken off before the sale, usually paid).

    None is returned, never a guess, for: a row that is not an SC tax row; a state lien
    registry row; a row of last cycle's sale list; a stale sale-list row; a row naming no
    unpaid bill and no sale date (unless it is a Forfeited Land Commission list row)."""
    from . import tax_ingest_guard as guard
    if row.get("state") != "SC" or row.get("listing_type") not in TAX_TYPES:
        return None, "not an SC tax row"
    source = str(row.get("source") or "")
    if any(source.endswith(x) for x in NOT_COUNTY_TAX_SOURCES):
        return None, "state lien registry, not county tax"
    raw = row.get("raw") if isinstance(row.get("raw"), dict) else {}
    chs = raw.get("charleston_delinquent_tax") if isinstance(raw.get("charleston_delinquent_tax"), dict) else None
    if chs is not None and sale_list_verdict == "stale":
        return None, "sale-list row no longer listed by the county"
    if chs is not None and (chs.get("prior_cycle_list") or (
            source.endswith("charleston_delinquent_tax") and not chs.get("sale_date_repaired_on"))):
        return None, "row of last cycle's sale list"
    years = guard.unpaid_years(row)
    sale = _day(row.get("sale_date")) if row.get("listing_type") == "tax_sale" else None
    out = classify(min(years) if years else None, today=today, sale_date=sale,
                   flc_held=is_flc_source(source))
    if not out.stage:
        return None, "no unpaid bill year and no sale date on the row"
    blk = out.as_dict()
    blk["stage"] = blk.pop("sc_tax_stage")
    blk.update({"stage_for_bill": min(years) if years else None,
                "sale_date": sale.isoformat() if sale else None,
                "as_of": today.isoformat(), "basis": BASIS})
    return blk, "staged"


def same_stage(stored, new) -> bool:
    """Equal apart from the as-of day, so a re-run rewrites only rows whose stage moved."""
    if not isinstance(stored, dict) or not isinstance(new, dict):
        return False
    strip = lambda b: {k: v for k, v in b.items() if k != "as_of"}  # noqa: E731
    return strip(stored) == strip(new)
