"""Lead-signals enricher — Goliath-parity list-stacking + intent score.

Zero new scrape. Pure computation over signals the pipeline already collected,
so it is 100% compliant (no network, no I/O). Runs AFTER distress_score /
derived_signals so it can read their output.

Two board fields, both mirroring how the paid motivated-seller desks (Goliath /
BatchLeads / PropStream) rank a list:

  1. raw['signal_stack'] = {"count": N, "signals": [...]}
     LIST-STACKING. How many DISTINCT distress signals/sources hit this
     property. distress_score already unions weighted distress signals across
     the parcel group into raw['distress_stack']['signals']; we start from that
     and FOLD IN cross-cutting distress facets that live on other raw keys and
     are not always represented as a scored signal (tax delinquency, code
     enforcement / condemned, vacancy, incarceration, recorded liens, bankruptcy,
     storm damage, absentee / out-of-state ownership). The dashboard shows a
     "🔥 N signals" chip and a "min signals" filter to rank the most-distressed
     owners — a property hit by 4 lists is a far hotter lead than one hit by 1.

  2. raw['intent_score'] = 0-100 int  (+ raw['intent_band'])
     INTENT SCORE. A single normalized headline number (Goliath's headline
     feature) folding the three things that actually predict a deal: how many
     distinct distress categories stacked, the weighted distress score, and our
     own investment grade. Normalized to 0-100 so the dashboard can hang a
     single slider filter off it. Sold/closed leads score 0.

Both are per-property. signal_stack is deliberately a SUPERSET of the distress
stack's signal list (never fewer), so the chip can only ever read >= the tier
badge's signal count. Idempotent; safe to re-run.

AUDIT 2026-09-21, F13. The chip counted SYNONYMS: one Helene placard read 2 signals
(`helene_unsafe`, `storm_damage`), one tax delinquency read 3 (`tax_lien`, `tax_delinquent`,
`recorded_debt`), one probate notice read 4, so every tax-delinquent lead advertised a stack.
Now facet names are the scorer's own signal names (a real tax balance is `recorded_debt`, an
open code case is `code_enforcement`, and so on), `count` is the number of distinct CATEGORIES
the signals fall in, and the intent score is capped when the lead is stale or its foreclosure is
stayed. `TRUST` and a bare `ESTATE` in an owner name are no longer probate (an LLC named "... REAL
ESTATE HOLDINGS" is not an estate).
"""
from __future__ import annotations

import os
from datetime import date
from typing import Iterable, Optional

import structlog

from .absentee_rule import other_state_code
from .models import Listing
from .mailing_shape import mailing_of
from .distress_score import (
    SIGNAL_CATEGORY, _is_liensnc, _storm_signal, _upset_open, _vacant_structure,
    amount_is_tax_balance, amount_is_this_tax_balance, tax_not_yet_late, tax_one_year_late,
    trivial_tax_roll,
)
from .enrichment_equity import is_countable_debt
from .signal_freshness import (
    bankruptcy_lapsed, code_enforcement_open, has_real_probate, incarceration_active,
    incarceration_held_reason,
    owner_names_a_death,
)
from .verification.core import block_suppressed, qualifiers, suppressed_scorer_signals
from .verification.verifiers._tax_common import PROPERTY_TAX

log = structlog.get_logger()

#: Ownership context is listed as a signal (a desk filters on it) but is not a distress
#: category, exactly as the scorer treats it (a bonus, not a category).
_OWNERSHIP = "OWNERSHIP"
# (owner_names_a_death: enrichment_life_events also tags `TRUST` and a bare `ESTATE`, which makes
# "ACME REAL ESTATE HOLDINGS LLC" a probate lead and every living trust an estate. A death shows
# in the name as HEIRS or ESTATE OF / EST OF.)

_ENABLED = os.environ.get("LEAD_SIGNALS") != "0"


def _truthy(v) -> bool:
    """A raw facet 'is present' if it's a non-empty value. Guards against the
    common empty-container / zero / blank-string false positives."""
    if v is None or v is False:
        return False
    if isinstance(v, (list, tuple, set, dict, str)):
        return len(v) > 0
    if isinstance(v, (int, float)):
        return v != 0
    return True


def _dollar(v) -> bool:
    """A dollar-amount facet (balance/amount) counts only when > 0."""
    try:
        return float(v) > 0
    except (TypeError, ValueError):
        return False


