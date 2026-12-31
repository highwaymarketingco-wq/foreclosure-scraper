"""Two lanes, two scores, no summed rank (docs/DPA_LEAD_RULES.md 1.0 item 2, 6.4; item R11).

BEHIND A FLAG. Nothing here runs unless LANE_SCORES=1. The current summed score
(raw['distress_stack']) is not touched; the two lane scores are written beside it in
raw['lane_scores'], which stays on the board and is never published
(publish_internal.INTERNAL_BLOCKS). Making them the default is the owner's call (Y6).

6.4 is a proposal. What it says, and what is done here:
  * one result per parcel (distress_score._parcel_key);
  * DPA lane ordered on: title fact, then equity after taxes and recorded liens, then
    workability, then years since death;
  * foreclosure lane ordered on: the sale clock (days to sale) and equity;
  * each order is a sort key compared part by part. Nothing is added up;
  * a lane's score is the parcel's percentile in that lane and county; the shortlist is the
    top `shortlist_pct` of it (setting 24);
  * value floor and spread only sort lower (owner 1.0 item 7);
  * status exits (payment plan, exemption on a plain tax row, death within weeks) are kept
    with the reason and given no rank.

Board choices (the material gives no rule): the order of the parts inside "workability", the
day buckets, a title fact resting only on inference sorting below one on record, the value
floor sorting before the title fact, and 30 days for "within weeks".

A row with no parcel and no street address is about no property: it is never in the DPA lane.
A death is proof only as distress_score.estate_proof says it (county heir roll, probate case,
heirs / estate of / deceased in the name); a bare life-event tag or the bare word ESTATE is not,
and a fact the scorer holds (held_signals) is not read around it.

Gaps: no field says an interest holder lives there (setting 15), so nothing ranks down for it;
date of death is on few rows, so most parcels sort as "unknown" there.
"""
from __future__ import annotations

import math
import os
from collections import defaultdict
from datetime import date
from typing import Any, Optional

from .distress_score import (
    JAIL_NAME_ONLY_HELD, RELATIONSHIP_HELD_NO_PROPERTY, _DEATH_SIGNALS, _county_tax_years,
    _dated_sale_days, _is_tax_sale_stage, _parcel_key, estate_proof, flip_outside_footprint, has_property_address,
    owner_count,
    roll_claim_ended, tax_listing_drop, tax_not_yet_late, tax_old_bill_later_paid, tax_one_year_late,
    tax_prior_cycle_only, tax_record_is_foreign, trivial_tax_roll, unscored_category,
)
from .enrichment_tax_owed import tax_year_status
from .lead_settings import value as setting
from .sc_tax_stage import classify as sc_classify, is_flc_source
from .signal_freshness import to_date
from .tax_ingest_guard import unpaid_years
from .value_basis import _tax_sale_staged, foreclosure_stage, no_lane
from .verification.core import suppressed_scorer_signals
from .verification.verifiers._tax_common import NON_PROPERTY_TAX_SOURCES

FLAG = "LANE_SCORES"
RAW_KEY = "lane_scores"
VERSION = 1
LANES = ("dpa", "foreclosure")

DEATH_TOO_RECENT_DAYS = 30
_TAX_SIGNALS = frozenset({"tax_lien", "tax_sale", "tax_lien_chronic"})
_DEBT_SIGNALS = frozenset({"judgment_lien", "lien_claim", "state_lien"})
_CHAIN_SIGNALS = frozenset({"life_estate", "partition"})
_WEAK = frozenset({"name_joined", "name_only"})
_EXECUTED = frozenset({"in_execution", "sale_scheduled", "on_sale_list_result_unknown",
                       "sold_in_redemption", "flc_held", "past_redemption_unknown_sale_result"})
_DEATH_BLOCKS = ("probate", "sc_probate_notice", "greenville_probate", "sc_richland_probate",
                 "heir_research")


