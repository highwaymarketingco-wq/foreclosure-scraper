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

from .sc_county_sale_results import RESULT_OUTCOMES, entries_of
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
NOT_COUNTY_TAX_SOURCES = ("sc_dew_lien_registry", "sc_dor_tax_lien", "sc_state_tax_lien",
                          "sc_dor_delinquent_taxpayers")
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
    from .state_lien import county_owed
    if row.get("state") != "SC" or row.get("listing_type") not in TAX_TYPES:
        return None, "not an SC tax row"
    source = str(row.get("source") or "")
    if any(source.endswith(x) for x in NOT_COUNTY_TAX_SOURCES) and not county_owed(row.get("raw"), source):
        return None, "state lien registry, not county tax"
    raw = row.get("raw") if isinstance(row.get("raw"), dict) else {}
    chs = raw.get("charleston_delinquent_tax") if isinstance(raw.get("charleston_delinquent_tax"), dict) else None
    if chs is not None and sale_list_verdict == "stale":
        return None, "sale-list row no longer listed by the county"
    if chs is not None and (chs.get("prior_cycle_list") or (
            source.endswith("charleston_delinquent_tax") and not chs.get("sale_date_repaired_on"))):
        return None, "row of last cycle's sale list"
    years = guard.unpaid_years(row)
    county = county_sale_stage(raw, today, years)
    if county is not None:
        return county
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


def county_sale_stage(raw: dict, today: date, years) -> Optional[tuple[Optional[dict], str]]:
    """The stage from a county-published sale list naming this parcel (raw.sc_county_sale, newest
    sale), or None when no list names it. A date the county did not print stays empty."""
    entries = entries_of(raw)
    if not entries:
        return None
    e = entries[-1]
    outcome, sale, redeem_by = e.get("outcome"), _day(e.get("sale_date")), _day(e.get("redeem_by"))
    if outcome == "pulled":
        return None, "county results: taken off the list before the sale"
    if outcome == "not_sold":
        return None     # offered but not sold: staged from the row's own bill, like any other row
    deadline = redeem_by or (sale + relativedelta(months=REDEMPTION_MONTHS) if sale else None)
    if outcome == "listed":
        if not sale:
            return None
        stage, deadline = ("sale_scheduled" if today < sale else "on_sale_list_result_unknown"), None
    elif outcome == "redeemed":
        stage = "redeemed_after_sale"
    elif outcome == "void":
        stage, deadline = "sale_voided", None
    elif outcome == "flc":
        stage = "flc_held"
    elif deadline is None:
        stage = "sold_date_unknown"
    else:
        stage = "sold_in_redemption" if today <= deadline else "past_redemption_unknown_sale_result"
    return {"stage": stage,
            "tax_delinquent_from": _execution_date(min(years)).isoformat() if years else None,
            "redemption_deadline": deadline.isoformat() if deadline else None,
            "tax_deed_expected": None,
            "stage_for_bill": min(years) if years else None,
            "sale_date": sale.isoformat() if sale else None,
            "as_of": today.isoformat(), "basis": "county-published tax sale list"}, "staged"


def same_stage(stored, new) -> bool:
    """Equal apart from the as-of day, so a re-run rewrites only rows whose stage moved."""
    if not isinstance(stored, dict) or not isinstance(new, dict):
        return False
    strip = lambda b: {k: v for k, v in b.items() if k != "as_of"}  # noqa: E731
    return strip(stored) == strip(new)


# ---- truly sold at tax sale (owner decision 2026-12-27) -------------------------------------
#
# A parcel TRULY sold (a sale the county confirms, a known sale date more than 12 months before
# today, no newer or undated sold levy year, no redemption or void evidence) is no longer a
# distressed (DPA lane) lead. Sold within 12 months: out of the distressed lane, kept visible as
# "sold, can still redeem". Sold with no known sale date: tier kept, labelled "sold, date
# unknown". The sale of levy year Y happens in Y+1 or later, so a sale dated in year D covers
# sold levy years below D only.

SOLD_OUT_OF_DISTRESS = ("over",)   # owner 2026-12-27: only TRULY sold leaves; redeemable is labelled, tier kept
SOLD_LABELS = {"over": "sold at tax sale, redemption over", "redeemable": "sold, can still redeem",
               "date_unknown": "sold, date unknown"}
_REDEEM_FLAGS = ("redeemed_from_tax_sale", "tax_sale_voided", "tax_sale_void")


def _int_year(v) -> Optional[int]:
    try:
        y = int(str(v).strip()[:4])
    except ValueError:
        return None
    return y if 1990 <= y <= 2100 else None


def _sale_day(v) -> tuple[Optional[date], Optional[int]]:
    """(exact day, year only) of a sale-date value: ISO, US, or a bare year."""
    from datetime import datetime
    s = str(v or "").strip()
    for text, fmt in ((s[:10], "%Y-%m-%d"), (s, "%m/%d/%Y"), (s, "%m/%d/%y"), (s, "%B %d, %Y")):
        try:
            return datetime.strptime(text, fmt).date(), None
        except ValueError:
            pass
    return None, _int_year(s) if len(s) == 4 else None