# Cross-cutting distress facets that live on their own raw keys. Each maps to a stable signal
# NAME that is the scorer's own name for the same fact, so a fact reads once however many
# fields carry it. These are folded on TOP of distress_stack['signals'] so a property hit by,
# say, tax delinquency AND code enforcement AND foreclosure reads as a 3-way stack even when the
# base score only weighted the foreclosure.
def _facet_signals(li: Listing, today: Optional[date] = None) -> set[str]:
    raw = li.raw if isinstance(li.raw, dict) else {}
    out: set[str] = set()
    # Per-listing verification (docs/HANDOFF.md item 66), the same rule as
    # distress_score._collect: a non-expired refuted/stale verdict removes the facet names its
    # record governs (returned set minus `drop`), and "recorded_debt:tax" drops the
    # recorded_debt credit only where that debt is the tax balance.
    drop = suppressed_scorer_signals(raw, today)
    tax_gone = "recorded_debt:tax" in drop

    # --- FINANCIAL ---
    # the same rule as distress_score._collect: a refuted/stale tax verdict, a trivial balance on a
    # standing tax-roll row (TRIVIAL_TAX_BALANCE) or a bill that is not late yet (tax_not_yet_late)
    # ends the tax-balance credit
    # one completed late year is not a tax lead either (owner decision 2026-12-22)
    not_late = tax_not_yet_late(li, today) or tax_one_year_late(li, today)
    tax_gone = tax_gone or trivial_tax_roll(li) or not_late
    if not tax_gone and _dollar((raw.get("tax_owed") or {}).get("balance")):
        out.add("recorded_debt")
    # sc_tax_delinquent is the county's property-tax delinquency, so "tax_lien:property_tax" (a
    # refuted/stale property-tax verdict, distress_score.tax_listing_drop) ends it on any row
    if _truthy(raw.get("sc_tax_delinquent")) and PROPERTY_TAX not in qualifiers(drop, "tax_lien"):
        out.add("tax_lien")
    liens = raw.get("liens")
    if isinstance(liens, list) and liens:
        out.add("lien")
    lp = raw.get("lien_priority")
    if isinstance(lp, list) and lp:
        out.add("lien")
    # the same predicate the scorer and the equity engine use: an assessed-value placeholder in
    # amount_owed is not a debt
    ao = raw.get("amount_owed")
    if tax_gone and (amount_is_this_tax_balance(li, ao) if not_late else amount_is_tax_balance(li, ao)):
        ao = None
    if is_countable_debt(ao):
        out.add("recorded_debt")
    if _upset_open(raw.get("upset_bid"), today or date.today()):
        out.add("upset_bid")

    # --- LEGAL ---
    if _truthy(raw.get("bankruptcy")) and not bankruptcy_lapsed(raw.get("bankruptcy"), today):
        out.add("bankruptcy")
    st = raw.get("bankruptcy_stay")
    if isinstance(st, dict) and st.get("status") == "stayed":
        out.add("bankruptcy_stay")   # foreclosure paused by an automatic stay; will likely resume
    # A display tag only since the afternoon of 2026-12-22: prison and jail are a locating fact,
    # scored in neither lane (distress_score). The tag still needs the county to agree.
    if _truthy(raw.get("incarceration")) and incarceration_active(
            raw.get("incarceration"), raw.get("jail_booking"), today,
            jail_verdict_suppresses="incarceration:jail" in drop) and not incarceration_held_reason(
                raw.get("incarceration"), raw.get("jail_booking"), getattr(li, "county", None),
                getattr(li, "state", None), raw.get("owner_mailing")):   # county rule, 2026-12-22
        out.add("incarceration")

    # --- LIFE_EVENT ---
    # has_real_probate, not _truthy (audit 2026-10-01): raw['probate'] is an always-written
    # "notice seen" wrapper on several scrapers, so bare presence inflated signal_stack/
    # intent_score on a notice that names no decedent and no case number.
    if has_real_probate(raw.get("probate")) or has_real_probate(raw.get("estate")):
        out.add("probate")
    tags = raw.get("life_events")
    if isinstance(tags, (list, tuple, set)):
        for t in tags:
            t = str(t)
            if t == "estate_probate":
                if owner_names_a_death(getattr(li, "owner_name", None)):
                    out.add("probate")
            elif t == "life_estate":
                out.add("life_estate")
            elif t in ("multiple_heirs", "trust"):
                continue          # ownership form, not a life event (F13)
            elif t:
                out.add("senior_exemption")   # a statutory age / disability exemption tag
    elif _truthy(tags):
        out.add("probate")        # legacy int-count shape: the reader cannot tell which tag it was
    rs = raw.get("relationship_signal")
    if isinstance(rs, dict) and rs.get("kind"):
        out.add({"probate": "probate_deed"}.get(str(rs["kind"]), str(rs["kind"])))  # divorce / partition as-is

    # --- PROPERTY ---
    ce = raw.get("code_enforcement")
    # "code_enforcement:<source>" / "vacant_structure:<source>": the same partial rule as
    # distress_score._collect (a verdict ends only that source's block).
    if ce:
        if code_enforcement_open(ce, today) and not block_suppressed(
                ce, qualifiers(drop, "code_enforcement")):
            out.add("code_enforcement")
    elif _truthy(raw.get("condemned")):
        out.add("code_enforcement")
    if _vacant_structure(raw, skip_sources=qualifiers(drop, "vacant_structure")):
        out.add("vacant_structure")
    if _truthy(raw.get("vacant_lot")):
        out.add("vacant_lot")
    # 2026-10-02 population-scale validation (n=50/846 Buncombe liensnc rows, 176 RoD
    # instruments pulled): 0% were a genuine mechanic's/contractor's lien anywhere in the
    # sample. liensnc is a lien-AGENT filing system (a title company/agent recording a
    # Notice to Lien Agent on behalf of a construction lender), not a lien-filing registry --
    # see project memory "liensnc re-parse + lead class" (56K rows = lien-agent filings, not
    # distress). distress_score._is_liensnc() already keeps this source's own listing-type
    # signal from scoring (A8), but this facet read raw['builder_distress'] directly and gave
    # it a full FINANCIAL category credit regardless of source -- the same "stack of two"
    # fabricated-signal bug already fixed today for zombie_properties.py and
    # greenville_hard_distress.py (distress_score._CONTEXT_ONLY_DISTRESSED_SOURCES), just on
    # a second, previously-unguarded code path for the same source. builder_distress is set
    # ONLY by scripts/ingest_liensnc.py and scripts/backfill_builder_distress.py, both
    # exclusively on liensnc rows, so this is the exact same source-level discount applied
    # the same way, not a new judgment call.
    if _truthy(raw.get("builder_distress")) and not _is_liensnc(li):
        out.add("builder_distress")   # LiensNC cluster: over-leveraged flipper / stalled build
    if _storm_signal(raw.get("storm_damage")):
        out.add("storm_damage")
    hel = raw.get("helene")
    if (isinstance(hel, dict) and hel.get("worst_placard")) or li.source == "counties_nc.asheville_helene":
        out.add("storm_damage")

    # --- OWNERSHIP context (a distinct list a desk would stack on) ---
    # mailing_of reads only raw['owner_mailing'] (a bare-string address becomes {"mailing": ...}).
    # The old call handed mailing_dict the whole raw dict, which returns that dict itself when
    # 'owner_mailing' is absent, so raw['absentee'] was read as the mailing block.
    om = mailing_of(raw)
    if _truthy(om.get("absentee")):
        out.add("absentee_owner")
    if _truthy(om.get("out_of_state")) and other_state_code(om, li.state, li.street_address):
        out.add("out_of_state_owner")

    return out - drop