def enabled() -> bool:
    return os.environ.get(FLAG, "").strip() == "1"


def _num(v: Any) -> Optional[float]:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _dict(v: Any) -> dict:
    return v if isinstance(v, dict) else {}


def _debt_is_tax_balance(li, raw: dict, signals: set, drop: set, today: date) -> bool:
    """The score's "recorded_debt" is also how a county tax balance reaches a row whose type is
    not a tax one (forfeited-land inventory, a distress or cleanup row on a delinquent parcel).
    A balance the county shows as paid, not late or trivial is not one, nor is another kind of
    lien's amount (DEW, state, federal), nor one the scorer's year rule would hold (rule 11)."""
    owed = _dict(raw.get("tax_owed")).get("balance")
    if "recorded_debt" not in signals or not (_num(owed) or 0) > 0 or "recorded_debt:tax" in drop:
        return False
    if not _is_tax_sale_stage(li) and _county_tax_years(li, today) in ("one_year", "unknown"):
        return False
    # by source, whatever the row is typed: that balance is the lien's own amount
    return not (str(li.source or "") in NON_PROPERTY_TAX_SOURCES or tax_record_is_foreign(li) or trivial_tax_roll(li) or tax_not_yet_late(li, today)
                or tax_prior_cycle_only(li) or tax_one_year_late(li, today)
                or tax_old_bill_later_paid(li, today))