#: verification reasons that say nothing about the row: the source could not be read
NO_INFO_REASONS = frozenset({"fetch_failed", "portal_unhealthy", "tenant_unhealthy", "verifier_error",
                             "address_search_failed", "address_search_unavailable",
                             "address_parcel_fetch_failed", "layer_unavailable"})
#: evidence keys that name a levy year the searched account was billed for, paid or owed
_BILLED_KEYS = ("latest_levy_year", "claimed_years", "delinquent_by_year", "not_yet_delinquent_due",
                "not_yet_delinquent_years", "pending_years", "late_levy_years", "years", "all_years",
                "bills_checked", "rollback_bills_checked")


def settled_record(rec) -> bool:
    """True when a verification record settled WHICH account it read: a decisive verdict, or the
    'sold at tax sale, nothing else owed' answer. address_not_found, page_capped and the like did
    not, so their sale dates and years are not this row's facts."""
    if not isinstance(rec, dict):
        return False
    if rec.get("verdict") in ("confirmed", "stale", "refuted"):
        return True
    ev = rec.get("evidence")
    return rec.get("verdict") == "unconfirmed" and isinstance(ev, dict) \
        and ev.get("reason") == "sold_at_tax_sale"


def holds_sale_facts(rec) -> bool:
    """A settled record that carries the account's own tax-sale facts (ledger: never displaced by
    an attempt that could not read the source)."""
    ev = rec.get("evidence") if isinstance(rec, dict) else None
    return isinstance(ev, dict) and settled_record(rec) and bool(
        ev.get("sold_at_tax_sale_years") or ev.get("sold_at_tax_sale_on")
        or ev.get("reason") == "sold_at_tax_sale")


def _listed_years(v) -> set[int]:
    """Levy years from an int/str, a list (of years or {"year": ...} bills) or a {year: amount}."""
    items = v if isinstance(v, (list, dict)) else [v]
    out = {_int_year(x.get("year") if isinstance(x, dict) else x) for x in items}
    return out - {None}


def _records(raw: dict) -> list:
    v = raw.get("verification")
    return [e for e in (v.values() if isinstance(v, dict) else v or []) if isinstance(e, dict)]


def _billed_years(raw: dict, source: str) -> set[int]:
    """Every levy year the row shows a bill for, paid or owed (never the parent account's)."""
    from .tax_ingest_guard import unpaid_years
    years = set(unpaid_years({"raw": raw, "source": source}))
    for name in ("tax_aging_surfaced", "two_year_delinquent", "horry_delinquent_xlsx"):
        blk = raw.get(name)
        if isinstance(blk, dict) and blk.get("tax_year"):
            years |= _listed_years(blk["tax_year"])
    for name, keys in (("tax_owed", ("years", "unpaid_bill_years", "not_yet_late_years",
                                     "delinquent_years")),
                       ("qpaybill_roll", ("years_unpaid", "all_unpaid_years")),
                       ("florence_tax_inquiry", ("years",)),
                       ("greenville_tax_history", ("bills",))):
        blk = raw.get(name)
        if isinstance(blk, dict):
            for k in keys:
                if isinstance(blk.get(k), list):
                    years |= _listed_years(blk[k])
    for rec in _records(raw):
        ev = rec.get("evidence")
        if isinstance(ev, dict):
            for k in _BILLED_KEYS:
                if ev.get(k):
                    years |= _listed_years(ev[k])
    return years