def _category_of(name: str) -> Optional[str]:
    if name in SIGNAL_CATEGORY:
        return SIGNAL_CATEGORY[name]
    if name in ("absentee_owner", "out_of_state_owner"):
        return _OWNERSHIP
    return None


def _signal_stack(li: Listing, today: Optional[date] = None) -> dict:
    """Union of the distress-stack signals + cross-cutting facet signals.

    `count` is the number of distinct distress CATEGORIES among them (ownership context is
    listed but not counted), so it can never exceed what the tier's own stack could reach and a
    single delinquency cannot read as three. It is still never LOWER than the tier badge's
    category count, because the base categories are included."""
    raw = li.raw if isinstance(li.raw, dict) else {}
    ds = raw.get("distress_stack") or {}
    base = ds.get("signals") if isinstance(ds.get("signals"), list) else []
    signals: set[str] = {str(s) for s in base if s}
    # a Helene placard lead already reads as its graded helene_* signal; storm_damage would be
    # the same fact under a second name (F13)
    facets = _facet_signals(li, today)
    if any(n.startswith("helene_") for n in signals):
        facets.discard("storm_damage")
    signals |= facets
    # Categories the tier itself did not count (a name-based match with no second record-linked
    # category beside it, or a bankruptcy whose foreclosure is stayed) do not count here either:
    # the chip must not advertise a stack the badge refused (F6, F3). Their names stay listed.
    excluded = {str(c) for c in (ds.get("uncounted_categories") or [])}
    if ds.get("stay"):
        excluded.add("LEGAL")
    cats: set[str] = {str(c) for c in (ds.get("categories") or []) if c and str(c) not in excluded}
    for n in signals:
        if n == "incarceration":
            continue        # a locating fact (owner, 2026-12-22): listed, never counted as a category
        c = _category_of(n)
        if c and c != _OWNERSHIP and c not in excluded:
            cats.add(c)
    cats.discard(_OWNERSHIP)
    ordered = sorted(signals)
    return {"count": len(cats), "signals": ordered, "categories": sorted(cats)}