def row_facts(li, today: date) -> Optional[dict]:
    """The facts of one row that either lane orders on, read from the row and its stored
    distress_stack. Small and flat, so a whole board of them fits in memory. None when the row
    is in neither lane (sold, unscored category, footprint cap)."""
    raw = li.raw if isinstance(li.raw, dict) else {}
    ds = _dict(raw.get("distress_stack"))
    # a row labelled unscored (listed for sale, bank owned, duplicate) after its stack was made
    # carries no unscored_category on the stack, so the row itself is asked too (R2)
    if (unscored_category(li) or raw.get("sold_confirmed") or raw.get("not_a_lead_reason")
            or ds.get("unscored_category") or ds.get("scope_capped")
            or no_lane(li) or flip_outside_footprint(li)):
        return None
    signals = set(ds.get("signals") or [])
    evidence = _dict(ds.get("evidence"))
    sold = ds.get("sc_sold") if isinstance(ds.get("sc_sold"), dict) else None
    state = (li.state or "").upper()

    # ---- foreclosure lane: stage and clock ------------------------------------------------
    stage = foreclosure_stage(li, signals, today, sold)
    days = _dated_sale_days(li, today) if stage else None
    upset = _dict(raw.get("upset_bid"))
    deadline = to_date(upset.get("deadline_iso"))
    open_window = bool(upset.get("in_window") is True and (deadline is None or deadline >= today)) \
        or bool(sold and sold.get("status") == "redeemable")

    # ---- DPA lane: title fact, tax without a sale, debts ----------------------------------
    # a DPA lead is about a property: a parcel or a street address, and not a name the scorer
    # holds for having neither
    held = set(ds.get("held_signals") or [])
    about_property = bool((li.parcel_id or "").strip() or (li.street_address or "").strip())
    if held & {RELATIONSHIP_HELD_NO_PROPERTY, JAIL_NAME_ONLY_HELD} and not has_property_address(li):
        about_property = False
    drop = tax_listing_drop(li, suppressed_scorer_signals(raw, today))
    proof = estate_proof(li, drop) if about_property else set()
    deaths = signals & _DEATH_SIGNALS
    inferred = about_property and any(evidence.get(s) not in _WEAK for s in deaths)
    entity = _dict(raw.get("sc_sos_entity"))
    dissolved = bool(entity.get("distress") is True
                     or "dissol" in str(_dict(raw.get("sos_dissolution")).get("status") or ""))
    chain = about_property and bool(dissolved or signals & _CHAIN_SIGNALS)
    tax = about_property and bool(signals & _TAX_SIGNALS
                                  or _debt_is_tax_balance(li, raw, signals, drop, today))
    tax_unsold = tax and not _tax_sale_staged(li, today, sold)
    sc_executed = None
    if state == "SC" and tax:
        block = _dict(raw.get("sc_tax_stage"))
        years = set(unpaid_years(li))
        status = tax_year_status(raw, li.state, li.county, today) or {}
        years |= {y for y in status.get("delinquent_years") or [] if isinstance(y, int)}
        sc_executed = bool(block.get("stage") in _EXECUTED or is_flc_source(li.source)
                           or (sold and sold.get("status") != "redeemed")
                           or (years and sc_classify(min(years), today=today).stage == "in_execution"))
    debt = about_property and bool(signals & _DEBT_SIGNALS or ds.get("lien_category"))

    # ---- money ----------------------------------------------------------------------------
    eq = _dict(raw.get("equity"))
    calc = _dict(raw.get("calc"))
    as_is = None
    if not eq.get("as_is_conflict"):
        as_is = _num(eq.get("value_as_is")) or _num(calc.get("as_is_value"))
    payoff = 0.0
    if eq.get("evidenced_as_is") is True and not eq.get("payoff_is_tax_balance_as_is"):
        payoff = _num(eq.get("payoff_estimate_as_is")) or 0.0
    arv_equity = None
    if not (eq.get("withheld") or calc.get("arv_withheld")):
        arv_equity = _num(eq.get("value"))
    balance = _num(_dict(raw.get("tax_owed")).get("balance")) or 0.0

    # ---- workability and time -------------------------------------------------------------
    dod = None
    for k in _DEATH_BLOCKS:
        d = to_date(_dict(raw.get(k)).get("date_of_death"))
        if d and d <= today and (dod is None or d > dod):
            dod = d
    kind = raw.get("entity_type")
    plan = str(_dict(raw.get("payment_history")).get("payment_plan") or "")
    relief = _dict(raw.get("tax_relief")).get("kind")

    return {
        "county": f"{state}:{(li.county or '?').strip().lower()}",
        "stage": stage, "days": days, "open_window": open_window,
        "stale": bool(ds.get("stale_reason")), "stayed": bool(ds.get("stay")),
        "senior": bool(ds.get("surviving_senior_debt_risk")),
        "sold_out": bool(ds.get("distress_excluded")),
        "proof": frozenset(proof), "roll_ended": roll_claim_ended(li, drop), "chain": chain,
        "inferred": inferred, "tax": tax_unsold, "debt": debt, "sc_executed": sc_executed,
        "tie": tie_key(li),
        "as_is": as_is, "payoff": payoff, "arv_equity": arv_equity, "balance": balance,
        "arv_basis": ds.get("value_basis") == "arv",
        "owners": owner_count(li), "entity": kind == "entity" and not dissolved,
        "vacant": bool(_dict(raw.get("vacancy")).get("vacant") is True
                       or "vacant_structure" in signals),
        "absentee": bool(ds.get("absentee")),
        "death_days": (today - dod).days if dod else None,
        "plan": bool(plan) and plan != "not_published",
        "relief": str(relief) if relief else None,
    }


def tie_key(li) -> str:
    """What orders two parcels with equal sort keys: the row's own identity, the same on every
    run and every machine (never id() or the order rows were read in)."""
    return "|".join(str(v or "") for v in (li.dedupe_key(), li.source, li.source_url,
                                           li.case_number, li.parcel_id, li.street_address))


def _title(rows: list) -> int:
    """2 on record, 1 inferred only, 0 none. A county verdict that ended the heir-roll claim on
    one row ends the owner-name proof on the parcel (distress_score._score_group)."""
    proof = set().union(*(r["proof"] for r in rows))
    if any(r["roll_ended"] for r in rows):
        proof.discard("owner_name")
    if proof or any(r["chain"] for r in rows):
        return 2
    return 1 if any(r["inferred"] for r in rows) else 0