def sc_tax_sale_status(rows, today: date) -> Optional[dict]:
    """Classify one parcel from its SC rows, given as (raw, redemption_deadline[, source[, sale_date]]).

    None when nothing says the parcel sold; else {"status", "label", "sale_date", "redeem_by"}
    with status 'over', 'redeemable', 'date_unknown', or 'redeemed' (sold evidence beside
    redemption or void evidence: not truly sold, no label).

    "When in doubt, date_unknown" (tier kept). Sale dates and years are read only from a record
    that settled the account (settled_record), never from evidence related_account (a parent
    account): those only say that something sold. 'over' is further blocked by any billing for a
    levy year at or after the sale's year, or by sales in several different years.

    A sold or Forfeited Land Commission entry from a county list that does not report redemptions
    (no redemptions_reported) never makes 'over' by itself: past its 12 months it is
    'date_unknown'.

    Pickens' results rows carry no sale date (their deadline is an assumed 31 Dec), so on their
    own they are 'date_unknown'."""
    sold = redeemed = bare = unreported = False
    days: list[date] = []
    levy: set[int] = set()
    year_only: set[int] = set()
    billed: set[int] = set()
    listed: list[date] = []       # the rows' own sale dates: a later list puts 'over' in doubt
    for raw, deadline, *source in rows:
        if not isinstance(raw, dict):
            continue
        billed |= _billed_years(raw, str(source[0] or "") if source else "")
        if len(source) > 1 and source[1]:
            d, _ = _sale_day(source[1])
            listed += [d] if d else []
        for e in _records(raw):
            ev = e.get("evidence")
            if not isinstance(ev, dict):
                continue
            if any(f in _REDEEM_FLAGS for f in ev.get("flags") or []):
                redeemed = True
            related = ev.get("related_account")
            if ev.get("reason") == "sold_at_tax_sale" or (isinstance(related, dict) and (
                    related.get("sold_at_tax_sale_years") or related.get("sold_at_tax_sale_on"))):
                sold = True
            years, dates = ev.get("sold_at_tax_sale_years") or [], ev.get("sold_at_tax_sale_on") or []
            if years or dates:
                sold = True
            if not settled_record(e):
                continue
            levy |= _listed_years(list(years))
            for s in dates:
                d, yo = _sale_day(s)
                days += [d] if d else []
                year_only |= {yo} if yo else set()
        gvl = raw.get("greenville_tax_history")
        for b in (gvl.get("bills") or []) if isinstance(gvl, dict) else []:
            if isinstance(b, dict) and b.get("sold_at_tax_sale"):
                sold = True
                if _int_year(b.get("year")):
                    levy.add(_int_year(b.get("year")))
                else:
                    bare = True
        roll = raw.get("qpaybill_roll")
        if isinstance(roll, dict):
            statuses = [str(s).lower() for s in roll.get("statuses") or []]
            if any("sold" in s for s in statuses):
                sold = True
                years = [y for y in map(_int_year, roll.get("all_unpaid_years")
                                        or roll.get("years_unpaid") or []) if y]
                if all("sold" in s for s in statuses):
                    levy.update(years)
                    bare = bare or not years
                elif years:
                    # which of the unpaid years sold is not recorded: the newest one could be it
                    levy.add(max(years))
                else:
                    bare = True
        over = raw.get("tax_sale_overage")
        if over:
            sold = True
            d, yo = _sale_day(over.get("tax_sale_date") if isinstance(over, dict) else None)
            if d:
                days.append(d)
            elif yo:
                year_only.add(yo)
            else:
                bare = True
        county = entries_of(raw)
        results = [e for e in county if e.get("outcome") in RESULT_OUTCOMES]
        for e in county:
            if e.get("outcome") == "listed":
                d, _ = _sale_day(e.get("sale_date"))
                listed += [d] if d else []
        if results:
            # the newest county result speaks: a redemption of an older sale does not undo it
            e = results[-1]
            if e["outcome"] in ("redeemed", "void"):
                redeemed = True
                sold = sold or e["outcome"] == "redeemed"   # only a sold parcel is redeemed
            else:
                sold = True
                d, _ = _sale_day(e.get("sale_date"))
                if not d:
                    bare = True
                elif (e.get("redemptions_reported")
                      or d + relativedelta(months=REDEMPTION_MONTHS) >= today):
                    days.append(d)
                    levy.add(d.year - 1)
                else:
                    # the list cannot say whether it was redeemed: it dates no "over", but a
                    # later sale still puts another record's "over" in doubt
                    unreported = True
                    listed.append(d)
        pk = raw.get("pickens_tax_sale")
        if isinstance(pk, dict):
            if pk.get("disposition") == "redeemed_or_pulled":
                redeemed = True
            else:
                sold = True
                dl, _ = _sale_day(deadline)
                if dl:
                    levy.add(dl.year - 2)     # sale of year S sells levy S-1; deadline S+1
                else:
                    bare = True
    if not sold:
        return None

    def out(status: str, sale: Optional[date] = None, why: Optional[str] = None) -> dict:
        # the date is often a portal's payment date, not the auction day: show it as "about"
        return {"status": status, "label": SOLD_LABELS.get(status), "why": why,
                "redeem_by_is_approximate": bool(sale),
                "sale_date": sale.isoformat() if sale else None,
                "redeem_by": (sale + relativedelta(months=REDEMPTION_MONTHS)).isoformat()
                if sale else None}

    if redeemed:
        return out("redeemed")
    days = [d for d in days if d <= today]
    if not days:
        return out("date_unknown",
                   why="redemptions_not_reported" if unreported else "no_own_sale_date")
    last = max(days)
    if last + relativedelta(months=REDEMPTION_MONTHS) >= today:
        return out("redeemable", last)
    if bare:
        return out("date_unknown", why="undated_sale")
    if any(y >= last.year for y in levy) or any(y > last.year for y in year_only):
        return out("date_unknown", why="newer_sold_levy")
    if any(y >= last.year for y in billed):
        return out("date_unknown", why="billed_at_or_after_sale")
    # one sale takes one levy year (a neighbouring one can carry the same date); sale dates in two
    # years, or sold levies two or more years apart, mean the parcel was sold more than once
    if len({d.year for d in days} | year_only) > 1 or (levy and max(levy) - min(levy) >= 2):
        return out("date_unknown", why="sales_in_several_years")
    if any(d > last + relativedelta(days=31) for d in listed):
        return out("date_unknown", why="listed_for_a_later_sale")
    return out("over", last)