def _intent_score(li: Listing) -> int:
    """Fold distinct-category stack + weighted distress score + investment grade
    into a single 0-100 intent number.

    Components (max 100):
      - stack   (0-30): distinct distress CATEGORIES, 10 pts each capped at 3.
      - distress(0-45): distress_stack['score'] scaled (score ~90 = full).
      - grade   (0-25): grade.overall_score (0-100) scaled to 25.

    A lead with no distress signal and no grade scores 0. Sold/closed leads are
    zeroed by the caller (excluded from the active board).
    """
    raw = li.raw if isinstance(li.raw, dict) else {}
    ds = raw.get("distress_stack") or {}

    stack = ds.get("stack") or 0
    try:
        stack = int(stack)
    except (TypeError, ValueError):
        stack = 0
    stack_pts = min(stack, 3) * 10.0  # 0..30

    score = ds.get("score") or 0
    try:
        score = float(score)
    except (TypeError, ValueError):
        score = 0.0
    # distress_score weights: a strong single event ~30, a rich HOT stack ~90+.
    # Clamp negative (title-trap penalty) up to 0 so intent never goes negative.
    distress_pts = max(0.0, min(score, 90.0)) / 90.0 * 45.0  # 0..45

    grade = raw.get("grade") or {}
    gscore = grade.get("overall_score")
    try:
        gscore = float(gscore) if gscore is not None else None
    except (TypeError, ValueError):
        gscore = None
    if gscore is None:
        grade_pts = 0.0
    else:
        grade_pts = max(0.0, min(gscore, 100.0)) / 100.0 * 25.0  # 0..25

    total = int(round(stack_pts + distress_pts + grade_pts))
    # An ended sale is not an intent to buy, and a stayed foreclosure will not be sold on
    # schedule. `intent_score` is computed before board quality and QA run, so it reads the
    # facts the scorer itself stamped on the stack (F13).
    if ds.get("stale_reason") or ds.get("scope_capped"):
        return min(total, 19)                  # band: cold (an ended event, or a flip outside the footprint)
    if ds.get("stay") or ds.get("downranked_stale") or raw.get("stale_case"):
        return min(total, 69)                  # never "hot"
    return total


def _band(score: int) -> str:
    if score >= 70:
        return "hot"
    if score >= 45:
        return "warm"
    if score >= 20:
        return "cool"
    return "cold"


def enrich_lead_signals(listings: Iterable[Listing]) -> dict:
    """Attach raw['signal_stack'], raw['intent_score'], raw['intent_band'] to
    each active listing. Sold/closed leads get intent 0 + no stack. Returns
    stats. Mutates in place; idempotent. Gate LEAD_SIGNALS=0."""
    stats = {
        "scored": 0,
        "with_multi_stack": 0,   # >=2 distinct signals
        "hot": 0, "warm": 0, "cool": 0, "cold": 0,
        "max_stack": 0,
        "max_intent": 0,
        "failed": 0,             # listings that could not be scored (F17); none is a healthy run
    }
    if not _ENABLED:
        return stats

    for li in listings:
        try:
            if not isinstance(li.raw, dict):
                li.raw = {}
            raw = li.raw

            if raw.get("sold_confirmed"):
                # closed — not an active lead. Zero it out so a stale score
                # can't linger on a re-run over a previously-scored board.
                raw["signal_stack"] = {"count": 0, "signals": []}
                raw["intent_score"] = 0
                raw["intent_band"] = "cold"
                continue

            ss = _signal_stack(li)
            score = _intent_score(li)
            band = _band(score)

            raw["signal_stack"] = ss
            raw["intent_score"] = score
            raw["intent_band"] = band

            stats["scored"] += 1
            if ss["count"] >= 2:
                stats["with_multi_stack"] += 1
            stats[band] += 1
            stats["max_stack"] = max(stats["max_stack"], ss["count"])
            stats["max_intent"] = max(stats["max_intent"], score)
        except Exception as exc:  # noqa: BLE001
            # F17: the warning used to be all that happened, and the PREVIOUS run's intent_score
            # stayed on the row as if current. Clear it, count the failure, log at error level.
            stats["failed"] += 1
            log.error("lead_signals.per_listing_failed",
                      source=getattr(li, "source", None), error=str(exc))
            try:
                if not isinstance(li.raw, dict):
                    li.raw = {}
                li.raw["signal_stack"] = {"count": 0, "signals": [], "categories": [], "error": True}
                li.raw["intent_score"] = 0
                li.raw["intent_band"] = "cold"
            except Exception:  # noqa: BLE001
                pass

    log.info("lead_signals.done", **stats)
    return stats