def _equity_class(v: Optional[float]) -> int:
    """Setting 12: 3 top tier, 2 middle, 1 unknown, 0 under the spread floor."""
    if v is None:
        return 1
    if v >= 100_000:
        return 3
    return 2 if v >= setting("spread_floor") else 0


def _floor_class(v: Optional[float]) -> int:
    """Setting 10, a sorting label: 2 at or above, 1 unknown, 0 below."""
    if v is None:
        return 1
    return 2 if v >= setting("value_floor_as_is") else 0


def _least(rows: list, k: str) -> Optional[float]:
    vals = [r[k] for r in rows if r[k] is not None]
    return min(vals) if vals else None


def _death_class(days: Optional[int]) -> int:
    if days is None:
        return 1
    return 3 if days >= 3 * 365 else 2 if days >= 365 else 0


def parcel_lanes(rows: list[dict]) -> dict:
    """{lane: {"key": sort tuple (higher sorts first) or None, "exit": reason, "facts": {...}}}
    for the lanes one parcel's row facts put it in."""
    out: dict = {}
    if not rows:
        return out
    tie = min(r["tie"] for r in rows)
    as_is = _least(rows, "as_is")
    balance = max(r["balance"] for r in rows)

    staged = [r for r in rows if r["stage"]]
    if staged:
        upcoming = [r["days"] for r in staged if r["days"] is not None and r["days"] >= 0]
        days = min(upcoming) if upcoming else None
        passed = any(r["days"] is not None and r["days"] < 0 for r in staged)
        if days is not None or any(r["open_window"] for r in staged):
            clock = 3
        elif passed or any(r["stale"] for r in staged):
            clock = 0
        else:
            clock = 2                                   # filed, no date: pre-foreclosure
        if days is None:
            bucket = 0
        else:
            bucket = 5 if days <= 14 else 4 if days <= 30 else 3 if days <= 60 else 2 if days <= 90 else 1
        if all(r["arv_basis"] for r in staged):         # foreclosure only: after-repair value
            equity = _least(staged, "arv_equity")
        else:
            equity = None if as_is is None else as_is - balance - max(r["payoff"] for r in rows)
        senior = any(r["senior"] for r in rows)
        key = (_floor_class(as_is), clock, 0 if senior else 1, bucket, _equity_class(equity),
               -(days if days is not None else 100_000), equity if equity is not None else 0.0)
        out["foreclosure"] = {
            "key": None if clock == 0 else key, "tie": tie,
            "exit": "sale date passed or event over: check the status" if clock == 0 else None,
            "facts": {"days_to_sale": days, "pre_foreclosure": clock == 2, "equity": _round(equity),
                      "as_is": _round(as_is), "senior_debt_risk": senior,
                      "stayed": any(r["stayed"] for r in rows)}}

    title = _title(rows)
    debt = any(r["debt"] for r in rows)
    tax = any(r["tax"] for r in rows)
    # an SC parcel whose only problem is property tax is not a lead before execution
    sc = [r["sc_executed"] for r in rows if r["sc_executed"] is not None]
    if tax and not title and not debt and sc and not any(sc):
        tax = False
    if (title or debt or tax) and not any(r["sold_out"] for r in rows):
        equity = None if as_is is None else as_is - balance - max(r["payoff"] for r in rows)
        n = max(r["owners"] for r in rows)
        per_owner = equity / n if equity is not None and n > 1 else None
        owners_ok = 0 if (n > setting("owner_count_caution")
                          or (per_owner is not None and per_owner < setting("equity_per_owner_caution"))) else 1
        entity = any(r["entity"] for r in rows)
        vacant = any(r["vacant"] for r in rows)
        absentee = any(r["absentee"] for r in rows)
        known = [r["death_days"] for r in rows if r["death_days"] is not None]
        death_days = min(known) if known else None
        reason = None
        if death_days is not None and death_days < DEATH_TOO_RECENT_DAYS:
            reason = "death within weeks"
        elif any(r["plan"] for r in rows):
            reason = "payment plan on the account"
        elif not title and not debt and any(r["relief"] for r in rows):
            reason = "exemption or deferral on a plain tax row"
        key = (_floor_class(as_is), title, _equity_class(equity), 0 if entity else 1, owners_ok,
               int(vacant), int(absentee), _death_class(death_days),
               equity if equity is not None else 0.0)
        out["dpa"] = {
            "key": None if reason else key, "tie": tie, "exit": reason,
            "facts": {"title_fact": ("none", "inferred", "record")[title], "debt": debt, "tax": tax,
                      "equity": _round(equity), "as_is": _round(as_is), "owners": n,
                      "vacant": vacant, "absentee": absentee,
                      "years_since_death": round(death_days / 365, 1) if death_days is not None else None}}
    return out


def _round(v: Optional[float]) -> Optional[int]:
    return None if v is None else int(round(v))


def rank(parcels: list[tuple[str, str, dict]], pct: Optional[float] = None) -> dict:
    """Order each lane within each county. `parcels` is [(parcel key, county, parcel_lanes())].
    Returns {parcel key: {lane: stored block}}. Parcels with equal keys share a rank and a
    score; the shortlist takes the first ceil(n * pct), in tie_key order among equals."""
    pct = setting("shortlist_pct") if pct is None else pct
    out: dict = defaultdict(dict)
    pools: dict = defaultdict(list)
    for pkey, county, lanes in parcels:
        for lane, block in lanes.items():
            if block["key"] is None:
                out[pkey][lane] = {"score": None, "rank": None, "shortlist": False,
                                   "exit": block["exit"], "facts": block["facts"]}
            else:
                pools[(lane, county)].append((block["key"], block.get("tie") or str(pkey),
                                              pkey, block["facts"]))
    for (lane, _county), pool in pools.items():
        pool.sort(key=lambda t: t[1])
        pool.sort(key=lambda t: t[0], reverse=True)
        n = len(pool)
        cut = math.ceil(n * pct)
        position, previous = 0, None
        for i, (key, _tie, pkey, facts) in enumerate(pool, 1):
            if key != previous:
                position, previous = i, key
            out[pkey][lane] = {"score": round(100.0 * (n - position + 1) / n, 1), "rank": position,
                               "of": n, "shortlist": i <= cut, "facts": facts}
    return dict(out)


def block(lanes: dict, today: date) -> dict:
    """The value stored in raw['lane_scores']."""
    return {"v": VERSION, "scored_on": today.isoformat(), **lanes}


def attach(listings: list, today: Optional[date] = None, *,
           suspicious_keys: frozenset = frozenset()) -> int:
    """Write raw['lane_scores'] on every row of a WHOLE board (a county's percentile needs all
    of its parcels) and drop a stale one. Returns the number of rows written."""
    today = today or date.today()
    groups: dict = defaultdict(list)
    for li in listings:
        groups[_parcel_key(li, suspicious_keys)].append(li)
    parcels, members = [], {}
    for pkey, group in groups.items():
        facts = [f for f in (row_facts(li, today) for li in group) if f]
        if facts:
            parcels.append((pkey, facts[0]["county"], parcel_lanes(facts)))
            members[pkey] = group
    ranked = rank(parcels)
    written = 0
    for li in listings:
        if isinstance(li.raw, dict):
            li.raw.pop(RAW_KEY, None)
    for pkey, lanes in ranked.items():
        for li in members[pkey]:
            if row_facts(li, today) is None:
                continue
            if not isinstance(li.raw, dict):
                li.raw = {}
            li.raw[RAW_KEY] = block({k: dict(v) for k, v in lanes.items()}, today)
            written += 1
    return written
