"""Stacked-distress score: the HOT/WARM/COLD operator board.

Turns the signals we already collect into a ranked motivated-seller score, the
way the paid lead desks do. Core idea (roadmap §6): a property hit by MULTIPLE
*distinct distress categories* is a far hotter lead than one with a single
signal. We:

  1. Group listings by parcel (state + county + parcel id), so the same property
     in foreclosure AND tax sale stacks; cross-listing.
  2. Collect distress signals across the group, bucketed into 5 CATEGORIES.
     STACKED-2+ counts distinct *categories* (two liens = one FINANCIAL, not
     two) so a single default event can't fake a stack. The enforcement chain
     (lis pendens -> foreclosure -> sale -> upset bid -> REO / auction) is ONE
     FINANCIAL category, because it is one event seen at successive steps.
  3. Every signal carries an EVIDENCE class (audit 2026-09-21, F6):
        record       a public record about this property or case
        inferred     derived from text, a heuristic or a deed pattern
        name_joined  a record about a party, attached to the property by owner-name search
        name_only    a party name matched in a roster with no second identifier
     Name-based signals still add SCORE, but a name-based category never CREATES a
     stack: it counts only once two record-linked categories already exist. HOT
     needs at least one record-linked signal.
  4. Score = best weight per category + absentee/out-of-state bonus - senior-lien
     penalty. Tier: distressed lane = HOT needs stack 2+, EVIDENCED equity >= med,
     a mailable owner and a record-linked signal; WARM = stack 2+, or a strong
     single signal with (possibly estimated) equity, or absentee + a real event.
     The equity term is ARV-derived, so it passes through the ARV trust gate first
     (`_equity_band`): a lead whose valuation the board refuses to bid off ranks on
     its distress RECORDS, never on its equity.
  5. LIFECYCLE (F2): the scorer takes `today`. An upset-bid window counts only while
     it is open, a sale whose date passed (14 days NC, 7 days SC) with no open
     window or redemption period contributes nothing and caps the tier at COLD.
  6. FORECLOSURE LANE (F7): a foreclosure-type lead with a live date (sale within 30
     days, or an open upset-bid window) is tiered as a bidder's lead, not a seller's:
     no mailable-owner or equity requirement; HOT if the title risk is known clean
     and no bankruptcy stay is in force, else WARM (COLD on a junior-lien trap).

  7. FOOTPRINT (owner rule 2026-09-15): a flip-type lead stamped raw['scope'] ==
     'flip_outside_footprint' by the data-quality pass is capped COLD with
     `scope_capped: "flip_outside_footprint"` and contributes nothing to its parcel; a
     distressed-type lead on the same parcel, or a stamp on one, is scored normally.

Contactability (a mailable owner) is a HARD GATE for HOT in the distressed lane:
a hot lead you can't reach isn't actionable. Already-sold properties
(sold_confirmed) are excluded. Pure computation over the board; no scraping.
"""
from __future__ import annotations
from .absentee_rule import (absentee_reason, mailing_usable, other_state_code, out_of_state_owner,
                            usable_mailing_line)

import gzip
import json
import os
import re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Iterator, Optional

import structlog

from .mailing_shape import mailing_dict
from .quiet_title.names import is_entity as _is_entity_name, roll_markers as _roll_markers
from .land_labels import deed_out_sold
from .sc_tax_stage import (SOLD_OUT_OF_DISTRESS, classify as _sc_classify, is_flc_source,
                           sc_tax_sale_status)
from .models import Listing
from .name_checks import refused_signals
from .name_normalize import caption_case_agrees, party_middle_verdict
from .enrichment_equity import (
    equity_is_evidenced, is_countable_debt, valuation_ran_without_arv, debt_is_tax_balance)
from .sale_stage import estimated_sale_date
from .signal_freshness import (
    bankruptcy_lapsed, code_enforcement_open, has_real_probate, incarceration_active, to_date,
    incarceration_held_reason, owner_names_a_death,
)
from .valuation.grading import ARV_TRUST_BLOCKS_DERIVED, arv_trust, equity_pct_for_ranking
from .lead_settings import value as setting
from .state_law import SC_TAX_REDEMPTION_DAYS, SCORE_STALE_GRACE_DAYS
from .verification.core import bill_not_late
from .value_basis import (
    ARV, AS_IS, BOTH, distress_story, foreclosure_stage, no_lane, reader_basis, value_basis)
from .verification.core import (block_suppressed, is_expired, qualifiers, records_of,
                                suppressed_scorer_signals)
from . import rutherford_roll
from .enrichment_amount_owed import (is_asking_price_amount, is_asking_price_row,
                                     is_standing_tax_roll_row)
from .enrichment_tax_owed import tax_not_yet_late as _tax_not_yet_late_raw
from .enrichment_tax_owed import tax_big_old as _tax_big_old_raw
from .enrichment_tax_owed import tax_year_status as _tax_year_status
from .enrichment_sc_phone import is_owner_phone_usable
from .enrichment_court_owner_verify import court_lien_kind
from .verification.verifiers._tax_common import DE_MINIMIS, PROPERTY_TAX, other_lien_listing

log = structlog.get_logger()

#: Counters from the most recent `score_board` call (lane / cap counts, errors). The tier
#: histogram it returns stays exactly {HOT, WARM, COLD}; these are for the run log.
LAST_STATS: dict = {}


class ScoreBoardError(RuntimeError):
    """`score_board` could not score every group. Raised AFTER every group that could be
    scored was, so `.hist` holds the partial histogram and `.failures` the first few
    (source, error) pairs. Audit F17: the failure used to be logged and the run carried on
    with the PREVIOUS run's tiers still on the rows, which every later stage (lead
    signals, Fullmer, the published board) then read as current. Rows in a failed group
    are stamped `score_error` and dropped to COLD, so nothing stale survives."""

    def __init__(self, message: str, *, failed: int = 0, hist: Optional[dict] = None,
                 failures: Optional[list] = None):
        super().__init__(message)
        self.failed = failed
        self.hist = hist or {}
        self.failures = failures or []


# ---------------------------------------------------------------------------
# Evidence classes
# ---------------------------------------------------------------------------
REC, INF, NJ, NO = "record", "inferred", "name_joined", "name_only"
#: Name-based evidence. Adds score; never creates a stack on its own.
_WEAK_EVIDENCE = frozenset({NJ, NO})
#: A name-based category joins the stack only when at least this many RECORD-linked categories are
#: already there. 2 means it can lengthen a real stack but never complete one: foreclosure + a
#: jail-roster name collision is one real event and a coincidence, not stack 2 (audit F6's own
#: worked example). Set to 1 for the looser reading "any record-linked partner is enough", under
#: which that example would still be stack 2.
_NAME_BASED_MIN_RECORD_CATEGORIES = 2
_EVIDENCE_ORDER = {REC: 3, INF: 2, NJ: 1, NO: 0}   # tie-break: the stronger evidence wins

# ATC-45 Helene placard severity -> honest PROPERTY-signal weight. Calibrated
# against the existing scale (generic distressed=10, code_enforcement=14,
# bankruptcy=18, probate=20): a Restricted placard (limited entry, real damage)
# sits just above generic distressed; an Unsafe red-tag (do-not-occupy, facing
# major repair/teardown) sits above code enforcement. Helene leads have only the
# PROPERTY category (stack=1) so they can never reach HOT on this alone — they
# only tier up to WARM when combined with absentee ownership + severity.
_HELENE_PLACARD_BASE = {"restricted": 12, "unsafe": 16, "destroyed": 20}


def _helene_signal(li: Listing) -> Optional[tuple[str, str, int]]:
    """Scaled distress signal for a Hurricane-Helene ATC-45 placard lead.

    Replaces the flat generic 'distressed' (10) with a weight graded by placard
    severity + damage % + how many structures on the parcel are damaged. Reads
    the raw['helene'] meta set by the dedup pass, else parses the description.
    Returns None for non-Helene leads.
    """
    if li.source != "counties_nc.asheville_helene":
        return None
    r = li.raw if isinstance(li.raw, dict) else {}
    meta = r.get("helene") if isinstance(r.get("helene"), dict) else {}
    desc = li.description or ""
    placard = str(meta.get("worst_placard") or "").lower()
    if not placard:
        m = re.search(r"Helene damage:\s*([A-Za-z]+)\s+placard", desc)
        placard = m.group(1).lower() if m else ""
    base = _HELENE_PLACARD_BASE.get(placard)
    if base is None:
        return None
    pct = meta.get("worst_damage_pct")
    if pct is None:
        p = re.search(r"placard\s*-\s*([0-9]+)%", desc)
        pct = float(p.group(1)) if p else 0.0
    try:
        pct = float(pct)
    except (TypeError, ValueError):
        pct = 0.0
    buildings = meta.get("damaged_buildings") or 1
    w = base
    if placard == "restricted" and pct >= 50:
        w += 2
    elif placard in ("unsafe", "destroyed") and pct >= 75:
        w += 3
    if isinstance(buildings, int) and buildings >= 3:
        w += 2  # a multi-structure damaged complex is a larger repair burden
    return (f"helene_{placard}", "PROPERTY", w)


# raw['storm_damage'] (the Helene damage-layer join, enrichment_helene_damage) grades
# damage on a ladder that spells the same severities several ways. Only structural damage
# with real repair burden is a seller-pressure signal; "affected", a green placard and
# minor damage are not. Weights sit on the same scale as the Helene placard table above so
# a placard lead and a joined-damage lead of the same severity score the same.
_STORM_DESTROYED = {"destroyed", "natural disaster - destroyed"}
_STORM_MAJOR = {"major damage", "major", "red", "natural disaster - major damage"}
_STORM_MODERATE = {"yellow", "natural disaster - inundated", "natural disaster - landslide"}


def _storm_signal(sd) -> Optional[tuple[str, str, int]]:
    """(name, category, weight) from raw['storm_damage'], or None below the bar."""
    if not isinstance(sd, dict):
        return None
    level = str(sd.get("damage_level") or sd.get("placard") or "").strip().lower()
    if level in _STORM_DESTROYED:
        w = 20
    elif level in _STORM_MAJOR:
        w = 16
        if sd.get("substantial_damage") is True:
            w += 3       # FEMA 50% rule: repair cost >= half the value forces a rebuild to code
    elif level in _STORM_MODERATE:
        w = 12
        if sd.get("substantial_damage") is True:
            w += 4
    else:
        return None
    return ("storm_damage", "PROPERTY", w)


# MLS lifecycle statuses that signal a seller who couldn't (or stopped trying
# to) move the property on the open market — a strong, fresh motivated-seller
# tell that often precedes a price drop or a quiet pre-foreclosure sale.
_DEAD_MLS_STATUSES = {"expired", "withdrawn", "cancelled", "canceled"}

# A listing sitting on-market past ~2x the local market-velocity months-of-
# inventory (MOI) is genuinely stale — buyers have passed on it at the current
# price for twice as long as the typical sell-through. We read MOI from the
# per-listing market_velocity block (enrichment_comps); fall back to a sane
# default when velocity could not be computed for the parcel's market.
_STALE_MOI_FALLBACK_MONTHS = 6.0
_STALE_MOI_MULTIPLIER = 2.0
# A price cut is only meaningful past noise (rounding, list re-keys). Require a
# real markdown vs the prior snapshot before it counts as a distress signal.
_PRICE_CUT_MIN_PCT = 0.04   # >=4% off the prior list price
_PRICE_CUT_MIN_ABS = 2500.0  # and at least $2.5k absolute


# Court-verified divorce: the FCCMS (SC) / eCourts (NC) party-name match stored in
# raw['divorce']. Until 2026-09-20 nothing read it (only the deed-derived
# relationship_signal reached the score), so 5,523 collected hits ranked nothing.
# Measured on those hits: 47% of the newest party cases are >15 years old and
# only 13% are within 3 years, so a flat weight would score settled decades-old
# divorces as motivation. A recent filing means marital property is being
# divided or sold; an old one is history. The match is by name only (no DOB or
# address), so weights sit below the property-evidenced divorce (15), the same
# way incarceration (8) is a low-confidence name-only signal. Attorney and
# guardian-ad-litem rows are the owner's NAME appearing as counsel, not the
# owner being divorced (45 hits were attorney-only collisions); they never count.
_DIVORCE_PARTY_ROLES = frozenset({"plaintiff", "defendant", "petitioner", "respondent"})
_DIVORCE_RECENT_YEARS = 3.0
_DIVORCE_WINDOW_YEARS = 5.0   # owner decision 2026-12-22 (was 7)
_DIVORCE_W_RECENT = 12
_DIVORCE_W_WINDOW = 6


def acquisition_date(r: dict) -> Optional[date]:
    """When the present owner took title: the newest recorded sale or deed date on the row
    (GIS last sale, the county deed reference, a deed-date attribute, the deed chain). None
    when the row carries none."""
    if not isinstance(r, dict):
        return None
    gis, ref, arc, dc = (r.get(k) if isinstance(r.get(k), dict) else {} for k in
                         ("gis", "county_deed_ref", "arcgis_distress", "deed_chain"))
    cands = [(gis.get("last_sale") or {}).get("date") if isinstance(gis.get("last_sale"), dict) else None,
             ref.get("date"), arc.get("DEEDDATE")]
    cands += [t.get("date") for t in dc.get("transfers") or [] if isinstance(t, dict)]
    got = [d for d in (to_date(c) for c in cands) if d]
    return max(got) if got else None


#: Owner decisions 2026-12-22 (docs/DPA_LEAD_RULES.md 2.8, Part 7 item 12): a divorce counts only
#: when it was filed AFTER the owner acquired the property and within _DIVORCE_WINDOW_YEARS, and
#: it is a modifier: it never qualifies a parcel that has no tax or title story (_STORY_SIGNALS,
#: applied in _score_group). A row with no acquisition date earns no divorce credit (held).
DIVORCE_HELD_NO_ACQUISITION = "divorce: no acquisition date on the row"
DIVORCE_HELD_BEFORE_ACQUISITION = "divorce: filed before the owner acquired the property"
DIVORCE_HELD_NO_STORY = "divorce: no tax or title story on the parcel"
#: distress_stack["absentee_unknown"]: why a stored absentee flag was not used.
ABSENTEE_UNKNOWN_NO_HOUSE_NUMBER = "owner address not comparable: lot has no street number"
RULE_MAILING_MUST_BE_USABLE = True
RULE_ABSENTEE_NEEDS_HOUSE_NUMBER = True


def absentee_situs(li: "Listing", om: dict) -> Optional[str]:
    """The situs the absentee flag was judged against: the one stored with the mailing, else the
    county GIS situs, else the row's own street address."""
    raw = li.raw if isinstance(li.raw, dict) else {}
    g = raw.get("gis") if isinstance(raw.get("gis"), dict) else {}
    return (om or {}).get("situs") or g.get("situs") or g.get("address") or li.street_address


def heir_roll_mailing(li: "Listing", om: dict) -> dict:
    """`om`, or a block built from the county heir roll's own mailing when `om` carries a mailing
    with no street line or box and raw['heir_estate'] has a usable one for the SAME owner (every
    word of owner_of_record and of the row's owner_name agree)."""
    if not om or not om.get("mailing") or usable_mailing_line(om):
        return om
    he = (li.raw or {}).get("heir_estate")
    if not isinstance(he, dict) or not mailing_usable(he.get("mailing")):
        return om
    words = lambda v: sorted(re.findall(r"[A-Z0-9]+", str(v or "").upper()))
    if not words(li.owner_name) or words(he.get("owner_of_record")) != words(li.owner_name):
        return om
    mail = he["mailing"]
    flag, _why = absentee_reason(absentee_situs(li, om), mail, li.city, li.zip_code, li.state)
    return {"mailing": mail, "absentee": flag, "source": "heir_estate",
            "out_of_state": bool(other_state_code({"mailing": mail}, li.state, absentee_situs(li, om),
                                                  li.street_address))}


def mailed_to_the_property(li: "Listing", om: dict) -> bool:
    """True when the current rule reads the mailing as the property itself, whatever flag was
    stored with it. It only clears a flag: it never sets one."""
    return absentee_reason(absentee_situs(li, om), om.get("mailing"), li.city, li.zip_code, li.state)[0] is False


def absentee_comparable(li: "Listing", om: dict) -> bool:
    """A mailing address can be compared with the property only when the situs has a real house
    number (models.addr_has_house_number: a missing situs, a bare road name and a leading 0 do
    not count)."""
    from .models import addr_has_house_number
    return addr_has_house_number(absentee_situs(li, om))
DIVORCE_HELD_SUFFIX = "divorce: the party shares the owner's name but not the suffix (JR, SR ...)"
RULE_DIVORCE_FULL_NAME = True
PROBATE_HELD_NO_ROLL_DATA = "probate: heir-roll tag with no heir-roll data on the row"
RULE_HEIR_TAG_NEEDS_ROLL_DATA = True
RELATIONSHIP_HELD_NO_PROPERTY = "probate or divorce: the row has no parcel and no address; a locating fact, not a score"
RELATIONSHIP_SIGNALS = frozenset({"probate", "probate_notice", "probate_deed", "divorce"})
#: Switch, so the rule can be dry-run alone.
RULE_RELATIONSHIP_NEEDS_A_PROPERTY = True


def divorce_held_reason(r: dict, today: Optional[date] = None, owner_name: Optional[str] = None) -> Optional[str]:
    """Why a divorce that passes the name and date tests still earns nothing, else None."""
    if _divorce_signal(r, today=today, owner_name=owner_name, _dates_only=True) is None:
        return None
    acq = acquisition_date(r)
    if acq is None:
        return DIVORCE_HELD_NO_ACQUISITION
    if _divorce_signal(r, today=today, owner_name=owner_name) is None:
        return DIVORCE_HELD_BEFORE_ACQUISITION
    return None


def _suffix_agrees(owner_name: Optional[str], parties) -> bool:
    """The owner and the caption's party of the same first and last name carry the same
    generational suffix (JR, SR, II ...), or neither carries one. A father and son share every
    other part of the name."""
    from .name_normalize import _FL_SUFFIXES, owner_last_first_middle
    parts = owner_last_first_middle(owner_name)
    if not parts:
        return False
    last, first = parts[0], parts[1]
    toks_of = lambda t: re.sub(r"[^A-Za-z ]", " ", str(t or "")).upper().split()  # noqa: E731
    own = {t for t in toks_of(owner_name) if t in _FL_SUFFIXES}
    for side in re.split(r"\bv(?:s|ersus)?\b\.?", str(parties or ""), flags=re.I):
        toks = toks_of(side)
        core = [t for t in toks if t not in _FL_SUFFIXES]
        if len(core) >= 2 and core[0] == first and core[-1] == last:
            if {t for t in toks if t in _FL_SUFFIXES} == own:
                return True
    return False


def _divorce_signal(r: dict, today: Optional[date] = None, owner_name: Optional[str] = None, *,
                    _dates_only: bool = False, _suffix_rule: bool = True) -> Optional[tuple[str, str, int]]:
    """(name, category, weight) from raw['divorce'], or None. A case row with no
    role is kept (role unknown); a row whose role is not a party role is skipped.

    Fixed 2026-10-02: used to score any hit that was not a PROVEN middle-initial
    conflict, which let 'unverified' hits (46% of all hits -- no middle initial
    on one side, so nothing corroborates the match either way) through
    uncorroborated. A live population-scale check against SC's own court index
    found 0% real matches at n=58/5,052. Tightened to require a POSITIVE
    middle-initial agreement (`party_middle_verdict(...) == "agrees"`), matching
    enrichment_sc_divorce._apply's own gate on distress_stack.categories and
    this project's established convention for a common-name, thin-match signal
    (name_normalize.party_middle_verdict, also applied today to jail_booking_new
    and the SC-divorce enricher itself). A row whose owner_name is not even
    passed in (pre-this-fix callers, if any remain) still gets no signal,
    same fail-closed direction as before.
    """
    dv = r.get("divorce")
    if not isinstance(dv, dict) or not dv.get("case_count"):
        return None
    cases = [c for c in (dv.get("cases") or []) if isinstance(c, dict)]
    all_parties = [c.get("parties") for c in cases]
    if party_middle_verdict(owner_name, all_parties) != "agrees":
        return None
    newest: Optional[date] = None
    acq = None if _dates_only else acquisition_date(r)
    for c in cases:
        role = str(c.get("role") or "").strip().lower()
        if role and role not in _DIVORCE_PARTY_ROLES:
            continue
        # Fixed 2026-12-22: the date used to come from the newest case of ANY person on the
        # row. A common-name owner carries other people's cases too, so someone else's recent
        # divorce dated the signal (370 of 2,370 scoring rows). Only the owner's own case
        # counts: see name_normalize.caption_case_agrees, which also refuses an initial-only
        # agreement when the row's cases name several people.
        if not caption_case_agrees(owner_name, c.get("parties"), all_parties):
            continue
        if _suffix_rule and RULE_DIVORCE_FULL_NAME and not _suffix_agrees(owner_name, c.get("parties")):
            continue                      # same name, different suffix: father and son
        # to_date reads ISO and the US MM/DD/YYYY form the NC eCourts hits carry; the
        # ISO-only parse that stood here scored every NC hit 0 without saying so (F6).
        d = to_date(c.get("filed_date"))
        if d is None:
            continue
        if not _dates_only and (acq is None or d < acq):
            continue                      # filed before the owner took title, or no title date
        if newest is None or d > newest:
            newest = d
    if newest is None:
        return None
    age_years = ((today or date.today()) - newest).days / 365.25
    if age_years <= _DIVORCE_RECENT_YEARS:
        return ("divorce", "LIFE_EVENT", _DIVORCE_W_RECENT)
    if age_years <= _DIVORCE_WINDOW_YEARS:
        return ("divorce", "LIFE_EVENT", _DIVORCE_W_WINDOW)
    return None


def _mls_fields(li: Listing) -> dict:
    """Pull the raw MLS lifecycle fields HomeHarvest persists, regardless of
    which scraper wrote them. homeharvest.py writes raw['homeharvest'];
    homeharvest_distressed.py writes raw['distressed']. Both carry the same
    mls_status / list_date / days_on_mls trio."""
    raw = li.raw if isinstance(li.raw, dict) else {}
    for sub in ("homeharvest", "distressed"):
        block = raw.get(sub)
        if isinstance(block, dict) and (
            block.get("mls_status") is not None
            or block.get("days_on_mls") is not None
        ):
            return block
    return {}


# signal -> (category, weight). Categories: FINANCIAL / SALES / LEGAL /
# LIFE_EVENT / PROPERTY. Weight ~ motivation strength.
#
# FINANCIAL holds the whole ENFORCEMENT CHAIN (lis pendens, foreclosure sale, sheriff sale,
# court sale, upset bid, tax sale) so one event seen at two steps is one category. SALES is
# for market symptoms of a seller who could not sell (MLS withdrawn or stale, price cut,
# partition) plus REO and auction when no enforcement record sits beside them.
_LISTING_TYPE_SIGNAL = {
    "foreclosure_sale": ("FINANCIAL", 30),
    "lis_pendens": ("FINANCIAL", 28),
    "sheriff_sale": ("FINANCIAL", 25),   # was SALES: it is the execution of the foreclosure (F5)
    "tax_sale": ("FINANCIAL", 30),       # a SCHEDULED sale; a standing delinquent roll is 20 (F10)
    "tax_lien": ("FINANCIAL", 20),
    "auction": ("SALES", 18),
    "reo": ("SALES", 15),
    "distressed": ("PROPERTY", 10),
    "probate_notice": ("LIFE_EVENT", 20),
    # Listing types that reached the board and were never scored (F11). Weights follow the
    # nearest neighbour already on the scale.
    "divorce_notice": ("LIFE_EVENT", 15),     # same as the deed-evidenced divorce
    "estate_lead": ("LIFE_EVENT", 20),        # same as probate
    "hoa_sale": ("FINANCIAL", 25),            # a lien foreclosure with a sale date
    "bankruptcy": ("LEGAL", 18),              # only once the filing is tied to a property
    "elderly_disabled": ("LIFE_EVENT", 8),    # an attribute, weighted like senior_exemption
    "tax_sale_overage": ("FINANCIAL", 15),    # money owed to the former owner, a lower bar
    # court_signals audit 2026-10-09: a claim of lien (contractor, supplier, HOA) docketed with the
    # clerk. Not a lis pendens (28): a claim against the owner with no action pending about the
    # property. Weighted under recorded_debt; name-only evidence (_type_evidence), so it never
    # completes a stack or makes a row record-linked for the HOT gate.
    "lien_claim": ("FINANCIAL", 10),
    "state_lien": ("FINANCIAL", 10),   # a lien on the person, weighted as any other lien
}
_TAX_SALE_STANDING_ROLL_WEIGHT = 20   # a delinquent roll with no upcoming sale date = tax_lien (F10)
#: listing types an NC Judgment Search hit becomes (court_record_ended governs their type signal)
_COURT_JUDGMENT_TYPES = frozenset({"lis_pendens", "divorce_notice", "tax_lien", "distressed",
                                   "lien_claim"})

def evidence_of(ds: dict, signal: str) -> str:
    """Evidence class of one signal on a published `distress_stack`. `record` is the default and
    is NOT stored (the stack ships in full on the slim board and most signals are records), so an
    absent entry means record."""
    ev = ds.get("evidence") if isinstance(ds, dict) else None
    return (ev or {}).get(signal, REC)


#: name -> category, for readers that only have signal names (the lead-signals chip).
SIGNAL_CATEGORY = {
    "foreclosure_sale": "FINANCIAL", "lis_pendens": "FINANCIAL", "sheriff_sale": "FINANCIAL",
    "tax_sale": "FINANCIAL", "tax_lien": "FINANCIAL", "tax_lien_chronic": "FINANCIAL",
    "hoa_sale": "FINANCIAL", "tax_sale_overage": "FINANCIAL", "court_sale": "FINANCIAL",
    "upset_bid": "FINANCIAL", "recorded_debt": "FINANCIAL", "str_permit_lapsed": "FINANCIAL",
    "deferral_rollback": "FINANCIAL", "lien": "FINANCIAL", "builder_distress": "FINANCIAL",
    "judgment_lien": "FINANCIAL", "lien_claim": "FINANCIAL", "state_lien": "FINANCIAL",
    "auction": "SALES", "reo": "SALES", "mls_withdrawn_expired": "SALES",
    "stale_on_market": "SALES", "price_cut": "SALES", "partition": "SALES",
    "distressed": "PROPERTY", "code_enforcement": "PROPERTY", "distressed_condition": "PROPERTY",
    "storm_damage": "PROPERTY", "vacant_structure": "PROPERTY", "vacant_lot": "PROPERTY",
    "helene_restricted": "PROPERTY", "helene_unsafe": "PROPERTY", "helene_destroyed": "PROPERTY",
    "probate": "LIFE_EVENT", "probate_notice": "LIFE_EVENT", "probate_deed": "LIFE_EVENT",
    "estate_lead": "LIFE_EVENT", "divorce": "LIFE_EVENT", "divorce_notice": "LIFE_EVENT",
    "senior_exemption": "LIFE_EVENT", "elderly_disabled": "LIFE_EVENT", "life_estate": "LIFE_EVENT",
    "bankruptcy": "LEGAL", "bankruptcy_stay": "LEGAL", "incarceration": "LEGAL",
}

#: The enforcement chain. When any of these is present on a parcel, an REO or auction listing
#: on the same parcel is the OUTCOME of it (the bank now holds the property, or it is being
#: auctioned), not a second, independent kind of distress.
_ENFORCEMENT_CHAIN = frozenset({
    "foreclosure_sale", "lis_pendens", "court_sale", "sheriff_sale", "upset_bid",
    "hoa_sale", "tax_sale",
})
#: Signals that a bidder acts on (as opposed to an owner-outreach lead). Title risk matters
#: for these (F18) and they define the foreclosure lane (F7).
_BIDDER_SIGNALS = frozenset({"foreclosure_sale", "auction", "sheriff_sale", "hoa_sale",
                             "court_sale", "upset_bid"})
_LANE_KINDS = frozenset({"foreclosure_sale", "auction", "sheriff_sale", "court_sale", "upset_bid"})
_LANE_WINDOW_DAYS = 30
#: Types whose row carries a scheduled sale, so a sale date in the past means the event is over.
_SALE_LIFECYCLE_TYPES = frozenset({"foreclosure_sale", "sheriff_sale", "auction", "hoa_sale",
                                   "tax_sale", "lis_pendens"})
#: Days after the sale date at which an ended sale stops counting: a board convention, not law
#: (state_law.SCORE_STALE_GRACE_DAYS; SC tax-sale redemption is handled separately).
_STALE_GRACE_DAYS = SCORE_STALE_GRACE_DAYS
_STALE_GRACE_DEFAULT = 7
_SC_REDEMPTION_DAYS = SC_TAX_REDEMPTION_DAYS

# listing_type "distressed" is a catch-all: 31 sources emit it. Most are real evidence that the
# building or lot is in bad shape (code enforcement, condemned, vacant, storm damage, failing
# HUD inspection). These are not. Each is a record ABOUT the parcel or a program, not a sign
# the owner is under pressure, and giving them a PROPERTY category let them complete a stack
# of two (audit 2026-09-21: 645 of the 1,646 HOT leads were New Hanover demolition permits).
# They still ship on the board and in the dashboard as context; they just add no score.
# A parcel with real poor-condition evidence still gets PROPERTY through raw['distressed'].
_CONTEXT_ONLY_DISTRESSED_SOURCES = frozenset({
    # a demolition permit is the owner (or a developer) tearing a structure down, not a bad building
    "new_hanover_demolition_permits",
    # environmental and dam registries: regulated facilities, mostly commercial, not owner pressure
    "nc_ust_incidents", "sc_ust_registry", "nc_dam_safety", "nc_inactive_hazardous",
    "sc_des_brownfields", "sems", "acres",
    # 2026-10-01 Pattern-A sweep: nc_land_use_restrictions is the FOURTH registry in
    # state_contamination.py's own REGISTRIES tuple -- the sibling of nc_ust_incidents/
    # nc_dam_safety/nc_inactive_hazardous right above, built from the exact same file,
    # the exact same Registry() shape, and the exact same "WHY THIS IS A DISTRESS
    # SIGNAL" framing in the module docstring ("A recorded restriction that runs with
    # the land" -- a legal encumbrance on the deed, not a measured fact about the
    # building's physical condition). It was present in the tuple from the start but
    # missing from this set, so it alone of the four kept scoring a full-confidence
    # PROPERTY signal off a land-use-restriction filing.
    "nc_land_use_restrictions",
    # federal contract and listing records with no condition evidence
    "hud_section8_contracts", "crexi_multifamily",
    # 2026-10-04 (national.* extraction-completeness audit, batch 15):
    # fdic_failed_banks retyped reo -> distressed the same day (a bank
    # failure is a leading indicator for REO inventory 6-12 months out, not
    # evidence about this specific structure's condition today -- see that
    # scraper's module docstring). Same reasoning as hud_section8_contracts/
    # crexi_multifamily just above: a federal regulatory record with zero
    # condition evidence for the property itself.
    "fdic_failed_banks",
    # hazard-zone and program context
    "fema_disasters", "hendersonville_flood_zone_structures", "buncombe_hmgp_buyout",
    # 2026-10-01 per-source audit (zombie_properties.py): a "zombie property" is a
    # DERIVED case-status inference -- a lis pendens >12 months old with no sale and
    # no terminal disposition -- not a measured observation of the building's
    # physical condition. zombie_properties.model_copy()s the underlying lis-pendens
    # Listing and only overwrites listing_type to "distressed", so every one of its
    # raw fields (relationship_signal, recorded_debt, etc.) survives into the
    # zombie row too; those already score their own FINANCIAL/LIFE_EVENT signal from
    # the same underlying facts. Letting the derived "distressed" type ALSO grant a
    # full-confidence PROPERTY signal is exactly the stack-of-two fabrication this
    # exclusion set exists to prevent (same bug class as greenville_hard_distress.py,
    # HANDOFF item 14) -- a stalled case is a FINANCIAL/procedural fact, not evidence
    # the structure itself is in bad shape.
    "zombie_properties",
})

# Sources whose rows carry a listing type that does not say what the record is (audit F10 and
# the A3 follow-up). The override decides the signal by the source's real meaning, so the
# rows already on the board score correctly without waiting for a re-scrape; the scrapers
# are retyped too, and once they are the type table above gives the same answer.
#   mcdowell_probate       a GIS owner-of-record flagged DECEASED: a probate/heir lead
#   greenville_mie_adverts a Master-in-Equity foreclosure advert: a foreclosure record
_SOURCE_OVERRIDE = {
    "mcdowell_probate": ("estate_lead", "LIFE_EVENT", 20, REC),
    "greenville_mie_adverts": ("lis_pendens", "FINANCIAL", 28, REC),
    # 2026-10-07: a docketed NC money judgment (counties_nc.nc_ecourts_lis_pendens.judgment_lien)
    # is a lien on the debtor's real property in that county (NCGS 1-234). Weighted like
    # recorded_debt: a real recorded debt, usually consumer, with no sale in motion.
    "judgment_lien": ("judgment_lien", "FINANCIAL", 12, REC),
}

#: Sources whose `sale_date` is really a lien FILING date, not an auction. scripts/ingest_all.py
#: maps filing_date -> sale_date so a LiensNC row survives the dateless filter, and nc_sos_ucc
#: does the same with the UCC filing. The date says nothing about an event that can end, so no
#: lifecycle rule (sale passed, upset-bid window, days to event, foreclosure lane) may read it.
#: One set, shared by the scorer, the board-quality pass and the upset-bid enricher.
FILING_DATE_SOURCES = frozenset({"liensnc", "nc_sos_ucc"})
#: Listing types for which `sale_date` IS an event date. (`court_sale` is a status a docket
#: lookup stamps on these rows, see `sale_date_is_event`.)
SALE_EVENT_TYPES = frozenset({"foreclosure_sale", "auction", "sheriff_sale", "tax_sale",
                              "hoa_sale", "lis_pendens"})

#: Listing types the owner scopes to the 18 footprint counties (main._FLIP_LISTING_TYPES; a test pins
#: the two together). Every other type is a distressed lead, in scope anywhere in NC and SC.
FLIP_TYPES = frozenset({"foreclosure_sale", "auction", "sheriff_sale", "hoa_sale", "reo"})
#: raw['scope'] value the data-quality pass stamps on a flip whose county is outside the footprint
#: (owner rule 2026-09-15: "if its a flip, its only in the counties we talked about"). The row still
#: ships; the scorer takes it out of HOT and WARM.
OUT_OF_FOOTPRINT = "flip_outside_footprint"

#: Slugs whose 'distressed' rows come from listing-description keywords, not from a record.
_KEYWORD_DISTRESSED_SLUGS = frozenset({"distressed", "homeharvest_distressed", "homeharvest"})
_FLC_RE = re.compile(r"(^|_)flc(_|$)|forfeited_land")
#: A raw sale date some sources keep only inside their own block (the resolved Greenville
#: adverts null the structured sale_date on purpose, so they stay in the active pool).
_RAW_SALE_DATE_FALLBACKS = (("greenville_mie", "sale_date"),)


def _slugs(li: Listing) -> list[str]:
    return [p for p in str(li.source or "").split(".") if p]


def _ltype(li: Listing) -> str:
    lt = li.listing_type
    return lt.value if hasattr(lt, "value") else str(lt or "")


def sale_date_is_event(li: Listing) -> bool:
    """Is `li.sale_date` the date of a sale or auction? Only for a sale-type lead
    (SALE_EVENT_TYPES, or a row a court lookup stamped with a sale notice), and never for a
    source whose `sale_date` is a lien filing date (FILING_DATE_SOURCES). A LiensNC row typed
    tax_lien with a filing date 31 days back must not read as "sale passed"."""
    if any(p in FILING_DATE_SOURCES for p in _slugs(li)):
        return False
    if _ltype(li) in SALE_EVENT_TYPES:
        return True
    r = li.raw if isinstance(li.raw, dict) else {}
    return r.get("court_sale_status") in ("sale_noticed", "sold_unconfirmed")


def flip_outside_footprint(li: Listing) -> bool:
    """A stamped flip-type lead outside the 18 footprint counties. A stamp on a distressed-type
    row (a real tax delinquency in a coastal county, say) does not apply: distressed leads are in
    scope anywhere, so only a flip is capped."""
    r = li.raw if isinstance(li.raw, dict) else {}
    return r.get("scope") == OUT_OF_FOOTPRINT and _ltype(li) in FLIP_TYPES


#: A demolition permit is current distress only while it is open or recent. docs/DPA_LEAD_RULES.md
#: lists demolition as a supporting fact and sets NO age; 24 months is our choice, pending the
#: owner. A completed older permit adds no score and the parcel may be vacant land now
#: (2026-12-23: 106 Mecklenburg parcels were WARM on a tax balance plus a permit completed
#: between 2008 and 2024; the source reads every feed all-time).
PERMIT_SOURCES = frozenset({"nc_metro_demolition_permits"})
PERMIT_OPEN_STATUSES = frozenset({"issued", "active", "permit issued", "in plan check"})
PERMIT_RECENT_DAYS = 730
RULE_PERMIT_OPEN_OR_RECENT = True


def permit_is_current(li: Listing, today: date) -> tuple[bool, str]:
    """(scores, the fact to show when it does not). Open status, or latest permit date within
    PERMIT_RECENT_DAYS. A permit block with no date and no open status does not score."""
    r = li.raw if isinstance(li.raw, dict) else {}
    dp = r.get("demolition_permit") if isinstance(r.get("demolition_permit"), dict) else {}
    permits = [p for p in (dp.get("permits") or []) if isinstance(p, dict)]
    if any(str(p.get("status") or "").strip().lower() in PERMIT_OPEN_STATUSES for p in permits):
        return True, ""
    latest = str(dp.get("latest_date") or max((str(p.get("date") or "") for p in permits), default=""))[:10]
    try:
        if (today - date.fromisoformat(latest)).days <= PERMIT_RECENT_DAYS:
            return True, ""
    except ValueError:
        latest = ""
    return False, (f"demolition completed on {latest}: parcel may be vacant land" if latest
                   else "demolition permit with no date or open status: parcel may be vacant land")


#: distress_stack["mailing_set_aside"]: a permit row's mailing block names the owner at permit
#: time (2008 to 2025 on the metro feeds), so it says nothing about where today's owner lives.
#: It feeds absentee, out-of-state and contactable only when that owner agrees with the parcel
#: record's owner on the same row (parent decision 2026-12-23).
PERMIT_MAILING_SET_ASIDE = "permit-time owner's mailing not used: owner not confirmed against the parcel record"
RULE_PERMIT_MAILING_NEEDS_CONFIRMED_OWNER = True
_NAME_NOISE = frozenset({"AND", "THE", "JR", "SR", "II", "III", "IV", "ETAL", "ET", "AL", "HEIRS", "ESTATE", "OF", "TRUSTEE"})


def _name_tokens(s) -> frozenset:
    return frozenset(t for t in re.sub(r"[^A-Z0-9 ]", " ", str(s or "").upper()).split()
                     if len(t) > 1 and t not in _NAME_NOISE)


def permit_mailing_usable(li: Listing, om: dict) -> bool:
    """False for a permit-source row whose mailing owner is not the parcel record's owner."""
    if not any(p in PERMIT_SOURCES for p in _slugs(li)):
        return True
    r = li.raw if isinstance(li.raw, dict) else {}
    permit_owner = _name_tokens((om or {}).get("owner"))
    if len(permit_owner) < 2:
        return False
    for blk, field in (("gis_attrs_full", "full_owner_name"), ("gis_attrs", "owner_name"),
                       ("parcel_cache", "owner"), ("gis", "owner")):
        b = r.get(blk)
        rec = _name_tokens(b.get(field)) if isinstance(b, dict) else frozenset()
        if len(rec) >= 2 and (rec <= permit_owner or permit_owner <= rec):
            return True
    return False


def _context_only_distressed(li: Listing) -> bool:
    """True for a 'distressed'-typed record that says nothing about the owner's distress."""
    slug = str(li.source or "").rsplit(".", 1)[-1]
    # county-owned inventory: the owner is the county, there is no one to be motivated
    return slug in _CONTEXT_ONLY_DISTRESSED_SOURCES or slug.endswith("_county_owned")


def _is_liensnc(li: Listing) -> bool:
    """LiensNC rows are construction lien-agent filings (46,989 rows typed tax_lien): a notice
    that building work is under way, not owner distress. A tax_lien 20 plus the absentee bonus
    reached the WARM line by itself, which made this one source 52% of all WARM leads
    (audit A8). Context-only regardless of the listing type it carries."""
    return "liensnc" in _slugs(li)


#: A delinquent county property-tax balance under this is a payment shortfall or an interest-only
#: residue, not financial pressure on the owner, so a standing tax-roll row (`is_standing_tax_roll_row`)
#: earns no financial credit for it. The floor is the verification registry's own de minimis
#: (`_tax_common.DE_MINIMIS`, "a confirmed balance under this is real but trivial (a payment
#: shortfall)"), not a new number. Measured on the 2026-10-07 pre_publish checkpoint (56,905
#: standing tax_lien roll rows with a known amount, by the largest amount the row carries): 1,478
#: under $10, 3,617 under $25, 6,253 under $50, 10,365 under $100, 18,120 under $250; Rutherford's
#: two rolls hold 444 of the 3,617 under $25 and 1,690 of the 10,365 under $100 (its roll is full of
#: small balances, e.g. $6.65 and $59.34). The 3,617 under $25 were 87 HOT, 775 WARM, 2,755 COLD.
#: The row stays on the board as context; only the credit goes. 2,742 roll rows carry no amount at
#: all and are not touched.
TRIVIAL_TAX_BALANCE = DE_MINIMIS


def _tax_roll_amount(li: Listing, r: dict) -> Optional[float]:
    """The largest tax amount a row carries: its tax_owed balance, an amount_owed that is the tax
    balance (labelled tax_owed, or `judgment` on a roll row), or its judgment_amount (a roll
    scraper's promoted amount). The largest, so a principal-only balance beside a total that
    includes interest is never read as trivial. None when the row carries none."""
    vals = []
    to = r.get("tax_owed")
    if isinstance(to, dict):
        vals.append(to.get("balance"))
    ao = r.get("amount_owed")
    if isinstance(ao, dict) and ao.get("source") in ("tax_owed", "judgment"):
        vals.append(ao.get("value"))
    vals.append(getattr(li, "judgment_amount", None))
    nums = [float(v) for v in vals if isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0]
    return max(nums) if nums else None


def trivial_tax_roll(li: Listing) -> bool:
    """A standing county tax-roll row whose whole balance is under TRIVIAL_TAX_BALANCE. A row with
    no known amount is not trivial (nothing to measure), and neither is a lien or judgment from
    another source (`is_standing_tax_roll_row`), a scheduled tax sale, or a row whose credit
    rests on something else."""
    if not is_standing_tax_roll_row(li):
        return False
    amt = _tax_roll_amount(li, li.raw if isinstance(li.raw, dict) else {})
    return amt is not None and amt < TRIVIAL_TAX_BALANCE


#: Sources whose opening_bid IS the published tax balance. Everywhere else it is something else and
#: must not be read as tax owed: a last deed sale price (York's rows stored before 2026-12-23, often
#: $1), a county's asking price for forfeited land, an auction or upset bid, a list price, or a value
#: another row's merge put there. A new source is added only after reading what its column means.
OPENING_BID_IS_TAX_OWED = frozenset({
    "counties_sc.charleston_delinquent_tax",     # "Total Due" of the delinquent list
    "counties_sc.charleston_tax_sale_xlsx",      # "TOTAL DUE"
    "counties_sc.spartanburg_flc",               # total tax due
})


def _tax_sale_amount(li: Listing) -> Optional[float]:
    """The largest amount a tax_sale row states: the roll amounts (_tax_roll_amount), or its opening
    bid where the source publishes the amount owed there (OPENING_BID_IS_TAX_OWED). None when the
    row states none."""
    vals = [_tax_roll_amount(li, li.raw if isinstance(li.raw, dict) else {})]
    ob = getattr(li, "opening_bid", None) if li.source in OPENING_BID_IS_TAX_OWED else None
    if isinstance(ob, (int, float)) and not isinstance(ob, bool) and ob > 0:
        vals.append(float(ob))
    return max((v for v in vals if v is not None), default=None)


def trivial_tax_sale(li: Listing, today: Optional[date] = None) -> bool:
    """TRIVIAL_TAX_BALANCE for a tax_sale row with no sale event of its own (no sale date, no open
    upset bid, no redemption deadline: a delinquent list typed tax_sale). A row with a sale event
    is a foreclosure stage, where the dollar amount does not gate (DPA_LEAD_RULES 1.2)."""
    if _ltype(li) != "tax_sale" or other_lien_listing(li):
        return False
    r = li.raw if isinstance(li.raw, dict) else {}
    if (_sale_date_of(li, r) is not None or _upset_open(r.get("upset_bid"), today or date.today())
            or getattr(li, "redemption_deadline", None) or r.get("redemption_deadline")):
        return False
    amt = _tax_sale_amount(li)
    return amt is not None and amt < TRIVIAL_TAX_BALANCE


#: Reported, not acted on: the row keeps the score it would have had.
TAX_SALE_NO_AMOUNT = "tax_sale_no_amount"


def tax_sale_amount_missing(active: list[Listing]) -> bool:
    """The parcel has a tax_sale row and no tax_lien or tax_sale row on it states any amount.
    County-held inventory (nobody owes on it) and another lien's row are not counted."""
    rows = [li for li in active if _ltype(li) in ("tax_lien", "tax_sale") and not other_lien_listing(li)]
    return (any(_ltype(li) == "tax_sale" and not _is_county_owned_inventory(li) for li in rows)
            and all(_tax_sale_amount(li) is None for li in rows))


#: BROADCAST FAULT, found 2026-12-22: one Guilford parcel's whole PTS Cloud tax record (parcel
#: 179688: owner, bill, mailing, tax year, balance 1,105.95) was patched onto 11,029 rows of that
#: source through a shared "url:" dedupe key. Those rows' own owner and county are real; the tax
#: record on them is a stranger's, so neither its amount nor its years say anything about the row.
#: (source block name, the parcel the record really belongs to)
BROADCAST_TAX_RECORDS = frozenset({("nc_ptscloud_delinquent_tax", "179688")})
#: source block name -> the field in it that names the county the record is for
TAX_BLOCK_COUNTY_FIELDS = {"nc_ptscloud_delinquent_tax": "tenant"}


def _county_word(value) -> str:
    return re.sub(r"[^a-z]", "", str(value or "").lower().replace("county", ""))


TAX_HELD_FOREIGN_RECORD = "tax record belongs to another parcel (broadcast fault 2026-12-22)"


def tax_record_is_foreign(li: Listing) -> bool:
    """The row's tax block is the broadcast copy of another parcel's record: no tax credit, no
    years, no amount, until the source's own record for the row is rebuilt."""
    raw = li.raw if isinstance(li.raw, dict) else {}
    own = re.sub(r"[^0-9a-z]", "", str(li.parcel_id or "").lower())
    for block, parcel in BROADCAST_TAX_RECORDS:
        b = raw.get(block)
        if isinstance(b, dict) and str(b.get("parcel") or "").strip() == parcel and own != parcel:
            return True
    # General test: the record names another COUNTY than the row's. (A different owner NAME is
    # not a fault: 497 of 587 such rows hold the right parcel number, the roll just bills another
    # name; that is recorded as a fact elsewhere, never held here.)
    row_county = _county_word(li.county)
    for block, field in TAX_BLOCK_COUNTY_FIELDS.items():
        b = raw.get(block)
        if isinstance(b, dict) and row_county and _county_word(b.get(field)) not in ("", row_county):
            return True
    return False


def tax_not_yet_late(li: Listing, today: Optional[date] = None) -> bool:
    """The row's ONLY unpaid property-tax bill is one that is not late yet: the current levy, before
    its delinquent date (tax_calendar: NC January 6, SC January 16 of the next year). Owner and
    attorney rule, 2026-10-07: that is not a delinquency, so the row earns no tax credit, the same
    way a trivial balance earns none (TRIVIAL_TAX_BALANCE). It stays on the board as context
    (raw['tax_not_yet_late']). A row with an older unpaid year keeps its credit, and another lien's
    row (an SC DEW / DOR lien, a LiensNC filing, an eCourts judgment) is never one.
    enrichment_tax_owed.tax_not_yet_late has the evidence rule."""
    if other_lien_listing(li):
        return False
    if _tax_not_yet_late_raw(li.raw if isinstance(li.raw, dict) else {}, li.state, li.county,
                             li.source, today):
        return True
    # The intake guard reads one more kind of evidence: a bill year carried in an account number
    # (Greenville's unpaid-tax layer, ACCTNO "2026..."). Those rows were on the board before the
    # guard existed and kept their credit until 2026-12-22; same rule, same answer now.
    try:
        from . import tax_ingest_guard as _guard
        return _guard.verdict(li, today) == "not_yet_due"
    except Exception:  # noqa: BLE001 - a row the guard cannot read is judged by the rule above
        return False


#: The 2-year threshold and the 5-year caution are the owner's decisions of 2026-12-22; the
#: numbers and their legal caveat live in tax_calendar.
from .tax_calendar import TAX_CAUTION_YEARS, TAX_LEAD_MIN_COMPLETED_YEARS  # noqa: E402
from .tax_calendar import levy_year_is_delinquent as _cal_late  # noqa: E402
from .tax_calendar import YEAR_RULE_STATES, year_is_completed as _year_is_completed  # noqa: E402
TAX_CAUTION_TEXT = "check equity and occupancy"
JAIL_NAME_ONLY_HELD = "jail roster name only: not a property, nothing scores"
INCARCERATION_LOCATING_ONLY = "incarceration: county agrees; a locating fact, not a score"
TAX_LABELS = {"not_due": "tax_bill_not_due", "one_year_late": "tax_one_year_late"}
#: tax_lien / tax_sale and the two types a tax_lien row is moved to while it is not a lead
#: (models.ListingType; scripts/tax_label_sync.py). The last two are in no signal table.
_TAX_ROW_TYPES = frozenset({"tax_lien", "tax_sale", *TAX_LABELS.values()})

#: Delinquent ROLLS whose rows list every unpaid levy year, so "one year" means one year.
#: Measured on the central board 2026-12-22: each has 8% or more of its dated rows at two or
#: more years (qPayBill 21%, PTS Cloud 30%, ITS 30%, Rowan 36%, Greenwood 43%). A source outside
#: this set shows one levy at a time (a yearly newspaper lien ad, a single "tax year" column:
#: Mecklenburg 3%, the lien ads under 1%, Cumberland, Iredell, Rutherford and Charleston 0%), so
#: a row showing one late year there may owe more: its count is UNKNOWN and the row keeps its
#: credit rather than being guessed down. Sale and suit sources (upset bids, a tax-foreclosure
#: firm's list, forfeited land) are left out on purpose: they are events, not year counts.
#: A county-site verification counts for any source.
YEAR_ENUMERATING_SOURCES = frozenset({
    # Hand-checked against each scraper's code and live source on 2026-12-22 (the source
    # classification table, FULL HISTORY). Measured-only candidates not yet hand-checked are
    # left out, so their one-year rows stay unknown: york, spartanburg, sc_catalis, transylvania,
    # union, johnston crosswalk, nc_mitchell, nc_county_csv, the Buncombe and Greenville ArcGIS
    # layers. Cherokee writes no year of its own (its counts were borrowed across a parcel).
    "counties.multi_year_delinquent_tax",
    "counties_nc.nc_its_public_tax", "counties_nc.nc_ptscloud_delinquent_tax",
    "counties_nc.rowan_delinquent_tax",
    "counties_sc.berkeley_paystar_tax", "counties_sc.dorchester_billtrax_delinquent_tax",
    "counties_sc.greenville_delinquent_tax", "counties_sc.greenville_tax_distress",
    "counties_sc.greenwood_corebtpay_delinquent_tax", "counties_sc.pickens_delinquent_parcels",
    "counties_sc.qpaybill_delinquent_roll",
    # counties_nc.nc_columbus_tax: added 2026-12-22. Hermes (whose lane the live
    # secure.webtaxpay.com page is) cross-checked 10 accounts from the bulk file this backfill
    # landed against the county's own tax-card pages live; all 10 agreed on every unpaid year.
    # The bulk file itself lists each unpaid bill-year per account (own_parcel-bound
    # multi_year_delinquent_tax block), same evidentiary shape as the other FULL HISTORY
    # sources above.
    "counties_nc.nc_columbus_tax",
    # counties_nc.burke_wildfire_tax, counties_nc.cleveland_wildfire_tax: added 2026-12-22.
    # Live spot-check run from VM3 itself (never the Mac -- this client_id's CloudFront
    # distribution blocks the Mac's datacenter IP and clears VM3's), 10 parcels per county
    # picked at random across the year buckets, queried one at a time through the real
    # production _post_page() with per-parcel Years facets, politely paced (one request
    # every 4s). 20/20 agreed with the board on owner, every unpaid year, and the total
    # owed. Raw responses saved to
    # /home/opc/foreclosure-scraper/burke_cleveland_spotcheck_raw_20261222.jsonl on VM3.
    "counties_nc.burke_wildfire_tax", "counties_nc.cleveland_wildfire_tax",
})


#: held beside TAX_HELD_UNKNOWN_YEARS when only an expired county check showed two late years
TAX_HELD_EXPIRED_CHECK = "tax: an expired county check showed two or more late years, needs a re-check"


def _listed_years(ev: dict) -> Optional[list]:
    """The unpaid levy years one tax verdict's evidence names; None
    when the verdict states no years."""
    for key in ("delinquent_by_year", "late_years_owed"):
        v = ev.get(key)
        if isinstance(v, dict) and v:
            return [y for y, amt in v.items() if amt and str(y).isdigit()]
    for key in ("years", "delinquent_years"):
        v = ev.get(key)
        if isinstance(v, list):
            return [y for y in v if str(y).isdigit()]
    return None


def county_late_answers(li: Listing, today: Optional[date] = None) -> list[tuple[str, int, bool]]:
    """[(date, completed late years, expired)] of every county answer on the row that states how
    many years are unpaid: confirmed tax verdicts, the webtaxpay screen and the multi-year block's
    matured years. An undated answer has date "" and never expires."""
    from .verification.core import is_expired, records_of
    today = today or date.today()
    now = datetime(today.year, today.month, today.day, tzinfo=timezone.utc)

    def done(years) -> int:
        return len({int(y) for y in years if str(y).isdigit() and _year_is_completed(int(y), li.state, today)})

    raw = li.raw if isinstance(li.raw, dict) else {}
    out: list[tuple[str, int, bool]] = []
    for rec in records_of(raw):
        if rec.get("signal") not in ("tax_lien", "tax_sale") or rec.get("verdict") != "confirmed":
            continue
        ev = rec.get("evidence") if isinstance(rec.get("evidence"), dict) else {}
        years = _listed_years(ev)
        n = done(years) if years is not None else ev.get("years_delinquent")
        if isinstance(n, int) and not isinstance(n, bool):
            out.append((str(rec.get("checked_at") or "")[:10], n, is_expired(rec, now)))
    for block, key, when in (("webtaxpay_screen", "matured_unpaid_years", "fetched"),
                             ("multi_year_delinquent_tax", "matured_years", "checked_at")):
        b = raw.get(block)
        if isinstance(b, dict) and isinstance(b.get(key), list):
            out.append((str(b.get(when) or "")[:10], done(b[key]), False))
    return out


def county_late_years(li: Listing, today: Optional[date] = None) -> tuple[Optional[int], Optional[int]]:
    """(newest, established) for a row in a year-rule state.

      newest       0 or 1 when the newest DATED county answer shows fewer than two late years:
                   it wins over every older count. Otherwise None.
      established  2 or more when an unexpired county answer shows that many (and no newer dated
                   answer shows fewer). An expired verdict alone establishes nothing.
    """
    if str(li.state or "").upper() not in YEAR_RULE_STATES or other_lien_listing(li):
        return None, None
    answers = county_late_answers(li, today)
    dated = [a for a in answers if a[0]]
    if dated:
        last = max(a[0] for a in dated)
        n = max(a[1] for a in dated if a[0] == last)
        if n < TAX_LEAD_MIN_COMPLETED_YEARS:
            return n, None
    live = [a for a in answers if not a[2] and a[1] >= TAX_LEAD_MIN_COMPLETED_YEARS]
    return None, (max(live, key=lambda a: a[0])[1] if live else None)


def county_check_expired_two_years(li: Listing, today: Optional[date] = None) -> bool:
    """Only an expired county check shows two late years: it needs a re-check."""
    newest, established = county_late_years(li, today)
    return newest is None and established is None and any(
        a[2] and a[1] >= TAX_LEAD_MIN_COMPLETED_YEARS for a in county_late_answers(li, today))


def tax_years_standing(li: Listing, today: Optional[date] = None) -> Optional[tuple[str, Optional[int]]]:
    """(standing, completed late years) for a property-tax row, None for any other row.

      not_due        the only unpaid bill is not late yet
      one_year_late  exactly one completed late year, from a source that lists every year
      2_to_4_years / 5_plus_years
      years_unknown  no year on the row, or one year from a source that shows one levy only

    A county answer (county_late_years) outranks the roll in a year-rule state.
    """
    lt = li.listing_type.value if hasattr(li.listing_type, "value") else str(li.listing_type or "")
    if lt not in _TAX_ROW_TYPES or other_lien_listing(li):
        return None
    raw = li.raw if isinstance(li.raw, dict) else {}
    if tax_not_yet_late(li, today):
        return "not_due", 0
    st = _tax_year_status(raw, li.state, li.county, today)
    if str(li.state or "").upper() not in YEAR_RULE_STATES:
        # South Carolina (owner decision 2026-12-22, afternoon): stages, not years. The stage is
        # another module's field; here the row is simply outside the year rule and keeps its
        # credit. The late-year count is still reported for the row's own information.
        n_sc = int((st or {}).get("years_delinquent") or 0)
        return "stage_rule_state", (n_sc or None)
    newest, established = county_late_years(li, today)
    if newest is not None:
        # the county's newest answer shows fewer than two late years: it wins over the roll
        if newest == 1 and one_year_rule_on():
            return "one_year_late", 1
        return "years_unknown", None
    if established and int((st or {}).get("years_delinquent") or 0) < established:
        return ("5_plus_years" if established >= TAX_CAUTION_YEARS else "2_to_4_years"), established
    if not st:
        return "years_unknown", None
    n = int(st.get("years_delinquent") or 0)
    listed = [y for y in (st.get("delinquent_years") or []) if isinstance(y, int)]
    if listed and len(listed) == n:
        # count by the board's completed-year convention (tax_calendar.NC_COMPLETED_YEAR_AFTER)
        n = sum(1 for y in listed if _year_is_completed(y, li.state, today))
        if n == 0:
            return "years_unknown", None      # late, but no year is completed yet: not judged
    if n >= TAX_CAUTION_YEARS:
        return "5_plus_years", n
    if n >= TAX_LEAD_MIN_COMPLETED_YEARS:
        return "2_to_4_years", n
    if n == 0:
        return "years_unknown", None      # not_due is the scorer's own evidence rule, above
    counted = st.get("basis") == "verified" or (
        st.get("basis") in ("year_list", "stated_count") and str(li.source or "") in YEAR_ENUMERATING_SOURCES)
    if not one_year_rule_on():
        counted = False
    # "One year late" means the newest completed levy is the only unpaid one. A single unpaid
    # bill from an older year (2015, 2021: seen in the hand-read of 2026-12-22) has been late for
    # years, which is a different case the owner has not ruled on: left as it is, not relabelled.
    if counted:
        yrs = [y for y in (st.get("delinquent_years") or []) if isinstance(y, int)]
        newest = yrs and len(yrs) == 1 and not _cal_late(yrs[0] + 1, li.state, li.county, today)
        if not newest:
            counted = False
    return ("one_year_late", 1) if counted else ("years_unknown", None)


def tax_years_unknown(li: Listing, today: Optional[date] = None) -> bool:
    """An NC property-tax row whose count of unpaid years is not established."""
    if not unknown_years_hold_on():
        return False
    st = tax_years_standing(li, today)
    return bool(st) and st[0] == "years_unknown"


def _county_tax_years(li: Listing, today: Optional[date] = None) -> Optional[str]:
    """For a county property-tax balance on ANY row type in a year-rule state: "established" (two
    or more completed late years), "one_year", or "unknown". None outside the year rule."""
    if (not one_year_rule_on() or str(li.state or "").upper() not in YEAR_RULE_STATES
            or other_lien_listing(li)):
        return None
    st = tax_years_standing(li, today)
    if st:
        if st[0] in ("2_to_4_years", "5_plus_years"):
            return "established"
        if st[0] == "one_year_late":
            return "one_year"
        return "unknown" if unknown_years_hold_on() else None
    newest, established = county_late_years(li, today)
    if newest == 1:
        return "one_year"
    if newest == 0:
        return "unknown" if unknown_years_hold_on() else None
    if established:
        return "established"
    raw = li.raw if isinstance(li.raw, dict) else {}
    ys = _tax_year_status(raw, li.state, li.county, today) or {}
    listed = [y for y in (ys.get("delinquent_years") or []) if isinstance(y, int)]
    n = int(ys.get("years_delinquent") or 0)
    if listed and len(listed) == n:
        n = sum(1 for y in listed if _year_is_completed(y, li.state, today))
    pd = raw.get("pickens_delinquent")
    if n >= TAX_LEAD_MIN_COMPLETED_YEARS or (isinstance(pd, dict) and pd.get("chronic")) \
            or big_old_tax(li, today):
        return "established"
    return "unknown" if unknown_years_hold_on() else None


def incarceration_locating(li: Listing, today: Optional[date] = None) -> bool:
    """A live prison or jail match whose county agrees: shown as a way to locate the person.
    Never a score (owner decision, afternoon of 2026-12-22)."""
    return INCARCERATION_LOCATING_ONLY in _collect(li, None, today or date.today()).held


def tax_one_year_late(li: Listing, today: Optional[date] = None) -> bool:
    st = tax_years_standing(li, today)
    return bool(st) and st[0] == "one_year_late"


#: Owner decision 2026-12-23: a single OLD unpaid tax bill is not a tax lead where the county's own
#: record shows every later levy year paid ("as long as completely sure": a paid line per year,
#: read from the county for the row's own parcel; a year merely absent from an unpaid list is not
#: proof). The proof is a stamp on the row, raw["tax_old_bill"], written by a county re-read; the
#: scorer never infers it.
RULE_OLD_BILL_LATER_YEARS_PAID = True
TAX_HELD_OLD_BILL = "tax: one old unpaid bill, the county shows every later year paid: not a tax lead"


def tax_old_bill_later_paid(li: Listing, today: Optional[date] = None) -> bool:
    """The row's tax_old_bill stamp holds and still describes the row: its unpaid late years are
    exactly the years the county re-read saw unpaid. A row whose unpaid years changed since (a new
    late year, or no year list at all) is not covered and keeps its tax signal."""
    if not RULE_OLD_BILL_LATER_YEARS_PAID:
        return False
    raw = li.raw if isinstance(li.raw, dict) else {}
    stamp = raw.get("tax_old_bill")
    if not (isinstance(stamp, dict) and stamp.get("later_years_paid") is True):
        return False
    lt = li.listing_type.value if hasattr(li.listing_type, "value") else str(li.listing_type or "")
    if lt not in _TAX_ROW_TYPES or other_lien_listing(li):
        return False
    st = _tax_year_status(raw, li.state, li.county, today) or {}
    now = sorted(y for y in (st.get("delinquent_years") or []) if isinstance(y, int))
    return bool(now) and now == sorted(y for y in (stamp.get("old_years") or []) if isinstance(y, int))


VACANT_LOT_BESIDE_TAX_ONLY = "vacant lot beside tax signals only: not a HOT stack"
#: beside a vacant lot, these keep a WARM row WARM (owner, 2026-12-28)
_LOT_KEEPS_WARM_TAX = frozenset({"tax_lien", "tax_lien_chronic", "tax_sale"})
#: Signals that are all one tax story (vacant-lot rule in _score_group).
_TAX_ONLY_SIGNALS = frozenset({"tax_lien", "tax_lien_chronic", "tax_sale", "tax_sale_overage",
                               "recorded_debt", "upset_bid"})
TAX_HELD_ONE_YEAR = "tax: one completed late year, a tax lead needs two (watch list)"
#: Owner decision 2026-12-27 (second set): an NC row whose number of unpaid years is not
#: established is held like a one-year row, with the same exemption.
TAX_HELD_UNKNOWN_YEARS = "tax: unpaid years not established, held until the data pull establishes them"
TAX_UNKNOWN_EXEMPT_LABEL = ("unpaid tax years not established; counted only because of a death or "
                            "estate fact or a sale stage beside it")
#: A title fact or a foreclosure stage on the parcel: the year rule does not apply beside one.
YEAR_GATE_EXEMPT = frozenset({"estate_lead", "probate", "probate_notice", "probate_deed", "life_estate",
                              "lis_pendens", "foreclosure_sale", "sheriff_sale", "court_sale",
                              "upset_bid", "hoa_sale", "tax_sale_overage", "partition"})


def one_year_rule_on() -> bool:
    """Whether a row with exactly one completed late year loses its tax credit (owner decision
    2026-12-22). On unless TAX_ONE_YEAR_RULE=0. It only ever applies to sources confirmed to
    list every unpaid year (YEAR_ENUMERATING_SOURCES) or to a county-site reading."""
    return os.environ.get("TAX_ONE_YEAR_RULE", "1").strip().lower() not in ("0", "false", "no")


def unknown_years_hold_on() -> bool:
    """The 2026-12-27 hold on NC rows whose unpaid years are not established. On unless
    TAX_UNKNOWN_YEARS_HOLD=0 (or the whole year rule is off)."""
    return one_year_rule_on() and os.environ.get("TAX_UNKNOWN_YEARS_HOLD", "1").strip().lower() \
        not in ("0", "false", "no")


def tax_prior_cycle_only(li: Listing) -> bool:
    """Pickens: the parcel is on the prior cycle's delinquent list and absent from the current
    one (raw['pickens_prior_cycle_only'], owner decision 2026-10-07). Not counted as currently
    delinquent: no tax credit, the same way tax_not_yet_late earns none; the row stays as context.
    A row on both lists never carries the flag and keeps its credit."""
    return bool(isinstance(li.raw, dict) and li.raw.get("pickens_prior_cycle_only"))


RULE_PAID_VERDICT_COVERS_EQUAL_AMOUNT = True
RULE_JUDGMENT_LABEL_NEEDS_A_RECORD = False       # held: dry run reviewed first (2026-12-23)
_COURT_OR_LIEN_TYPES = frozenset({"foreclosure_sale", "lis_pendens", "judgment_lien", "lien_claim", "state_lien",
                                  "sheriff_sale", "auction", "hoa_sale", "upset_bid", "bankruptcy"})
_COURT_OR_LIEN_BLOCKS = ("liens", "judgment_lien", "judgments", "liensnc", "court", "court_record", "nc_ecourts")


def has_court_or_lien_record(li: Listing) -> bool:
    """Is there anything on the row a judgment amount could come from: a court or lien row type,
    or a court, lien or judgment block?"""
    lt = li.listing_type.value if hasattr(li.listing_type, "value") else str(li.listing_type or "")
    raw = li.raw if isinstance(li.raw, dict) else {}
    return lt in _COURT_OR_LIEN_TYPES or bool(getattr(li, "case_number", None)) \
        or any(raw.get(k) for k in _COURT_OR_LIEN_BLOCKS)


def amount_is_this_tax_balance(li: Listing, amount_owed) -> bool:
    """amount_is_tax_balance, or an amount_owed whose value IS the row's tax_owed balance whatever
    its label (a merged roll balance some rows still carry as `judgment`). Used only where the tax
    balance has to go (tax_not_yet_late), so the trivial and verification rules are unchanged."""
    if amount_is_tax_balance(li, amount_owed):
        return True
    to = (li.raw or {}).get("tax_owed") if isinstance(li.raw, dict) else None
    try:
        return (isinstance(amount_owed, dict) and isinstance(to, dict)
                and abs(float(amount_owed.get("value")) - float(to.get("balance"))) < 0.01)
    except (TypeError, ValueError):
        return False


def amount_is_tax_balance(li: Listing, amount_owed) -> bool:
    """raw['amount_owed'] is the county's tax balance: labelled `tax_owed`, or still labelled
    `judgment` on a standing tax-roll row (an older enrich_amount_owed, or a checkpoint from before
    the relabel, called a roll balance a court judgment). A real judgment (a foreclosure, a lis
    pendens, a court or lien source) is not."""
    if not isinstance(amount_owed, dict):
        return False
    src = amount_owed.get("source")
    return src == "tax_owed" or (src == "judgment" and is_standing_tax_roll_row(li))


def tax_listing_drop(li: Listing, drop: set[str]) -> set[str]:
    """`drop` with "tax_lien" / "tax_sale" added where a "<name>:property_tax" verdict ends them
    on THIS row: a refuted/stale county property-tax verdict (the tax_lien verifiers' GOVERNS)
    ends the listing-type signal only when the row's tax claim is a property-tax one. A row
    typed tax_lien/tax_sale by a federal/state/lien-agent source (an IRS or NCDOR judgment, an
    SC DEW or DOR lien: _tax_common.other_lien_listing) keeps it. The ledger is per property, so
    such a row on the same parcel as a paid-up roll row inherits that row's verdict, and a paid
    property tax says nothing about the other lien. A plain "tax_lien" entry still ends it."""
    names = {n for n in ("tax_lien", "tax_sale") if PROPERTY_TAX in qualifiers(drop, n)}
    if names and not other_lien_listing(li):
        return set(drop) | names
    return drop


def _is_county_owned_inventory(li: Listing) -> bool:
    """Forfeited-land / FLC inventory: the county already holds title, so the 'delinquent
    owner' the tax_sale weight assumes no longer exists (F10)."""
    return any(_FLC_RE.search(p) for p in _slugs(li))


def _mls_signals(li: Listing, prior_price: Optional[float] = None) -> list[tuple[str, str, int, str]]:
    """SALES-category signals derived from the MLS lifecycle fields HomeHarvest
    persists (mls_status / days_on_mls / list_price). These turn the raw realtor
    feed — which we previously only used for routing — into real distress tells:

      - stale_on_market: days_on_mls past ~2x local months-of-inventory. The
        market has passed on it at this price for twice the typical sell-through.
      - price_cut: current list price meaningfully below the prior snapshot's
        list price (seller capitulating). prior_price comes from score_board's
        cross-run index built off docs/listings.json. ONLY for a listing that has MLS
        fields: `opening_bid` is a list price on the realtor feeds but a tax balance on
        a tax-lien row, where a "cut" is the owner paying the bill down (F5).
      - withdrawn/expired: mls_status in expired/withdrawn/cancelled — couldn't
        sell on the open market, a classic pre-foreclosure / pre-pocket-sale tell.
    """
    sig: list[tuple[str, str, int, str]] = []
    mls = _mls_fields(li)
    if not mls:
        return sig

    status = str(mls.get("mls_status") or "").strip().lower()
    if status in _DEAD_MLS_STATUSES:
        sig.append(("mls_withdrawn_expired", "SALES", 18, REC))

    dom = mls.get("days_on_mls")
    try:
        dom = float(dom) if dom is not None else None
    except (TypeError, ValueError):
        dom = None
    if dom is not None:
        raw = li.raw if isinstance(li.raw, dict) else {}
        moi = (raw.get("market_velocity") or {}).get("moi")
        try:
            moi = float(moi) if moi is not None else _STALE_MOI_FALLBACK_MONTHS
        except (TypeError, ValueError):
            moi = _STALE_MOI_FALLBACK_MONTHS
        # moi is months-of-inventory; days threshold = 2x MOI expressed in days.
        stale_days = moi * 30.0 * _STALE_MOI_MULTIPLIER
        if dom >= stale_days:
            sig.append(("stale_on_market", "SALES", 14, REC))

    # price_cut — current list price (opening_bid carries list_price for the
    # realtor feeds) below the prior run's list price by a real margin.
    cur = li.opening_bid
    if prior_price and cur and cur > 0 and prior_price > 0 and cur < prior_price:
        drop = prior_price - cur
        if drop >= _PRICE_CUT_MIN_ABS and (drop / prior_price) >= _PRICE_CUT_MIN_PCT:
            sig.append(("price_cut", "SALES", 16, INF))

    return sig


# ---------------------------------------------------------------------------
# Dates, lifecycle and the foreclosure lane
# ---------------------------------------------------------------------------
def _sale_date_of(li: Listing, r: dict) -> Optional[date]:
    """The date of the sale or auction, or None: a filing date (LiensNC, nc_sos_ucc) and the
    date on a row that is not a sale-type lead are not event dates (`sale_date_is_event`)."""
    if any(p in FILING_DATE_SOURCES for p in _slugs(li)):
        return None
    d = to_date(li.sale_date) if sale_date_is_event(li) else None
    if d is not None:
        return d
    for key, field in _RAW_SALE_DATE_FALLBACKS:
        blk = r.get(key)
        if isinstance(blk, dict):
            d = to_date(blk.get(field))
            if d is not None:
                return d
    return None


def _upset_open(ub, today: date) -> bool:
    """An upset-bid block counts only while its window is open. The old test was
    truthiness of the dict, and the enricher closes a window by writing the SAME dict with
    `in_window: False`, so a window that closed 60 days ago still scored 22 (F2). The
    stored flag is frozen at build time (F15), so the deadline is re-read against `today`."""
    if not isinstance(ub, dict) or ub.get("in_window") is not True:
        return False
    dl = to_date(ub.get("deadline_iso"))
    return dl is None or dl >= today


def _upset_days(ub, today: date) -> Optional[int]:
    dl = to_date(ub.get("deadline_iso")) if isinstance(ub, dict) else None
    if dl is not None:
        return max(0, (dl - today).days)
    try:
        return max(0, int(ub.get("days_remaining")))
    except (AttributeError, TypeError, ValueError):
        return None


def _redemption_open(li: Listing, r: dict, sale: Optional[date], today: date) -> bool:
    """SC tax sale: the owner can still redeem until the redemption deadline. Use the stored
    deadline; when there is none, the statutory 12 months from the sale date."""
    rd = to_date(getattr(li, "redemption_deadline", None)) or to_date(r.get("redemption_deadline"))
    if rd is not None:
        return rd >= today
    if (li.state or "").upper() == "SC" and sale is not None:
        return sale + timedelta(days=_SC_REDEMPTION_DAYS) >= today
    return False


def _sale_status(li: Listing, r: dict, today: date, kind: str) -> tuple[bool, Optional[int], Optional[str]]:
    """(live, days_to_sale, stale_reason) for a row that carries a scheduled sale.

    live is False only when the sale date passed more than the state's grace ago AND no
    upset-bid window is open AND (for a tax sale) no redemption period is running."""
    sd = _sale_date_of(li, r)
    if sd is None:
        return True, None, None
    days = (sd - today).days
    if days >= 0:
        return True, days, None
    past = -days
    grace = _STALE_GRACE_DAYS.get((li.state or "").upper(), _STALE_GRACE_DEFAULT)
    if past <= grace:
        return True, days, None
    if _upset_open(r.get("upset_bid"), today):
        return True, days, None
    if kind == "tax_sale" and _redemption_open(li, r, sd, today):
        return True, days, None
    return False, days, f"{kind}: sale date {sd.isoformat()} passed {past} days ago, no open upset-bid window or redemption"


def _resolved_by_name(r: dict) -> bool:
    """The parcel on this row came from the name-to-property resolver. The resolver's own
    notes say uniqueness "came from who owns property, not from the name being distinctive"
    and that 2 of its first 6 Buncombe resolutions were another person."""
    rn = r.get("resolved_from_name")
    return isinstance(rn, dict) and rn.get("confidence") == "unique_match"


class _Collected:
    """Everything one listing contributes to its parcel group."""
    __slots__ = ("signals", "stale", "events", "stay", "big_old", "two_year", "tax_standing", "tax_arrears", "held",
                 "year_gated", "years_unknown", "recheck", "life_estate", "life_tenant", "name_matched", "methods",
                 "estate_proof", "roll_claim_ended")

    def __init__(self) -> None:
        self.signals: list[tuple[str, str, int, str]] = []    # (name, category, weight, evidence)
        self.stale: list[str] = []                             # reasons an ended sale was dropped
        self.events: list[tuple[str, int, bool]] = []          # (kind, days_to_event, in_foreclosure_lane)
        self.stay: Optional[dict] = None                       # a bankruptcy stay in force
        self.big_old: bool = False                             # big_old_tax, not ended by a verdict
        self.two_year: bool = False                            # two_year_tax_hold(li) is None
        self.tax_standing: Optional[tuple] = None              # tax_years_standing() of a tax row
        self.tax_arrears: Optional[float] = None               # its stored tax balance
        self.held: list[str] = []                              # signals present but not scored, and why
        self.year_gated: list[tuple] = []                      # a one-year or unknown-years tax signal, pending the scope guard
        self.years_unknown: bool = False                       # one of them is held for unknown years
        self.recheck: bool = False                             # only an expired county check shows 2+ years
        self.life_estate: bool = False                         # a caution, not a signal (rule 82)
        self.life_tenant: bool = False                         # life-estate wording only: nobody died
        self.name_matched: set[str] = set()                    # signals this row supports by a name match only
        self.methods: set[str] = set()                         # how that name match was made
        self.estate_proof: set[str] = set()                    # estate_proof(): the absentee-estate floor
        self.roll_claim_ended: bool = False                    # roll_claim_ended(): for the whole group


def _stay_block(r: dict, today: date) -> Optional[dict]:
    """The bankruptcy stay, when one is in force. `enrichment_bankruptcy_stay` writes it
    once and never clears it; the bankruptcy TTL is the honest end date (a Chapter 7 stay is
    gone in months)."""
    st = r.get("bankruptcy_stay")
    if not isinstance(st, dict) or st.get("status") != "stayed":
        return None
    if bankruptcy_lapsed({"date_filed": st.get("date_filed"), "chapter": st.get("chapter")}, today):
        return None
    return {"status": "stayed", "chapter": st.get("chapter"),
            "resume_risk": st.get("resume_risk"), "case": st.get("case")}


#: an NC Judgment Search status that ends the judgment (scrapers/counties_nc/nc_ecourts_lis_pendens
#: skips these at scrape time; the legacy manual lane, source nc_ecourts_judgments, did not)
_COURT_ENDED = re.compile(r"cancel|satisf|dismiss|vacat|withdr|expire|releas|terminat", re.I)
_HOUSE_NUMBERED = re.compile(r"^\s*\d*[1-9]\d*[A-Za-z]?\s+\S")


def court_record_ended(raw: dict) -> bool:
    """True when the row's own NC eCourts block says its judgment is no longer in force
    (Canceled, Satisfied, Dismissed, Vacated, Withdrawn, Expired, Released, Terminated). Measured
    on the 2026-10-08 pre_publish checkpoint (court_signals audit 2026-10-09): 762 rows (43 WARM)
    scored lis_pendens while their own block said so, 760 of them from the legacy
    nc_ecourts_judgments lane."""
    b = raw.get("nc_ecourts") if isinstance(raw, dict) else None
    if not isinstance(b, dict):
        return False
    return bool(_COURT_ENDED.search(str(b.get("civilJudgmentStatus") or b.get("civil_judgment_status") or "")))


def has_property_address(li: Listing) -> bool:
    """A parcel, or a street address with a house number: what a lead must have to be about a
    property. A bankruptcy filing row whose street_address is '<debtor name> — <case>' (751 rows
    of the 2026-10-08 checkpoint) or a bare road name has none."""
    return bool(li.parcel_id) or bool(_HOUSE_NUMBERED.match(str(li.street_address or "")))


def _collect(li: Listing, prior_price: Optional[float], today: date) -> _Collected:
    """The signals, lifecycle facts and lane events of ONE listing."""
    c = _Collected()
    sig = c.signals
    r = li.raw if isinstance(li.raw, dict) else {}
    # 2026-12-22 case-type mislabel fix: a row explicitly marked not_a_lead_reason
    # (criminal case, minor party -- SC Public Index relabel) contributes nothing to
    # either score. Held, same as any other present-but-unscored signal.
    not_a_lead_reason = r.get("not_a_lead_reason")
    if not_a_lead_reason:
        c.held.append(f"not_a_lead: {not_a_lead_reason}")
        return c
    # A jail-roster row with no parcel and no house-numbered address is a name and nothing else:
    # nothing on it scores, not even a name-matched filing.
    if "jail_bookings" in str(li.source or "") and not has_property_address(li):
        c.held.append(JAIL_NAME_ONLY_HELD)
        return c
    lt = _ltype(li)
    # court_signals 2026-10-09: an NC Judgment Search claim of lien or transcript of judgment still
    # typed lis_pendens (a row the tail's retype has not reached) scores as what it is
    lien_kind = court_lien_kind(li) if lt in ("lis_pendens", "distressed") else None
    if lt == "lis_pendens" and lien_kind == "lien_claim":
        lt = "lien_claim"
    elif lt == "lis_pendens" and lien_kind == "judgment_lien":
        lt = "distressed"
    slugs = _slugs(li)
    by_name = _resolved_by_name(r)
    # Per-listing verification (verification/, docs/HANDOFF.md item 66): a non-expired refuted
    # or stale verdict removes the scorer signals its record governs, at the end of this
    # function. "recorded_debt:tax" is the partial rule read in the debt block below.
    drop = tax_listing_drop(li, suppressed_scorer_signals(r, today))
    if rutherford_roll.covers(li.source, r) and rutherford_roll.says_nothing_unpaid(r):
        drop = set(drop) | {"tax_lien", "tax_sale", "recorded_debt:tax"}
    if tax_bill_unread_since_due(li, r, today) and not _is_tax_sale_stage(li):
        drop = set(drop) | {"recorded_debt:tax", "tax_lien", "tax_sale"}

    # ---- the listing-type signal ---------------------------------------------------
    override = None
    if lt == "distressed":
        override = next((_SOURCE_OVERRIDE[s] for s in slugs if s in _SOURCE_OVERRIDE), None)
        if override is None and lien_kind == "judgment_lien":
            override = _SOURCE_OVERRIDE["judgment_lien"]
    skip_type = (
        lt not in _LISTING_TYPE_SIGNAL
        or _is_liensnc(li)                                            # A8: context-only
        or (lt == "distressed" and override is None and _context_only_distressed(li))
        or (lt == "bankruptcy" and not has_property_address(li))   # F11: needs a property
    )
    if (not skip_type and RULE_PERMIT_OPEN_OR_RECENT and lt == "distressed"
            and any(p in PERMIT_SOURCES for p in slugs)):
        _cur, _fact = permit_is_current(li, today)
        if not _cur:
            skip_type = True
            c.held.append(_fact)
    if (not skip_type and lt in _COURT_JUDGMENT_TYPES and "ecourts" in str(li.source or "")
            and court_record_ended(r)):
        skip_type = True                       # the row's own court block says it ended
        c.stale.append("court_record_ended")
    if not skip_type:
        if override is not None:
            name, cat, w, ev = override
        else:
            name = lt
            cat, w = _LISTING_TYPE_SIGNAL[lt]
            # A Helene placard lead gets a severity-graded signal instead of the flat generic 'distressed' (10).
            hel = _helene_signal(li) if lt == "distressed" else None
            if hel:
                name, cat, w = hel
            ev = _type_evidence(lt, slugs, by_name, helene=bool(hel))
            if lt == "estate_lead" and not by_name and county_roll_death(li):
                ev = REC       # heirs / estate wording on the county's own roll is a record
        if by_name and ev == REC:
            ev = NJ
        kind = name if name in _SALE_LIFECYCLE_TYPES else None
        live, days, why = (True, None, None)
        sale_upcoming = False
        if kind:
            live, days, why = _sale_status(li, r, today, kind)
        if kind == "tax_sale":
            sd = _sale_date_of(li, r)
            upcoming = sd is not None and sd >= today
            sale_upcoming = upcoming
            if _is_county_owned_inventory(li) and not upcoming:
                live, why = True, None
                name = None                                            # F10: county holds title
            elif not upcoming:
                w = _TAX_SALE_STANDING_ROLL_WEIGHT                     # F10: a roll, not a sale
        if name is not None:
            if not live:
                c.stale.append(why)
            elif (name == "tax_lien" and trivial_tax_roll(li)) or (name == "tax_sale" and trivial_tax_sale(li, today)):
                pass        # an interest-only residue on a standing roll is not distress (TRIVIAL_TAX_BALANCE)
            elif name in ("tax_lien", "tax_sale") and tax_record_is_foreign(li):
                c.held.append(TAX_HELD_FOREIGN_RECORD)
            elif name in ("tax_lien", "tax_sale") and not sale_upcoming and tax_not_yet_late(li, today):
                pass        # the only unpaid bill is not late yet (tax_calendar): not a delinquency
            elif name in ("tax_lien", "tax_sale") and not sale_upcoming and tax_prior_cycle_only(li):
                pass        # Pickens: prior cycle's list only, not on the current one
            elif name in ("tax_lien", "tax_sale") and not sale_upcoming and tax_old_bill_later_paid(li, today):
                c.held.append(TAX_HELD_OLD_BILL)
            elif name in ("tax_lien", "tax_sale") and not sale_upcoming and tax_one_year_late(li, today):
                # a watch-list row: no tax-lead score unless the parcel has a title fact or a
                # foreclosure stage (scope guard, decided in _score_group)
                c.year_gated.append((name, cat, w, ev))
            elif name in ("tax_lien", "tax_sale") and not sale_upcoming and tax_years_unknown(li, today) \
                    and not _is_tax_sale_stage(li):
                c.year_gated.append((name, cat, w, ev))
                c.years_unknown = True
            else:
                sig.append((name, cat, w, ev))
                if days is not None and days >= 0 and name in _LANE_KINDS and days <= _LANE_WINDOW_DAYS:
                    c.events.append((name, days, True))
                elif days is not None and days >= 0:
                    c.events.append((name, days, False))

    # ---- life-event records folded in under another record (audit 2026-10-09, regressions) ----
    # A merged row's listing_type is its BASE record's, and which record is the base depends on the
    # order rows arrive in (the scrapers finish in a different order every run). An estate or divorce
    # record folded under a tax-roll or vacant-land row is still that record: the gated d42058b3 run
    # dropped estate_lead on 125 rows the 10/7 board scored with it, and raised others to HOT only
    # because the base flipped the other way. Listing.merge keeps each absorbed record's type in
    # raw['also_seen_in']; the life-event types count here as they would as the base.
    have = {s[0] for s in sig}
    for t, srcs in absorbed_life_types(r, lt):
        if t in have:
            continue
        if t in _COURT_JUDGMENT_TYPES and any("ecourts" in s for s in srcs) and court_record_ended(r):
            continue
        cat, w = _LISTING_TYPE_SIGNAL[t]
        ev = _type_evidence(t, srcs, by_name)
        sig.append((t, cat, w, NJ if by_name and ev == REC else ev))
        have.add(t)

    # ---- market symptoms (price_cut only when MLS fields exist, see _mls_signals) -----
    sig.extend(_mls_signals(li, prior_price=prior_price))

    # ---- court sale status -----------------------------------------------------------
    css = r.get("court_sale_status")
    if css in ("sale_noticed", "sold_unconfirmed"):
        live, days, why = _sale_status(li, r, today, "court_sale")
        if not live:
            c.stale.append(why)
        else:
            sig.append(("court_sale", "FINANCIAL", 25, REC))
            if css == "sale_noticed" and days is not None and 0 <= days <= _LANE_WINDOW_DAYS:
                c.events.append(("court_sale", days, True))

    # ---- upset bid: only while the window is open ---------------------------------------
    ub = r.get("upset_bid")
    if _upset_open(ub, today):
        published = isinstance(ub, dict) and ub.get("source") == "published"
        sig.append(("upset_bid", "FINANCIAL", 22, REC if published else INF))
        d = _upset_days(ub, today)
        if d is not None:
            c.events.append(("upset_bid", d, True))

    # ---- debt ------------------------------------------------------------------------
    _to = r.get("tax_owed")
    _real_tax = isinstance(_to, dict) and isinstance(_to.get("balance"), (int, float)) and _to["balance"] > 0
    _ao = r.get("amount_owed")
    # The amount's TRUE kind. A standing tax-roll row's amount is the roll balance whatever label an
    # earlier pass gave it (`judgment` on 10,942 rows of the 2026-10-07 checkpoint), so it is
    # governed by the tax rules below (a refuted/stale tax verdict, the trivial floor) and never
    # credited as if it were a court judgment. A real judgment or opening bid is unchanged.
    _ao_is_tax = amount_is_tax_balance(li, _ao)
    _foreign_tax = tax_record_is_foreign(li)
    _not_late = (_foreign_tax or tax_not_yet_late(li, today) or tax_prior_cycle_only(li)
                 or tax_one_year_late(li, today) or tax_old_bill_later_paid(li, today))
    c.tax_standing = None if _foreign_tax else tax_years_standing(li, today)
    if c.tax_standing and isinstance(_to, dict) and isinstance(_to.get("balance"), (int, float)):
        c.tax_arrears = float(_to["balance"])
    if _not_late:
        _ao_is_tax = amount_is_this_tax_balance(li, _ao)
    if "recorded_debt:tax" in drop:
        # A paid or not-owed tax verdict takes the tax balance out of the debt credit. The amount is
        # that balance when it EQUALS the row's own tax balance, whatever it is labelled: 34 rows
        # (2026-12-23) carried it as "judgment" on a row type the label test does not cover, and
        # stayed scored on tax the county shows as paid.
        # Not on a row that has a court or lien record of its own (a lis pendens, a state or
        # federal lien): there the amount is that record's judgment even when it equals the balance.
        if RULE_PAID_VERDICT_COVERS_EQUAL_AMOUNT and amount_is_this_tax_balance(li, _ao) \
                and not has_court_or_lien_record(li) and not other_lien_listing(li):
            _ao_is_tax = True
        # An amount labelled "judgment" on a row with no court, lien or judgment record is not a
        # judgment: with a paid tax verdict on the row there is nothing left for it to be.
        if RULE_JUDGMENT_LABEL_NEEDS_A_RECORD and isinstance(_ao, dict) and _ao.get("source") == "judgment" \
                and not has_court_or_lien_record(li):
            _ao_is_tax = True
    _trivial_sale = trivial_tax_sale(li, today)
    if _trivial_sale and isinstance(_ao, dict) and _ao.get("source") in ("tax_owed", "judgment", "opening_bid") \
            and not has_court_or_lien_record(li):
        _ao_is_tax = True      # the sale row's amount is its sub-floor tax balance
    if "recorded_debt:tax" in drop or trivial_tax_roll(li) or _trivial_sale or _not_late:
        # the county says the tax balance behind this debt is not owed (refuted) or was paid
        # since (stale), or the whole balance is a trivial residue, or it is a bill that is not
        # late yet: a judgment or an opening bid still counts, the tax balance does not
        _real_tax = False
        if _ao_is_tax:
            _ao = None
    if is_asking_price_amount(li, _ao):
        _ao = None                 # an asking price is never a debt, labelled listing or not
    if is_countable_debt(_ao) or _real_tax:
        # A REAL debt only: an actual judgment / opening bid, or a real delinquent-tax balance
        # (raw['tax_owed']). An estimate (assessed value, an assumed two years of tax) is a
        # magnitude hint the amount_owed module itself labels "not debt". The waterfall can
        # pick an estimate over a real balance sitting beside it (645 New Hanover leads), so
        # the real balance is credited directly.
        debt = ("recorded_debt", "FINANCIAL", 12, REC)
        # is there a debt here that is NOT the county tax balance (a judgment, an opening bid)?
        other_debt = is_countable_debt(_ao) and not (
            amount_is_tax_balance(li, _ao)
            or (amount_is_this_tax_balance(li, _ao) and not has_court_or_lien_record(li)))
        years = None if other_debt or _is_tax_sale_stage(li) else _county_tax_years(li, today)
        if years in ("one_year", "unknown"):
            c.year_gated.append(debt)                  # rule 11: the balance waits with the tax signal
            c.years_unknown = c.years_unknown or years == "unknown"
        else:
            sig.append(debt)
    pd = r.get("pickens_delinquent")
    if isinstance(pd, dict) and pd.get("chronic") and not tax_prior_cycle_only(li):
        # Three or more separate delinquency publications is not an oversight. It used to be
        # a raw['distressed'] boolean read as PROPERTY, so one tax record completed a stack of
        # two (F5). It is the same fact as the tax lien, so it raises that category's weight.
        sig.append(("tax_lien_chronic", "FINANCIAL", 24, REC))
    if r.get("str_permit_lapsed"):
        # revoked/expired short-term-rental permit = lost rental income, a
        # financial motivation to sell (esp. where whole-house STRs are banned).
        sig.append(("str_permit_lapsed", "FINANCIAL", 12, REC))
    tr = r.get("tax_relief")
    if isinstance(tr, dict):
        # "homestead_exemption" (SC's age-65+/disabled/blind relief, SC Code 12-37-250 --
        # enrichment_tax_relief.py's york_sc/lexington_sc classify paths, and
        # qpaybill_delinquent_roll.py / sc_catalis_delinquent_roll.py's own detail-page
        # HomesteadExemption field) models the exact same real-world fact as NC's "elderly"/
        # "disabled"/"blind" kinds (Buncombe's Exempt code) -- a hard, county-recorded
        # age/disability exemption -- just under SC's own statute and kind name. 2026-11-10:
        # found missing here while wiring qpaybill/catalis's own HomesteadExemption field,
        # which meant York's and Lexington's EXISTING tax_relief hits (wired since 2026-10-02
        # and 2026-10-30 respectively) never scored either -- the same raw-key-shape gap
        # test_gis_exempt_tax_relief_bridge.py's bridge fixed for gis_exempt the same way.
        if tr.get("kind") in ("elderly", "disabled", "blind", "homestead_exemption"):
            # senior/disabled owner-occupant: equity-rich, motivated by health/
            # downsizing/estate transition.
            sig.append(("senior_exemption", "LIFE_EVENT", 8, REC))
        elif tr.get("kind") == "use_value_deferral":
            # present-use deferral = rollback lien due on sale (equity + urgency).
            sig.append(("deferral_rollback", "FINANCIAL", 6, REC))

    # ---- legal: name-only matches (F6) and the bankruptcy stay (F3) ---------------------
    bk = r.get("bankruptcy")
    # a refuted/stale bankruptcy_stay verification (not this owner's case, or the case is over)
    # also lifts the F3 stay cap, which is not a signal the drop at the end of _collect reaches
    stay = None if "bankruptcy_stay" in drop else _stay_block(r, today)
    c.stay = stay
    if bk and not bankruptcy_lapsed(bk, today):
        sig.append(("bankruptcy", "LEGAL", 18, NO))
    # "incarceration:jail" (a refuted/stale county-jail verification) is the partial rule: it
    # ends a jail-sourced flag only, never a NC DAC / SC DOC / BOP one (incarceration_active)
    if incarceration_active(r.get("incarceration"), r.get("jail_booking"), today,
                            jail_verdict_suppresses="incarceration:jail" in drop):
        # Owner decision, afternoon of 2026-12-22 (docs/DPA_LEAD_RULES.md 1.0 item 3): prison and
        # jail records are not a scoring signal in either lane, only a way to locate a person.
        # The county test still says whether the match is shown as more than "name only".
        _why = incarceration_held_reason(r.get("incarceration"), r.get("jail_booking"), li.county,
                                         li.state, r.get("owner_mailing"))
        c.held.append(_why or INCARCERATION_LOCATING_ONLY)

    # ---- life events -----------------------------------------------------------------
    # has_real_probate (audit 2026-10-01): raw['probate'] is an always-written "notice seen"
    # wrapper on several scrapers (sc_public_notices.py, column_legal_notices.py), so a bare
    # presence check scored a notice that names no decedent and no case number. Measured 135 of
    # 555 raw['probate'] dicts board-wide had neither, 14 of them riding this signal to WARM.
    if has_real_probate(r.get("probate")) or has_real_probate(r.get("estate")):
        # an estate case record (notice or court file). It is name-based only when the lead's
        # PARCEL came from the name-to-property resolver (`by_name`), the case audit F6 names.
        sig.append(("probate", "LIFE_EVENT", 20, NJ if by_name else REC))
    # relationship-deed signals (probate / divorce / partition) tagged by
    # enrichment_relationship_deeds. Without this, in-place-tagged active
    # listings and ALL divorce signals never reached the score.
    rs = r.get("relationship_signal")
    if isinstance(rs, dict):
        rkind = rs.get("kind")
        if rkind == "probate":
            # The heir-roll tag scores only when the roll data is on the row: a heir_estate block
            # or heirs / estate wording in the owner of record. 6 of 25 hand-read notice rows
            # carried the tag with nothing behind it (vacant-lot and government rows).
            if (RULE_HEIR_TAG_NEEDS_ROLL_DATA and rs.get("keyword") == "heir_estate_owner_of_record"
                    and not r.get("heir_estate") and not _roll_markers(li.owner_name)):
                c.held.append(PROBATE_HELD_NO_ROLL_DATA)
            else:
                sig.append(("probate_deed", "LIFE_EVENT", 20, REC))
        elif rkind == "divorce":
            # zero-consideration quitclaim could be a gift, not a split — weaker
            kw = rs.get("keyword")
            w = 8 if kw == "zero_consideration_quitclaim" else 15
            sig.append(("divorce", "LIFE_EVENT", w, INF))
        elif rkind == "partition":
            # forced/judicial sale (usually already sold) — modest SALES signal
            sig.append(("partition", "SALES", 12, REC))
    # court-verified divorce (party-name match; recency-weighted, see _divorce_signal)
    dvs = _divorce_signal(r, today=today, owner_name=li.owner_name)
    if dvs:
        sig.append((*dvs, NO))
    else:
        if RULE_DIVORCE_FULL_NAME and _divorce_signal(r, today=today, owner_name=li.owner_name, _suffix_rule=False):
            c.held.append(DIVORCE_HELD_SUFFIX)
        _why = divorce_held_reason(r, today=today, owner_name=li.owner_name)
        if _why:
            c.held.append(_why)

    # life_estate (2026-10-02 audit dd19fa6a): SIGNAL_CATEGORY has carried a "life_estate" ->
    # LIFE_EVENT entry since before this fix with no code path here ever reading it -- the
    # same gap as vacant_lot below. raw['life_events'] (enrichment_life_events.py) tags
    # "life_estate" off a `\bLIFE\s*EST` match against the OWNER-OF-RECORD name text; it is
    # the SAME underlying concept as the coverage ledger's name_life_estate column (37/148
    # counties as of today). raw['owner_name_signal'] (enrichment_owner_name_signal.py)
    # detects the identical token, but that enricher runs AFTER score_board in main.py's
    # pipeline order (life_events ~line 2991, owner_name_signal ~line 3295, score_board ~line
    # 3264), so it is never populated yet when the scorer runs -- life_events is the only one
    # of the two that is actually live at scoring time.
    # Evidence INF, not REC: this is a regex read of free text on the owner-name field (a
    # heuristic over a deed/tax-roll naming pattern), the same evidence class already used for
    # the deed-derived zero-consideration-quitclaim divorce read a few lines up -- not a
    # second record and not a name-to-property join (no identity-matching risk: the name
    # belongs to the record for THIS parcel already).
    # Weight 8, the same bucket as senior_exemption: a life estate describes who currently
    # holds the interest (often an elderly owner-occupant), not a death, sale or any event
    # already in progress -- the remainder interest only vests on death, so it is suggestive
    # of FUTURE distress, not a distress event today. Discounted the same way
    # builder_distress/liensnc_related were discounted for being a weak signal rather than
    # scored at probate's full 20.
    life_tags = r.get("life_events")
    if isinstance(life_tags, (list, tuple, set)) and "life_estate" in life_tags:
        c.life_estate = True          # rule 82: a caution on the row, never points

    # ---- property --------------------------------------------------------------------
    ce = r.get("code_enforcement")
    # F12: a code-enforcement block is written even when every case is closed
    # (`has_open` False), and nothing clears it. Count it only while a case is open. A block
    # that says every case is closed also ends the `condemned` flag that rode with it; a bare
    # `condemned` flag with no case record beside it still counts.
    # "code_enforcement:<source>" (a refuted/stale verification of that source's case,
    # verification/verifiers/code_enforcement_henderson.py, vacant_structure_hendersonville.py)
    # ends the credit only where the block is that source's.
    if ce:
        if code_enforcement_open(ce, today) and not block_suppressed(
                ce, qualifiers(drop, "code_enforcement")):
            sig.append(("code_enforcement", "PROPERTY", 14, REC))
    elif r.get("condemned"):
        sig.append(("code_enforcement", "PROPERTY", 14, REC))
    if _distressed_flag_counts(li, r):
        sig.append(("distressed_condition", "PROPERTY", 8, REC))
    st = _storm_signal(r.get("storm_damage"))
    if st:
        sig.append((*st, REC))
    if _vacant_structure(r, skip_sources=qualifiers(drop, "vacant_structure")):
        sig.append(("vacant_structure", "PROPERTY", 12, REC))
    if r.get("vacant_lot"):
        # vacant_lot (2026-10-02 audit dd19fa6a): SIGNAL_CATEGORY has carried a "vacant_lot" ->
        # PROPERTY entry since before this fix with no code path here ever reading it, even
        # though raw['vacant_lot'] (enrichment_vacant_landuse.py) is a real, already-wired,
        # already-scraped signal (7/148 counties) -- a parcel-cache land_use field saying the
        # LOT is VACANT/UNDEVELOPED. main.py's own comment on the enricher call says it
        # "stamps a vacant_lot signal on undeveloped lots so it stacks into distress ... below"
        # (main.py ~3222); it never did. Evidence REC: the county's own land-class field, a
        # record, not an inference over free text. Weight 10 -- the generic 'distressed'
        # baseline -- sits BELOW vacant_structure's 12: a boarded/decaying HOUSE
        # (`_vacant_structure`, a code officer's confirmed-vacant finding) is a stronger
        # seller-pressure tell than an idle undeveloped lot, which costs an owner nothing to
        # leave alone and often reflects deliberate land-banking rather than distress. It still
        # stacks normally with absentee/tax signals (the LAND_WHOLESALE lane this enricher
        # feeds), the same as every other PROPERTY signal here.
        sig.append(("vacant_lot", "PROPERTY", 10, REC))
    # BIG_OLD_TAX_WARM_FLOOR: a big, 2+-year-late property-tax balance that no refuted/stale tax
    # verdict has ended (the same drop the tax signals above obey)
    c.big_old = not ({"recorded_debt:tax", "tax_lien", "tax_sale"} & set(drop)) and big_old_tax(li, today)
    c.two_year = not ({"recorded_debt:tax", "tax_lien", "tax_sale"} & set(drop)) \
        and two_year_tax_hold(li, today) is None
    if _charlotte_case_closed(li, r, today):
        # the whole row is one code case: with the case closed, the listing type, the case block
        # and the raw distressed flag the scraper set from it all say nothing current
        drop = set(drop) | {"code_enforcement", "distressed", "distressed_condition"}
    drop = set(drop) | _closed_code_case_drop(li, r)
    if drop:
        c.signals = [x for x in c.signals if x[0] not in drop]
        c.events = [e for e in c.events if e[0] not in drop]
        # a held tax signal is added back in _score_group under the year-rule exemption, so a
        # refuted or stale verdict has to take it out here too
        c.year_gated = [x for x in c.year_gated if x[0] not in drop]
        c.years_unknown = c.years_unknown and bool(c.year_gated)
    c.recheck = c.years_unknown and county_check_expired_two_years(li, today)
    # A probate or divorce signal on a row with no parcel and no address locates a person, not a
    # property: it does not score (15 of 15 court or notice based probate signals hand-read on
    # 2026-12-22 carried no parcel). Mac dry run 2026-12-23: 62 WARM rows to COLD, no HOT row.
    if (RULE_RELATIONSHIP_NEEDS_A_PROPERTY and not (li.parcel_id or "").strip()
            and not (li.street_address or "").strip()
            and any(x[0] in RELATIONSHIP_SIGNALS for x in c.signals)):
        c.signals = [x for x in c.signals if x[0] not in RELATIONSHIP_SIGNALS]
        c.events = [e for e in c.events if e[0] not in RELATIONSHIP_SIGNALS]
        c.held.append(RELATIONSHIP_HELD_NO_PROPERTY)
    _mark_name_matches(li, r, c)
    _drop_unconfirmed_names(li, r, c)
    _drop_life_estate_death(li, r, c, drop)
    c.estate_proof = estate_proof(li, drop)
    c.roll_claim_ended = roll_claim_ended(li, drop)
    return c


_DEATH_SIGNALS = frozenset({"estate_lead", "probate", "probate_notice", "probate_deed"})


def county_roll_death(li: Listing) -> bool:
    """The county's own roll says heirs or an estate hold this parcel."""
    raw = li.raw if isinstance(li.raw, dict) else {}
    return (isinstance(raw.get("heir_estate"), dict)
            or any("nc_heir_estate_parcels" in p for p in _slugs(li)))


def death_or_estate_fact(li: Listing) -> bool:
    """Any heir or estate fact on the row, for the year-rule exemption: the county roll's heir
    block, an estate or multiple-heirs life event, or heirs / estate / deceased wording (the
    "(HRS)" form included) in the owner of record. A company name is not read for the looser
    words."""
    raw = li.raw if isinstance(li.raw, dict) else {}
    tags = raw.get("life_events")
    if isinstance(tags, (list, tuple, set)) and {"estate_probate", "multiple_heirs"} & set(tags):
        return True
    name = str(li.owner_name or "")
    return (county_roll_death(li) or owner_names_a_death(name)
            or bool(not _is_entity_name(name) and _roll_markers(name)))


#: Owner decision 2026-12-28: an estate property whose owner mails from elsewhere is WARM,
#: labelled "death not verified", ONLY with solid proof (estate_proof). See _tier_floor.
ESTATE_ABSENTEE_WARM_FLOOR = "WARM"
LABEL_DEATH_NOT_VERIFIED = "death not verified"
#: sources whose probate_notice / estate_lead row IS a probate or estate court record or legal
#: notice. Obituaries, deed-keyword rows (ROD sweeps, derived.probate_deed) and estate-sale
#: company listings carry the same listing types and are left out on purpose.
ESTATE_CASE_SOURCES = frozenset({
    "nc_tylertech_estates", "nc_ecourts_estates", "mcdowell_probate", "nc_heir_notices",
    "nc_notices_counties", "ncnotices", "ncpublicnotices", "column_legal_notices",
    "publicnoticesc_estates", "sc_public_notices", "sc_probate_notices", "sc_probate_net",
    "sc_richland_probate", "horry_probate", "lexington_probate", "newberry_probate",
    "greenwood_probate", "greenville_probate", "spartan_weekly_legals"})
_ESTATE_CASE_TYPES = frozenset({"probate_notice", "estate_lead"})
_LIFE_ESTATE_RE = re.compile(r"\bLIFE[\s\-]*EST", re.I)
#: wording that looks like a death word and is not one
_NOT_DEATH_WORDING_RE = re.compile(r"\bLIFE[\s\-]*EST(?:ATE)?(?:\s+OF)?\b|\bREAL\s+ESTATE(?:\s+OF)?\b", re.I)


def _name_proves_estate(owner_name: Optional[str]) -> bool:
    """"heirs", "estate of" or "deceased" in the owner name (the roll's "(HRS)", "EST OF" and
    "DECD" forms included). A bare ESTATE, a life estate, "et al" / "et ux" are not proof."""
    name = _NOT_DEATH_WORDING_RE.sub(" ", str(owner_name or ""))
    if _is_entity_name(name):
        return False                  # "HEIR PROPERTIES LLC", a church: nobody has died
    return owner_names_a_death(name) or bool(set(_roll_markers(name)) - {"ESTATE"})


def _case_proves_estate(li: Listing, drop) -> bool:
    """A probate or estate case or notice on this row. Not one that reached the property only by
    a name search (name resolver, lis pendens resolver, probate search, court-index match)."""
    if name_match_methods(li)[0]:
        return False
    raw = li.raw if isinstance(li.raw, dict) else {}
    drop = set(drop or ())
    if "probate" not in drop:
        for key in ("probate", "estate"):
            b = raw.get(key)
            if has_real_probate(b) and "case_count" not in b and not b.get("match_confidence"):
                return True
    net = raw.get("sc_probate_net")
    if isinstance(net, dict) and net.get("record_kind") != "probate":
        return False                                   # that source types marriage licences too
    lt = _ltype(li)
    records = [(lt, _slugs(li))] + absorbed_life_types(raw, lt)
    return any(t in _ESTATE_CASE_TYPES and t not in drop and ESTATE_CASE_SOURCES & set(srcs)
               for t, srcs in records)


def roll_claim_ended(li: Listing, drop=()) -> bool:
    """A current county verdict ended this row's heir-roll claim (estate_lead in `drop` on a row
    that carries that claim). "HEIRS" in an owner name is the same claim, so it stops being proof
    too, on every row of the parcel group."""
    return ("estate_lead" in set(drop or ())
            and (county_roll_death(li) or any("sc_heir_estate_parcel_cache" in p for p in _slugs(li))))


def estate_proof(li: Listing, drop=()) -> set[str]:
    """The solid proof of an estate property on this row (owner, 2026-12-28), empty when none:
    'county_heir_roll', 'probate_case', 'owner_name'. Narrower than death_or_estate_fact: a bare
    life-event tag, a deed keyword, a life estate and a bare word ESTATE in a name do not count.
    A verdict that drops estate_lead takes the county heir roll with it, and the owner name
    (roll_claim_ended); a probate case stays."""
    raw = li.raw if isinstance(li.raw, dict) else {}
    out: set[str] = set()
    he = raw.get("heir_estate")
    life = False
    if isinstance(he, dict):
        # some producers write neither key, only the wording; heirs beside it is still proof
        oor = str(he.get("owner_of_record") or "")
        life = bool(he.get("life_estate") or he.get("match") == "life_estate"
                    or (_LIFE_ESTATE_RE.search(oor) and not _name_proves_estate(oor)))
    if county_roll_death(li) and not life and "estate_lead" not in set(drop or ()):
        out.add("county_heir_roll")
    if _case_proves_estate(li, drop):
        out.add("probate_case")
    if _name_proves_estate(li.owner_name) and not roll_claim_ended(li, drop):
        out.add("owner_name")
    return out


#: every way a roll writes a life estate
_LIFE_WORDING_RE = re.compile(r"\bLIFE[\s\-]*(?:EST|TENAN)|\(\s*L\s*/\s*E\s*\)|\bL/E\b|'LT'", re.I)
LABEL_LIFE_TENANT = "life tenant, presumed living"
#: heir-roll keywords: what a producer tags from the owner wording alone
_ROLL_WORDING_KEYWORDS = frozenset({"heir_estate_owner_of_record", "life_estate_owner_of_record"})


def life_estate_only(li: Listing, drop=()) -> bool:
    """The only wording that looks like a death on this row is a LIFE ESTATE: the life tenant is a
    living person (rule book: "a life-estate entry on the roll is not proof"). False when the name
    also says heirs / estate of / deceased, or a probate case, an attached obituary or a proven
    death stands on the row."""
    raw = li.raw if isinstance(li.raw, dict) else {}
    he = raw.get("heir_estate") if isinstance(raw.get("heir_estate"), dict) else {}
    names = [str(li.owner_name or ""), str(he.get("owner_of_record") or "")]
    tags = raw.get("life_events")
    life = bool(he.get("life_estate") or he.get("match") == "life_estate"
                or (isinstance(tags, (list, tuple, set)) and "life_estate" in tags)
                or any(_LIFE_WORDING_RE.search(n) for n in names))
    if not life:
        return False
    if any(_name_proves_estate(_LIFE_WORDING_RE.sub(" LIFE ESTATE ", n)) for n in names):
        return False
    om = raw.get("obituary_match")
    if isinstance(raw.get("obituary"), dict) or (isinstance(om, dict) and om.get("status") == "attached"):
        return False
    ds = raw.get("death_status")
    hr = raw.get("heir_research")
    if any(isinstance(b, dict) and b.get("status") == "proven_dead" for b in (ds,)) \
            or (isinstance(hr, dict) and hr.get("death_status") == "proven_dead"):
        return False
    return not _case_proves_estate(li, drop)


def _drop_life_estate_death(li: Listing, r: dict, c: "_Collected", drop) -> None:
    """Take estate_lead and probate_deed off a row whose only wording is a life estate. A probate
    deed read from a recorded instrument (another keyword) stays."""
    if not life_estate_only(li, drop):
        return
    c.life_estate = True
    c.life_tenant = True
    rs = r.get("relationship_signal")
    gone = {"estate_lead"}
    if not isinstance(rs, dict) or rs.get("keyword") in _ROLL_WORDING_KEYWORDS:
        gone.add("probate_deed")
    c.signals[:] = [s for s in c.signals if s[0] not in gone]
    c.year_gated[:] = [s for s in c.year_gated if s[0] not in gone]


def name_match_methods(li: Listing) -> tuple[set[str], set[str]]:
    """(methods that attached the WHOLE row to its parcel by name, methods that attached a death
    fact to the row by name). Labels only: nothing is demoted on them yet (owner, 2026-12-27)."""
    r = li.raw if isinstance(li.raw, dict) else {}
    row: set[str] = set()
    death: set[str] = set()
    rn = r.get("resolved_from_name")
    if isinstance(rn, dict) and rn.get("confidence") in ("unique_match", "exact", "strong"):
        row.add("name_resolver")
    lp = r.get("lis_pendens_resolution")
    if isinstance(lp, dict) and lp.get("matched_owner"):
        row.add("lis_pendens_resolver")
    if county_roll_death(li) or owner_names_a_death(li.owner_name):
        return row, death
    pr = r.get("probate")
    if isinstance(pr, dict) and pr.get("match_confidence"):
        death.add("court_index_probate")
    elif isinstance(pr, dict) and "case_count" in pr:
        death.add("probate_search")
    om = r.get("obituary_match")
    if isinstance(r.get("obituary"), dict) or (isinstance(om, dict) and om.get("status") == "attached"):
        death.add("obituary_match")
    return row, death


def _mark_name_matches(li: Listing, r: dict, c: "_Collected") -> None:
    row, death = name_match_methods(li)
    for name, _cat, _w, _ev in (*c.signals, *c.year_gated):
        if row or (death and name in _DEATH_SIGNALS):
            c.name_matched.add(name)
            c.methods |= row | (death if name in _DEATH_SIGNALS else set())


def _drop_unconfirmed_names(li: Listing, r: dict, c: "_Collected") -> None:
    """Rule 57 (owner, 2026-12-27): a signal only a name supports stops counting once every
    second check failed (raw['name_check'], name_checks.py). It stays visible, marked not
    confirmed. A signal that is no longer name-based (a county record now states it) is kept."""
    refused = refused_signals(r, li.parcel_id)
    if not refused:
        return
    gone = {n for n, _c, _w, e in (*c.signals, *c.year_gated)
            if n in refused and (e in _WEAK_EVIDENCE or n in c.name_matched)}
    if not gone:
        return
    c.signals[:] = [x for x in c.signals if x[0] not in gone]
    c.events = [e for e in c.events if e[0] not in gone]
    c.year_gated = [x for x in c.year_gated if x[0] not in gone]
    c.years_unknown = c.years_unknown and bool(c.year_gated)
    c.recheck = c.recheck and c.years_unknown
    if gone & {"recorded_debt", "tax_lien", "tax_sale"}:
        c.big_old = c.two_year = False
    c.held.extend(f"name match not confirmed: {n}" for n in sorted(gone))


def _is_tax_sale_stage(li: Listing) -> bool:
    """A tax_sale row from a sale or suit source (a tax-foreclosure firm, an upset-bid list), as
    opposed to a delinquent roll typed tax_sale: a sale stage, so the year rule does not hold it."""
    return _ltype(li) == "tax_sale" and str(li.source or "") not in YEAR_ENUMERATING_SOURCES


#: Listing types of a record folded into a row under another record that still score (see the
#: 'life-event records folded in' block of _collect): facts about the owner, with no sale date or
#: sale lifecycle of their own on the merged row.
ABSORBED_LIFE_TYPES = frozenset({"estate_lead", "probate_notice", "divorce_notice"})


def absorbed_life_types(raw: dict, primary: str) -> list[tuple[str, list[str]]]:
    """[(listing type, the slugs of the sources that carried it)] of the life-event records a merged
    row absorbed (raw['also_seen_in'] entries with a listing_type in ABSORBED_LIFE_TYPES, written by
    Listing.merge), other than the row's own type. A filing-date source (liensnc) is context only, as
    it is when it is the base (A8)."""
    out: dict[str, list[str]] = {}
    asi = raw.get("also_seen_in") if isinstance(raw, dict) else None
    for d in asi if isinstance(asi, list) else ():
        if not isinstance(d, dict):
            continue
        t = d.get("listing_type")
        if t not in ABSORBED_LIFE_TYPES or t == primary:
            continue
        parts = [p for p in str(d.get("source") or "").split(".") if p]
        if any(p in FILING_DATE_SOURCES for p in parts):
            continue
        out.setdefault(t, []).extend(parts)
    return sorted(out.items())


_CHARLOTTE_CASE_SOURCE = "city_websites.charlotte_open_data"


def _charlotte_case_closed(li: Listing, r: dict, today: date) -> bool:
    """The city's own layer says this row's code case is closed (verification verdict of
    code_enforcement_charlotte). A closed case stays closed, so a `case_closed` answer holds after
    its TTL; a `refuted` one (no such case) holds only while it is current. A condemned row is
    another verifier's and is never touched."""
    if li.source != _CHARLOTTE_CASE_SOURCE or r.get("condemned"):
        return False
    for rec in records_of(r):
        if rec.get("verifier") == "code_enforcement_city_open_data":
            # the other Charlotte check: it governs only the code block, and on this feed the
            # listing type says the same thing ("no case at this address", R18)
            ev = rec.get("evidence") if isinstance(rec.get("evidence"), dict) else {}
            if rec.get("verdict") == "refuted" and ev.get("reason") == "no_case_at_address" and not is_expired(
                    rec, datetime(today.year, today.month, today.day, tzinfo=timezone.utc)):
                return True
            continue
        if rec.get("verifier") != "code_enforcement_charlotte":
            continue
        ev = rec.get("evidence") if isinstance(rec.get("evidence"), dict) else {}
        if rec.get("verdict") == "stale" and ev.get("reason") == "case_closed":
            return True
        if rec.get("verdict") == "refuted" and not is_expired(
                rec, datetime(today.year, today.month, today.day, tzinfo=timezone.utc)):
            return True
    return False


def _tax_read_day(li: Listing, r: dict) -> Optional[date]:
    """The last day anything read this row's tax bill: the source row, the county check that wrote
    the balance, or a later check that confirmed it."""
    days = [li.last_seen.date() if li.last_seen else None]
    owed = r.get("tax_owed") if isinstance(r.get("tax_owed"), dict) else {}
    days.append(to_date(owed.get("checked_at")))
    days += [to_date(rec.get("checked_at")) for rec in records_of(r)
             if rec.get("signal") in ("tax_lien", "tax_sale") and rec.get("verdict") == "confirmed"]
    return max((d for d in days if d), default=None)


def tax_bill_unread_since_due(li: Listing, r: dict, today: date) -> bool:
    """The only unpaid bill was not late on the last day anything read it. The due date passing
    does not show it went unpaid, so it is no delinquency until something reads it again (R6)."""
    read = _tax_read_day(li, r)
    return bool(read and read < today and not tax_not_yet_late(li, today) and tax_not_yet_late(li, read))


_GASTONIA_CASE_SOURCE = "counties_nc.gastonia_code_enforcement"
_SPARTANBURG_CONDEMNED_SOURCE = "counties_sc.spartanburg_condemned"


def _closed_code_case_drop(li: Listing, r: dict) -> set:
    """Signals a Gastonia or Spartanburg "no longer open" answer ends, expired or not (R18). The
    answer expires (14 and 30 days) but a closed case does not reopen by waiting, and a rescore
    after that put the signal back.

    Gastonia: holds while every case id on the row is one the check read about. A newer case
    brings a new id and the signal returns. On the case feed's own row the listing type and the
    distressed flag came from the same case, so they end too.
    Spartanburg: the county card no longer rates the building dilapidated. Its bare True block
    names no source, so this is for the condemned feed's own row only, and it stops holding once
    that feed has read the row again since the check."""
    drop: set = set()
    for rec in records_of(r):
        ev = rec.get("evidence") if isinstance(rec.get("evidence"), dict) else {}
        verifier, verdict = rec.get("verifier"), rec.get("verdict")
        if verifier == "code_enforcement_gastonia" and verdict == "stale" and ev.get("reason") == "case_closed":
            ce = r.get("code_enforcement")
            if not (isinstance(ce, dict) and ce.get("source") == "gastonia_cityview_locator"):
                continue
            now_ids = {str(v.get("case_id")) for v in ce.get("violations") or [] if isinstance(v, dict)}
            if now_ids and now_ids <= {str(i) for i in ev.get("claimed_case_ids") or []}:
                drop.add("code_enforcement")
                if li.source == _GASTONIA_CASE_SOURCE and not r.get("condemned"):
                    drop |= {"distressed", "distressed_condition"}
        elif (verifier == "code_enforcement_spartanburg" and verdict in ("stale", "refuted")
              and li.source == _SPARTANBURG_CONDEMNED_SOURCE and r.get("code_enforcement") is True):
            seen = li.last_seen.strftime("%Y-%m-%d") if li.last_seen else ""
            if seen <= str(rec.get("checked_at") or "")[:10]:
                drop |= {"code_enforcement", "distressed_condition"}
    return drop


def _type_evidence(lt: str, slugs: list[str], by_name: bool, *, helene: bool = False) -> str:
    """Evidence class of the listing-type signal."""
    if lt == "distressed":
        if helene:
            return REC
        return INF if any(s in _KEYWORD_DISTRESSED_SLUGS for s in slugs) else REC
    if lt == "lien_claim":
        return NO      # a party's claim matched to a property by name: never a record for HOT
    if lt in ("estate_lead", "divorce_notice", "bankruptcy"):
        return NJ      # a party record (obituary, summons, filing) matched to a property by name
    return REC


def _distressed_flag_counts(li: Listing, r: dict) -> bool:
    """raw['distressed'] as a PROPERTY source. Pickens set it for 3+ delinquency cycles, which
    is a tax fact and not physical distress (F5), so on that source it counts only when the
    assessor's condition code (raw['condition_cama']) says the same."""
    if not r.get("distressed"):
        return False
    if "pickens_delinquent_parcels" in _slugs(li):
        cc = r.get("condition_cama")
        return bool(isinstance(cc, dict) and cc.get("distressed"))
    return True


def _vacant_structure(r: dict, skip_sources: Optional[set] = None) -> bool:
    """A code officer confirmed the structure vacant or boarded up (raw['vacancy'], the
    Hendersonville register). `vacant_lot` is undeveloped land, not a vacant house, and the
    USPS vacancy figure is ZIP-level context; neither is a seller-pressure signal.
    `skip_sources`: block sources a refuted/stale verification ended ("vacant_structure:<source>",
    verification.core.qualifiers); such a block does not count."""
    for key in ("vacancy", "vacant"):
        v = r.get(key)
        if isinstance(v, dict) and (v.get("vacant") is True or v.get("boarded_up") is True):
            if block_suppressed(v, skip_sources or set()):
                continue
            return True
    return False


def _signals_ev(li: Listing, prior_price: Optional[float] = None,
                today: Optional[date] = None) -> list[tuple[str, str, int, str]]:
    return _collect(li, prior_price, today or date.today()).signals


def _signals_for(li: Listing, prior_price: Optional[float] = None,
                 today: Optional[date] = None) -> list[tuple[str, str, int]]:
    """Return (signal_name, category, weight) for one listing's distress signals.

    prior_price (optional) is the same listing's list price from the previous
    run's snapshot, used only for the price_cut MLS signal. Defaults to None so
    single-listing callers (and tests) keep working unchanged. `today` (default
    date.today()) is the reference date for the lifecycle rules: an ended sale or a
    closed upset-bid window contributes nothing."""
    return [(n, cat, w) for n, cat, w, _ev in _signals_ev(li, prior_price, today)]


# ---------------------------------------------------------------------------
# The tier rule, in ONE place
# ---------------------------------------------------------------------------
#: Owner decision 2026-12-27: HOT does not require two stacked problems.
RULE_HOT_ONE_PROBLEM = True
#: the weight from which a signal is a problem of its own rather than an attribute (the line F16
#: already draws for `non_attribute`)
_HOT_PROBLEM_MIN_WEIGHT = 12


def hot_problem_on_record(sigs: list) -> bool:
    """Is one of these (name, category, weight, evidence) signals a problem that can carry HOT by
    itself: a record (not a name match or an inference), not an attribute (a vacant lot, a senior
    exemption, a generic distressed tag) and not a divorce, which is never a qualifier alone.
    A debt figure with no problem signal beside it does not count either: on a listing-site row
    that figure is the asking price, never a payoff (owner 2026-12-22, item 6)."""
    return any(w >= _HOT_PROBLEM_MIN_WEIGHT and e == REC and n not in _DIVORCE_SIGNALS and n != "recorded_debt"
               for n, _c, w, e in sigs)


def _tier(stack: int, score: float, eq_ok: bool, mailable: bool,
          absentee: bool, senior_survives: bool, *,
          eq_evidenced: Optional[bool] = None, record_linked: bool = True,
          non_attribute: bool = True, hot_problem: bool = True) -> str:
    """The distressed-lane HOT/WARM/COLD rule.

    Extracted from `score_board` so `retract_equity_rank` can re-derive a tier
    after the equity term is pulled out from under it without restating the
    rule. A second hand-written copy of `stack >= 2 and eq_ok and ...` is how a
    retraction comes to disagree with the scorer it is retracting.

    The three keyword arguments are the evidence gates and default to "not a
    constraint", so a caller with only the six original arguments gets the original rule:
      eq_evidenced  HOT needs equity that rests on a recorded fact (F4). None = unknown = ok.
      record_linked HOT needs at least one signal that is a record about the property (F6).
      non_attribute the absentee route to WARM needs an event, not just an 8-point attribute
                    such as a senior exemption (F16).
      hot_problem   HOT on ONE problem (owner 2026-12-27: two stacked problems are not
                    required) needs that problem to be a real one on a record, not an
                    attribute of the property or owner (hot_problem_on_record).
    """
    hot_eq = eq_ok and (eq_evidenced is not False)
    problems = stack >= 2 or (RULE_HOT_ONE_PROBLEM and stack >= 1 and hot_problem)
    if problems and hot_eq and mailable and not senior_survives and record_linked:
        return "HOT"
    if stack >= 2 or (score >= 28 and eq_ok) or (absentee and stack >= 1 and score >= 20 and non_attribute):
        return "WARM"
    return "COLD"


def _derive_base_tier(ds: dict, eq_ok: bool, eq_evidenced: Optional[bool]) -> str:
    """The tier of a published `distress_stack` before the floors (_derive_tier): the base rule
    plus the lane, the caps and the bidder title gates. `score_board` and `retract_equity_rank`
    both come through here, so a retraction cannot disagree with the scorer it retracts. Reads only fields the
    stack itself carries; an older stack that lacks the newer fields gets the older behaviour."""
    if ds.get("scope_capped"):
        return "COLD"                              # a flip outside the 18 footprint counties
    if ds.get("stale_reason"):
        return "COLD"                              # F2: the event is over
    senior = bool(ds.get("surviving_senior_debt_risk"))
    bidder = bool(ds.get("bidder"))
    title = ds.get("title_status")
    stayed = bool(ds.get("stay"))
    if ds.get("lane") == "foreclosure":
        # F7: a bidder's lead. Days to sale and title risk decide it, not a mailable owner or equity.
        if senior:
            return "COLD"                          # F18: a junior lien leaves the senior debt with the buyer
        linked = ds.get("record_linked", True)     # a sale whose parcel came from a name search is not one to drive to
        return "HOT" if (title == "clean" and not stayed and linked) else "WARM"
    tier = _tier(ds.get("stack") or 0, ds.get("score") or 0, eq_ok,
                 bool(ds.get("contactable")), bool(ds.get("absentee")), senior,
                 eq_evidenced=eq_evidenced, record_linked=ds.get("record_linked", True),
                 non_attribute=ds.get("non_attribute", True), hot_problem=ds.get("hot_problem", True))
    if bidder:
        if senior:
            return "COLD"                          # F18
        if tier == "HOT" and title != "clean":
            tier = "WARM"                          # F18: unknown or missing title risk is not HOT-eligible
    if stayed and tier == "HOT":
        tier = "WARM"                              # F3: a stayed foreclosure will not be sold on schedule
    if ds.get("hot_blocked") and tier == "HOT":
        tier = "WARM"                              # vacant lot beside tax signals only (2026-12-22)
    lot = ds.get("without_lot")
    if tier == "WARM" and lot and _tier(
            lot.get("stack") or 0, lot.get("score") or 0, eq_ok, bool(ds.get("contactable")),
            bool(ds.get("absentee")), senior, eq_evidenced=eq_evidenced,
            record_linked=lot.get("record_linked", True),
            non_attribute=lot.get("non_attribute", True)) == "COLD":
        ds["lot_alone_no_warm"] = True             # only the vacant lot lifted it (2026-12-27)
        tier = "COLD"
    return tier


#: Owner decision 2026-10-07: a big, old property-tax delinquency (enrichment_tax_owed.tax_big_old:
#: $7,000+ already late, 2+ levy years late) whose owner can be reached (a mailing address or a
#: phone on file, owner_contact_on_file) is at least WARM. A floor only: it raises COLD to WARM,
#: never lowers a tier, never opens HOT (the HOT gate is unchanged), and does not lift a row an
#: ended event (F2), a surviving senior lien (F18) or the footprint cap holds at COLD. Rows with no
#: contact keep their tier (the dashboard's 'Big old tax' filter and the unlock list still show
#: them). The stack records it: ds['tax_big_old'] = 'contact' | 'no_contact', and
#: ds['tier_floor'] = 'tax_big_old' when the floor raised the tier.
BIG_OLD_TAX_WARM_FLOOR = "WARM"


def big_old_tax(li: Listing, today: Optional[date] = None) -> bool:
    """The row's property-tax balance is big and old (enrichment_tax_owed.tax_big_old). Never for
    another lien's row (an SC DEW / DOR lien, a LiensNC filing, an eCourts judgment)."""
    if other_lien_listing(li):
        return False
    return _tax_big_old_raw(li.raw if isinstance(li.raw, dict) else {}, li.state, li.county,
                            li.source, today)


def owner_contact_on_file(active: list[Listing]) -> bool:
    """A mailing address or a phone for the owner on any listing of the group, counted the way the
    board already counts them: the scorer's own `contactable` (raw['owner_mailing'] read through
    mailing_dict) and analytics_dashboard._has_mailing / _has_phone (skip-trace mailing, a usable
    owner_phone by enrichment_sc_phone.is_owner_phone_usable, the gate the dashboard's
    ownerPhoneBlock mirrors, or skip-trace phone numbers)."""
    for li in active:
        r = li.raw if isinstance(li.raw, dict) else {}
        st = r.get("skip_trace") if isinstance(r.get("skip_trace"), dict) else {}
        if (mailing_dict(r.get("owner_mailing")).get("mailing") or st.get("owner_mailing_address")
                or is_owner_phone_usable(r.get("owner_phone")) or st.get("phone_numbers")):
            return True
    return False


#: Owner decision 2026-12-24 ("D"): an NC property two or more completed years behind on its
#: property tax, with an unpaid 2025 bill showing, is at least WARM. The decision was made on a
#: checked LIST of rows, so the floor is for rows that carry the approval stamp
#: raw['tax_two_year_warm'] (scripts/apply_two_year_tax_warm.py) and only while every condition of
#: two_year_tax_hold() still holds on the row: a later pass keeps the tier, takes it back when the
#: row stops qualifying (paid, sold, a county check says otherwise), and never raises a row the
#: owner has not approved. A parcel has ONE tier, so the other rows on an approved row's parcel
#: show it too (accepted with the list, 2026-12-24). The stack records ds['tax_two_year_warm'] = 'approved' and
#: ds['tier_floor'] = 'tax_two_year' when the floor raised the tier.
TWO_YEAR_TAX_STAMP = "tax_two_year_warm"
#: raw key on a row the list check REMOVED (an extra copy of an approved property, an owner that is
#: not a seller, ...): {'reason': ...}. Such a row never takes the floor, not even through the
#: tier its parcel shares with an approved row, so one property is not listed WARM twice.
TWO_YEAR_TAX_EXCLUDED = "tax_two_year_excluded"
#: board categories the owner decided are not leads and get neither score (docs/DPA_LEAD_RULES.md
#: 1.0 items 5, 6 and 8; 2B D4 for personal-property bills). The labelling pass writes
#: raw['board_category']; a row typed reo is bank-owned whether or not the pass has reached it.
#: Such a row stays on the board with its facts and never sits above COLD.
UNSCORED_CATEGORIES = frozenset({"bank_owned", "listed_for_sale", "registry_site", "personal_property_bill",
                                 "duplicate_row"})


#: sources whose rows are ordinary asking-price listings found by a keyword (rule 6): the scorer
#: labels and unscores them itself, so a newly landed row needs no separate labelling pass
KEYWORD_LISTING_SOURCES = frozenset({"national.craigslist_fsbo", "national.landandfarm", "national.landwatch"})

#: rules 20, 21, 23, 35 and 73: an unscored row has no score either, not only a COLD tier
RULE_UNSCORED_ZERO_SCORE = True


def unscored_category(li) -> str | None:
    """The owner-decided unscored category of a row, or None."""
    raw = li.raw if isinstance(getattr(li, "raw", None), dict) else {}
    cat = raw.get("board_category")
    if isinstance(cat, str) and cat in UNSCORED_CATEGORIES:
        return cat
    if raw.get("duplicate_of"):
        return "duplicate_row"            # the same county parcel is already on another row
    lt = getattr(li, "listing_type", None)
    lt = str(getattr(lt, "value", lt) or "")
    if str(getattr(li, "source", "") or "") in KEYWORD_LISTING_SOURCES:
        return "listed_for_sale"
    if lt == "tax_sale_overage":
        return "surplus"                  # rule 73: money left after a sale, not a property lead
    return "bank_owned" if lt == "reo" else None
TWO_YEAR_TAX_WARM_FLOOR = "WARM"
#: the newest bill that must still show unpaid, and the oldest year counted (older years are past
#: North Carolina's ten-year collection limit by the time anyone acts)
TWO_YEAR_TAX_UNPAID_BILL_YEAR = 2025
TWO_YEAR_TAX_OLDEST_YEAR = 2017
#: owners that are not a person to call: government, utilities, owners' associations, churches,
#: cemeteries, lodges (call_ready.owner_kind covers 'government'; this reads the name itself)
_NOT_A_SELLER_OWNER_RE = re.compile(
    # whole words (a surname such as POWERS, WATERS, CHURCHILL or HOANG is a person) ...
    r"\b(?:CHURCH|BAPTIST|METHODIST|PRESBYTERIAN|HOLINESS|A ?M ?E ZION|CEMETERY|CEM|MEMORIAL PARK|LODGE|"
    r"MASONIC|HOA|POA|HOMEOWNERS|ASSOCIATION|ELECTRIC MEMBERSHIP|EMC|POWER|WATER|SEWER|RAILROAD|"
    r"RAILWAY|TELEPHONE|COUNTY OF|CITY OF|TOWN OF|STATE OF|UNITED STATES|BOARD OF EDUCATION|"
    r"HOUSING AUTHORITY|DEPT|DEPARTMENT|NCDOT|DUKE ENERGY|"
    # added from the list check of 2026-12-24 (74 owners read by hand)
    r"ASSOC|CLUB|COA|HOUSING|BAPT|CATHEDRAL|WORSHIP|LEGION|COMMISSION|COMMUNITY|OWNERS|FREEWILL|"
    r"TABERNACLE|FIRE DEP\w*|VOL FIRE|SECRETARY OF|URBAN DEVELOPMENT)\b"
    # ... and word stems
    r"|\b(?:MINISTR|UTILIT|CEMET|PROPERTY OWNERS ASS|OWNERS ASSOC)", re.I)
#: LODGE alone is also a surname: it counts only with another word of a lodge's name
_LODGE_SURNAME_RE = re.compile(r"^\s*LODGE\b|\bLODGE\s*(?:,|$)", re.I)


def _year_of(v: Any) -> Optional[int]:
    """The year in a date written 2025-06-01, 06/01/2025 or 2025."""
    m = re.search(r"(?<!\d)(19|20)\d{2}(?!\d)", str(v or ""))
    return int(m.group(0)) if m else None


def _recent_deed_to_another(raw: dict, owner: Any, since_year: int) -> bool:
    """A deed or sale dated `since_year` or later to someone who shares no name with the row's
    owner: a grantee on a deed block, or the land records' current owner after a recorded sale."""
    from .call_ready import names_agree
    deeds: list[tuple[Any, str]] = []
    dl = raw.get("deed_latest")
    if isinstance(dl, dict):
        deeds.append((dl.get("bound_on") or dl.get("date"), " ".join(map(str, dl.get("grantees") or []))))
    dc = raw.get("deed_chain")
    if isinstance(dc, dict):
        for t in dc.get("transfers") or []:
            if isinstance(t, dict):
                deeds.append((t.get("date") or t.get("recorded"), str(t.get("grantee") or t.get("grantees") or "")))
    ls = raw.get("last_sale")
    if isinstance(ls, dict):
        deeds.append((ls.get("date"), str(ls.get("buyer") or ls.get("grantee") or "")))
    gis = raw.get("gis")
    if isinstance(gis, dict) and isinstance(gis.get("last_sale"), dict):
        deeds.append((gis["last_sale"].get("date") or gis["last_sale"].get("year"), str(gis.get("owner") or "")))
    return any((_year_of(dt) or 0) >= since_year and str(to).strip() and names_agree(owner, to) is False
               for dt, to in deeds)


def two_year_tax_hold(li: Listing, today: Optional[date] = None) -> Optional[str]:
    """Why this row does NOT get the two-year tax floor, or None when it does. Read top to bottom:
    the first reason that applies is returned."""
    raw = li.raw if isinstance(li.raw, dict) else {}
    if isinstance(raw.get(TWO_YEAR_TAX_EXCLUDED), dict):
        return "removed_at_list_check"
    if not isinstance(raw.get(TWO_YEAR_TAX_STAMP), dict):
        return "not_approved"
    if not str(li.owner_name or "").strip():
        return "no_owner_name"
    if str(li.state or "").upper() != "NC":
        return "not_nc"
    standing = tax_years_standing(li, today)
    under_two = not standing or standing[0] not in ("2_to_4_years", "5_plus_years")
    county_says_one = county_late_years(li, today)[0] is not None
    if under_two and not county_says_one:
        return "under_two_completed_years"
    from .verification.core import records_of
    checks = [r for r in records_of(raw) if r.get("signal") in ("tax_lien", "tax_sale")
              and r.get("verdict") in ("confirmed", "stale", "refuted")]
    ended = [r for r in checks if r.get("verdict") in ("stale", "refuted")]
    if any(not bill_not_late(r) for r in ended):
        return "county_check_says_paid"                 # any such answer on the row, expired or not
    if ended:
        return "county_check_bill_not_late"             # nothing paid, nothing past due either
    confirmed = sorted((r for r in checks if r.get("verdict") == "confirmed"),
                       key=lambda r: str(r.get("checked_at") or ""))
    if any((r.get("evidence") or {}).get("owner_match") == "different" for r in confirmed):
        return "county_shows_another_owner"
    by_year = ((confirmed[-1].get("evidence") or {}).get("delinquent_by_year") if confirmed else None)
    if isinstance(by_year, dict) and by_year:
        # the county's own per-year answer must itself show an unpaid latest bill and two late
        # years in the counted range; otherwise it contradicts the roll the row was scraped from
        late = [y for y, amt in by_year.items() if amt and str(TWO_YEAR_TAX_OLDEST_YEAR) <= str(y)
                <= str(TWO_YEAR_TAX_UNPAID_BILL_YEAR)]
        if str(TWO_YEAR_TAX_UNPAID_BILL_YEAR) not in {str(y) for y in by_year} or len(late) < 2:
            return "county_check_contradicts"
    if under_two:
        return "county_check_contradicts"      # the county's newest answer shows one year
    cleared = raw.get("tax_check_cleared")
    if isinstance(cleared, dict) and not any(
            str(r.get("checked_at") or "")[:10] > str(cleared.get("at") or "9999") for r in checks):
        # scripts/clear_wrong_tax_checks.py took a check back; only one made on a LATER day counts
        return "county_check_taken_back"
    st = _tax_year_status(raw, li.state, li.county, today) or {}
    if st.get("basis") == "single_year":
        return "years_inferred_from_one_bill"
    from .call_ready import owner_kind
    name = str(li.owner_name or "")
    hit = _NOT_A_SELLER_OWNER_RE.search(name)
    if hit and hit.group(0).upper() == "LODGE" and _LODGE_SURNAME_RE.search(name) \
            and len(_NOT_A_SELLER_OWNER_RE.findall(name)) == 1:
        hit = None
    if owner_kind(li) == "government" or hit:
        return "owner_not_a_seller"
    years = [y for y in (st.get("delinquent_years") or []) if isinstance(y, int)]
    if not years:
        return "years_not_listed"
    counted = [y for y in years if y >= TWO_YEAR_TAX_OLDEST_YEAR and _year_is_completed(y, li.state, today)]
    if len(counted) < 2:
        return "under_two_counted_years"
    unpaid = set(years) | {y for y in (st.get("not_yet_late_years") or []) if isinstance(y, int)}
    if TWO_YEAR_TAX_UNPAID_BILL_YEAR not in unpaid:
        return "no_unpaid_latest_bill"
    if _recent_deed_to_another(raw, li.owner_name, 2025):
        return "possible_sale"
    return None


def _drop_floor(ds: dict) -> None:
    """Take a floor and its label off a stack (a new list: stacks share nothing)."""
    ds.pop("tier_floor", None)
    labels = ds.get("labels")
    if labels and LABEL_DEATH_NOT_VERIFIED in labels:
        rest = [x for x in labels if x != LABEL_DEATH_NOT_VERIFIED]
        if rest:
            ds["labels"] = rest
        else:
            ds.pop("labels")


def _tier_floor(ds: dict, tier: str) -> str:
    """BIG_OLD_TAX_WARM_FLOOR, TWO_YEAR_TAX_WARM_FLOOR and ESTATE_ABSENTEE_WARM_FLOOR on a derived
    tier; records ds['tier_floor'] when one applies."""
    _drop_floor(ds)
    if (tier == "COLD" and ds.get("tax_big_old") == "contact" and not ds.get("stale_reason")
            and not ds.get("scope_capped") and not ds.get("surviving_senior_debt_risk")):
        ds["tier_floor"] = "tax_big_old"
        return BIG_OLD_TAX_WARM_FLOOR
    if (tier == "COLD" and ds.get(TWO_YEAR_TAX_STAMP) == "approved" and not ds.get("stale_reason")
            and not ds.get("scope_capped") and not ds.get("surviving_senior_debt_risk")
            and {"tax_lien", "tax_sale", "tax_lien_chronic"} & set(ds.get("signals") or [])):
        ds["tier_floor"] = "tax_two_year"
        return TWO_YEAR_TAX_WARM_FLOOR
    # estate_proof is on the stack only for a parcel with a property to go to. A tax hold does not
    # block this floor: it rests on the estate fact, not on the tax.
    if (tier == "COLD" and ds.get("estate_proof") and (ds.get("absentee") or ds.get("out_of_state"))
            and not ds.get("stale_reason") and not ds.get("scope_capped")
            and not ds.get("surviving_senior_debt_risk")):
        ds["tier_floor"] = "estate_absentee"
        ds["labels"] = [*(ds.get("labels") or []), LABEL_DEATH_NOT_VERIFIED]
        return ESTATE_ABSENTEE_WARM_FLOOR
    return tier


def _derive_tier(ds: dict, eq_ok: bool, eq_evidenced: Optional[bool]) -> str:
    """The FULL tier of a published `distress_stack`: _derive_base_tier, then the floors
    (_tier_floor), then the SC sold-at-tax-sale cap. `score_board` and `retract_equity_rank` both
    come through here."""
    if ds.get("unscored_category"):
        return "COLD"                              # a late retraction must not lift an unscored row
    return _sold_cap(ds, _tier_floor(ds, _derive_base_tier(ds, eq_ok, eq_evidenced)))


def owner_sold(rows: list) -> Optional[dict]:
    """Owner rule 2026-12-31: sold properties are not leads. The parcel counts as sold when a row
    on it holds a strong "deed out: yes" and no other row names a different owner (that one may be
    the buyer, with a problem of their own)."""
    from .call_ready import names_agree
    sold = [li for li in rows if deed_out_sold((li.raw or {}).get("deed_out"))]
    if not sold:
        return None
    for li in rows:
        if li not in sold and li.owner_name \
                and all(names_agree(s.owner_name, li.owner_name, 1) is False for s in sold):
            return None
    return {"deed_date": max(str(((li.raw["deed_out"].get("instrument") or {}).get("date")
                                  or (li.raw["deed_out"].get("instrument") or {}).get("recorded")
                                  or ""))[:10] for li in sold)}


def _sold_cap(ds: dict, tier: str) -> str:
    """Owner decision 2026-12-27: an SC parcel sold at tax sale (redemption over, or still
    running) is not a distressed-lane lead, whatever else is on it (sc_tax_stage.
    sc_tax_sale_status). The row and its facts stay; the foreclosure lane is untouched."""
    sold = ds.get("sc_sold")
    out = bool(sold) and sold.get("status") in SOLD_OUT_OF_DISTRESS
    if not (out or ds.get("owner_sold")) or ds.get("lane") == "foreclosure":
        return tier
    if tier != "COLD":
        ds["tier_withheld"] = tier
        _drop_floor(ds)
    return "COLD"


def retract_equity_rank(li: Listing) -> bool:
    """Pull the equity term out of an already-published ``distress_stack``.

    The ranking half of a LATE retraction. `enrichment_board_qa` can only learn
    that a county appraisal is stamped across hundreds of parcels once every
    lead is in memory, which is after `score_board` has already banded and
    tiered them. Withholding the equity FIGURE at that point is not enough: the
    tier computed from it is still sitting on the card, and a HOT tier is an
    instruction to spend money contacting an owner.

    Copies the stack before mutating. (`score_board` now gives each listing its own copy
    too, but this stays defensive: the stack may have been shared by an older run.)
    Returns True when a band was actually removed.
    """
    raw = li.raw if isinstance(li.raw, dict) else None
    if not raw:
        return False
    ds = raw.get("distress_stack")
    if not isinstance(ds, dict) or ds.get("equity_band") is None:
        return False
    ds = dict(ds)
    ds.pop("equity_band_fc", None)
    eq = raw.get("equity")
    if (reader_basis(li) != ARV and isinstance(eq, dict) and eq.get("pct_as_is") is not None
            and not eq.get("as_is_conflict")):
        # an ARV retraction: the as-is band it did not build on stands
        raw["distress_stack"] = ds
        return False
    ds["equity_band"] = None
    ds["equity_retracted"] = True
    ds["equity_evidenced"] = False
    ds["tier"] = _derive_tier(ds, False, False)
    raw["distress_stack"] = ds
    return True


def _equity_info(li: Listing, basis: Optional[str] = None) -> tuple[Optional[str], bool, bool]:
    """(band, evidenced, value_conflict): the seller's equity (equity − payoff − liens, priced
    on `basis`: ARV for the foreclosure lane, as-is for the distressed lane, see value_basis
    and equity_pct_for_ranking; None = decide from the row) banded, whether the
    payoff behind it is a recorded fact (F4), and whether the as-is anchor itself failed its
    own sanity check (enrichment_equity.as_is_value_implausible) -- in which case band is
    always None: a value conflict publishes no band at all, not even the ROI fallback.

    No equity figure means no band. The flip-ROI fallback was removed (as-is only: ROI is
    after-repair value minus costs, not the owner's equity).

    ARV TRUST GATE — the ranking half of the same decision enrichment_equity
    makes about the figure. BOTH inputs to this function are ARV-derived:
    `equity.pct` is (ARV − payoff − liens) / ARV, and the `roi_pct` fallback is
    ARV minus every cost over cash in. So on a valuation the board will not bid
    off, this function has nothing left to read that is worth ranking on, and it
    says so by returning None.

    IT IS NOT ENOUGH that enrichment_equity now withholds the figure. This runs
    over whatever raw['equity'] is on the Listing, and on a board carried over
    from a run that predates that gate — or one patched by a script that
    refreshes the valuation without re-running the equity engine — the stale
    figure is still sitting there. A gate that only holds when the writer ran
    first is not a gate; the check is repeated here, off the same
    `grading.arv_trust`, so the two cannot drift.

    WHAT RETURNING None COSTS, and why that is the right price. The band feeds the HOT
    gate (`eq_ok`), one WARM route (`score >= 28 and eq_ok`), and the published
    `distress_stack.equity_band`. None closes exactly those. A contradicted lead can
    therefore no longer reach HOT, which is correct, because HOT is an instruction to spend money
    contacting an owner, and equity is the ONLY term in that rule that comes from the
    valuation. What it does NOT close is `stack >= 2` or the absentee route: those are built
    from probate, tax delinquency, code enforcement and divorce records, which are
    independent of the ARV and are not impugned by a bad comp set.

    TWO CASES `arv_trust` CANNOT SEE, both added after it:

      * A calc block with no `arv_expected`, no `arv_withheld` and no flags classifies "ok".
        The valuation still ran and came back empty, and any equity on such a lead was
        computed off market_value / tax_value x 1.25 by `enrichment_equity._arv`. Same test,
        same function: `enrichment_equity.valuation_ran_without_arv`.
      * The `withheld` MARKER: the only signal that survives a late CROSS-ROW retraction
        (`enrichment_board_qa` retracts equity on a county appraisal stamped across hundreds
        of parcels).
    """
    raw = li.raw or {}
    calc = raw.get("calc") or {}
    basis = basis or value_basis(li)
    eqb = raw.get("equity") or {}
    # The ARV gate applies to the ARV basis only: a bad ARV says nothing about as-is value.
    if basis == ARV:
        if isinstance(calc, dict):
            if arv_trust(calc.get("arv_flags"), calc.get("arv_expected"),
                         calc.get("arv_withheld")) in ARV_TRUST_BLOCKS_DERIVED:
                return None, False, False
        if valuation_ran_without_arv(li):
            return None, False, False
        if eqb.get("withheld"):
            return None, False, False
    vc = raw.get("value_check")
    if isinstance(vc, dict) and vc.get("status") == "unverified" and vc.get("board_value") == li.market_value:
        return None, False, True      # the county shows another value and no county page settles it
    if eqb.get("as_is_conflict"):
        # The as-is anchor failed its own sanity check (enrichment_equity.
        # as_is_value_implausible). "Don't trust this row's valuation" -- not "fall
        # back to ROI", which is just as ARV-derived as the figure we are distrusting.
        return None, False, True
    pct, is_as_is = equity_pct_for_ranking(eqb, basis, calc=calc, assessed=li.assessed_value)
    if basis == AS_IS and not is_as_is and valuation_ran_without_arv(li):
        return None, False, False      # a figure with no first term on file (see above)
    if pct is not None:
        # as-is ranking reads the payoff picked against as-is value, when the block has one
        own = basis == AS_IS and "payoff_estimate_as_is" in eqb
        src = eqb.get("payoff_source_as_is" if own else "payoff_source")
        flag = eqb.get("evidenced_as_is" if own else "evidenced")
        if isinstance(flag, bool):
            evidenced = flag
        else:       # an older block with no flag
            evidenced = equity_is_evidenced({"pct": pct, "payoff_source": src,
                                             "confidence": eqb.get("confidence")})
        # nor is an asking price (a block stored before the equity engine stopped reading it)
        if evidenced and str(src or "").endswith("opening_bid") and is_asking_price_row(li):
            evidenced = False
        # a tax balance is never evidence of the mortgage or total payoff, whatever it is labelled
        # (checked here as well: a stored flag may have been computed before this rule)
        if evidenced and debt_is_tax_balance(li, src):
            evidenced = False
        if pct >= 0.40:
            return "high", evidenced, False
        if pct >= 0.15:
            return "med", evidenced, False
        return "low", evidenced, False   # includes underwater (negative pct)
    return None, False, False


def _equity_band(li: Listing) -> Optional[str]:
    """Seller's REAL equity band (high / med / low / None). See `_equity_info`, which also
    says whether the equity is evidenced."""
    return _equity_info(li)[0]


_PARCEL_JUNK = re.compile(r"[^A-Za-z0-9]")


def _parcel_key(li: Listing, suspicious_keys: frozenset = frozenset()) -> str:
    """Group key: state + county + parcel. The old key was state + parcel, so the same
    number in two counties fused unrelated properties, and so did every placeholder ("N/A",
    "0", "TBD", "UNKNOWN": one key per state). An id with no digit, under four characters
    after stripping, or all zeros is not a parcel number and ungroups (F9).

    suspicious_keys (audit 2026-09-22): dedupe.suspicious_parcel_keys(listings) computed once
    per score_board call, a set of Listing.dedupe_key() strings. A parcel id can look real (14
    digits, passes every check above) and still not describe one property -- a lien-agent
    filing batch citing a subdivision's master-tract PIN for every lot before the county
    splits it (Pender County 3208-90-5620-0000 covered 216 distinct addresses in one run).
    Grouping by it would stack 216 unrelated properties' distress signals into one. Checked via
    li.dedupe_key() itself (not a reconstruction of this function's own "p:..." format, which
    differs cosmetically) so the two can never drift out of sync."""
    if suspicious_keys and li.dedupe_key() in suspicious_keys:
        return f"id:{id(li)}"  # a real-looking id shared by too many real addresses: ungroup
    pid = _PARCEL_JUNK.sub("", (li.parcel_id or "")).lower()
    if len(pid) >= 4 and any(ch.isdigit() for ch in pid) and set(pid) != {"0"}:
        county = re.sub(r"\s+county$", "", (li.county or "").strip(), flags=re.I).lower() or "?"
        return f"p:{(li.state or '').upper()}:{county}:{pid}"
    return f"id:{id(li)}"  # ungrouped


# ---------------------------------------------------------------------------
# Prior-run price index (price_cut)
# ---------------------------------------------------------------------------
_CHUNK = 1 << 20   # read size of the streaming snapshot reader


def _stream_json_rows(path: Path) -> Iterator[dict]:
    """Yield the rows of a JSON array file (plain or .gz) one at a time. The old reader did
    `json.loads(path.read_text())` on a 1.1 GB file, which holds the text and the parsed
    board at once (audit F17); this holds one 1 MB chunk."""
    dec = json.JSONDecoder()
    buf = ""
    opener = gzip.open if str(path).endswith(".gz") else open
    with opener(path, "rt", encoding="utf-8") as f:
        while True:
            chunk = f.read(_CHUNK)
            if chunk:
                buf += chunk
            elif not buf.strip():
                return
            i = 0
            while True:
                while i < len(buf) and buf[i] in " \n\r\t,[":
                    i += 1
                if i >= len(buf) or buf[i] == "]":
                    break
                try:
                    obj, j = dec.raw_decode(buf, i)
                except ValueError:
                    break                      # the object continues in the next chunk
                yield obj
                i = j
            buf = buf[i:]
            if not chunk:
                # a clean file ends at the closing bracket; anything else is a truncated or
                # corrupt snapshot, which must not read as "no prior prices"
                if buf.strip() not in ("", "]"):
                    raise ValueError("snapshot ends mid-row (truncated or corrupt JSON)")
                return


def _prior_price_index(previous_path: Optional[Path]) -> dict[str, float]:
    """Build {dedupe_key: prior list_price} from the previous run's snapshot.

    Reuses the same docs/listings.json snapshot enrichment_pulled_sales.py reads
    (the cross-run diff). We only need each prior listing's identity + list
    price, so this is a lightweight STREAMING read (no whole-file parse and no full Listing
    hydration). Keyed by Listing.dedupe_key() so it matches the current run's listings.

    The slim `.gz` sibling of the snapshot carries every field used here and is far smaller,
    so it is preferred when it exists. A read error is logged and counted in `LAST_STATS`
    (price_cut is silently off without it), never swallowed without a trace.
    """
    if previous_path is None:
        previous_path = Path("docs/listings.json")
    previous_path = Path(previous_path)
    gz = previous_path if str(previous_path).endswith(".gz") else Path(str(previous_path) + ".gz")
    src = gz if gz.exists() else previous_path
    if not src.exists():
        return {}

    from .models import ListingType, PropertyKind
    lt_map = {lt.value: lt for lt in ListingType}
    pk_map = {pk.value: pk for pk in PropertyKind}

    idx: dict[str, float] = {}
    try:
        for d in _stream_json_rows(src):
            if not isinstance(d, dict):
                continue
            price = d.get("opening_bid")
            try:
                price = float(price) if price is not None else None
            except (TypeError, ValueError):
                price = None
            if not price or price <= 0:
                continue
            # Minimal Listing for a stable dedupe_key (same fields the key uses).
            try:
                li = Listing(
                    source=d.get("source") or "prior",
                    source_url=d.get("source_url") or "prior",
                    listing_type=lt_map.get(d.get("listing_type") or "unknown", ListingType.UNKNOWN),
                    property_kind=pk_map.get(d.get("property_kind") or "unknown", PropertyKind.UNKNOWN),
                    street_address=d.get("street_address"),
                    city=d.get("city"),
                    state=d.get("state"),
                    zip_code=d.get("zip_code"),
                    county=d.get("county"),
                    parcel_id=d.get("parcel_id"),
                    case_number=d.get("case_number"),
                )
            except Exception:
                continue
            key = li.dedupe_key()
            # Keep the highest prior price on key collision: a real markdown should
            # measure against the listing's earlier (higher) ask, not a stale low.
            if key not in idx or price > idx[key]:
                idx[key] = price
    except Exception as exc:  # noqa: BLE001
        log.warning("distress_score.prior_index_failed", path=str(src), error=str(exc)[:200])
        LAST_STATS["price_index_error"] = str(exc)[:200]
        return {}
    return idx


# ---------------------------------------------------------------------------
# Scoring one parcel group
# ---------------------------------------------------------------------------
def _copy_ds(ds: dict) -> dict:
    """A copy of a stack that shares no mutable child with the original. The stack is flat
    apart from lists (`categories`, `signals`) and small flat dicts (`evidence`, `stay`), so
    one level of copying is enough; `copy.deepcopy` did the same job at four times the cost on
    170,000 rows."""
    return {k: (list(v) if isinstance(v, list) else dict(v) if isinstance(v, dict) else v)
            for k, v in ds.items()}


def _as_today(today) -> date:
    if today is None:
        return date.today()
    return today.date() if isinstance(today, datetime) else today


_DIVORCE_SIGNALS = frozenset({"divorce", "divorce_notice"})
#: A tax or title story (docs/DPA_LEAD_RULES.md 2.1 to 2.4): unpaid tax, a death or estate, a
#: foreclosure. The modifiers of 2.5 to 2.9 are not in it.
_STORY_SIGNALS = frozenset({"tax_lien", "tax_sale", "tax_lien_chronic", "estate_lead", "probate",
                            "probate_notice", "probate_deed", "lis_pendens", "foreclosure_sale",
                            "sheriff_sale", "court_sale", "upset_bid", "auction"})


def _tax_caution(active: list[Listing], arrears: Optional[float]) -> dict:
    """The label a 5+ year tax row shows, with the arrears set against the as-is value when the
    row has both (docs/DPA_LEAD_RULES.md 2.1: arrears can eat the equity)."""
    out: dict = {"text": TAX_CAUTION_TEXT}
    as_is = None
    for li in active:
        calc = (li.raw or {}).get("calc") if isinstance(li.raw, dict) else None
        v = calc.get("as_is_value") if isinstance(calc, dict) else None
        if isinstance(v, (int, float)) and v > 0:
            as_is = float(v)
            break
    if arrears and as_is:
        pct = round(100.0 * arrears / as_is, 1)
        out.update(arrears=round(arrears, 2), as_is_value=round(as_is), arrears_pct_of_value=pct,
                   debt_vs_value="small" if pct < 10 else "large" if pct >= 25 else "moderate")
    return out


def _pick_equity(infos: list) -> tuple:
    """Best (band, evidenced, conflict) across a parcel's rows."""
    return (next((i for i in infos if i[0] in ("high", "med") and i[1]), None)
            or next((i for i in infos if i[0] in ("high", "med")), None)
            or next((i for i in infos if i[0]), (None, False, False)))


def _categories(sigs: list) -> tuple:
    """(categories, weight per category, evidence per category, record-linked, counted toward the
    stack, not counted, signals per category) of a parcel's signals."""
    by_cat: dict[str, list[tuple[str, int, str]]] = {}
    for n, c, w, e in sigs:
        by_cat.setdefault(c, []).append((n, w, e))
    categories = sorted(by_cat)
    cat_w: dict[str, int] = {}
    cat_ev: dict[str, str] = {}
    for c, items in by_cat.items():
        top = max(items, key=lambda it: (it[1], _EVIDENCE_ORDER[it[2]]))
        cat_w[c] = top[1]
        if top[2] in _WEAK_EVIDENCE:
            # the signal that SUPPLIES the score is a name match: a low-weight record beside it
            # (an 8-point exemption beside a 20-point name-joined probate) must not launder it
            cat_ev[c] = top[2]
        else:
            # otherwise the category is as strong as its best non-name signal: a derived upset-bid
            # window (inferred, 22) beside the tax lien it belongs to (record, 20) is a record
            cat_ev[c] = max((it[2] for it in items if it[2] not in _WEAK_EVIDENCE),
                            key=_EVIDENCE_ORDER.__getitem__)
    strong = [c for c in categories if cat_ev[c] == REC]
    mid = [c for c in categories if cat_ev[c] == INF]
    weak = [c for c in categories if cat_ev[c] in _WEAK_EVIDENCE]
    counted = strong + mid
    # A name-based category may LENGTHEN a stack of two record-linked categories but never
    # complete one: foreclosure + a jail-roster name collision is one real event and a coincidence.
    if len(strong) >= _NAME_BASED_MIN_RECORD_CATEGORIES:
        counted += weak
        uncounted: list[str] = []
    else:
        uncounted = list(weak)
    return categories, cat_w, cat_ev, strong, counted, uncounted, by_cat


def _stack_of(categories: list, cat_w: dict, counted: list) -> tuple:
    """(stack, why it was capped, score before the address modifiers)."""
    stack = len(counted) if counted else (1 if categories else 0)
    stack_capped = None
    # F5: a stack needs at least one category of real weight; two 8-point attributes are not a stack
    if stack >= 2 and max(cat_w[c] for c in counted) < 15:
        stack, stack_capped = 1, "no category weight >= 15"
    return stack, stack_capped, sum(cat_w.values())


#: rule 85: a sale this close is flagged on the row
SALE_NEAR_DAYS = 14
_SALE_NEAR_KINDS = frozenset({"foreclosure_sale", "sheriff_sale", "auction", "court_sale",
                              "hoa_sale", "tax_sale"})
ENTITY_RECENT_DAYS = 730
LABEL_VACANT_LOT = "vacant lot"
LABEL_ENTITY_RECENT = "entity took title within 24 months"
CAUTION_LIFE_ESTATE = "life estate: the life tenant alone cannot sell; the remainder holders must sign"
CAUTION_GOV_LIEN = "government lien: expect a slow payoff or release"
CAUTION_ESTATE = "estate: confirm who can sign (heirs, probate) before any agreement"
#: owner or heir count: a soft cap, never a rejection (docs/DPA_LEAD_RULES.md setting 8)
OWNER_COUNT_CAUTION = setting("owner_count_caution")
OWNER_COUNT_STRONG = setting("owner_count_strong_caution")
#: state lien registries: a lien on a person, not a county property-tax bill
REGISTRY_LIEN_SOURCES = frozenset({"counties_sc.sc_dew_lien_registry", "counties_sc.sc_state_tax_lien",
                                   "counties_sc.sc_dor_tax_lien"})
REGISTRY_LIEN_CATEGORY = "registry_lien"
_GOV_LIEN_BLOCKS = ("sc_dew_lien_registry", "sc_state_tax_lien", "sc_dor_tax_lien", "federal_tax_lien")


def owner_count(li: Listing) -> int:
    """Owners or heirs the row itself names (0 when it names none)."""
    raw = li.raw if isinstance(li.raw, dict) else {}
    heirs = raw.get("heir_estate") if isinstance(raw.get("heir_estate"), dict) else {}
    named = heirs.get("heir_names")
    owners = [p for p in str(li.owner_name or "").split(";") if p.strip()]
    return max(len(named) if isinstance(named, list) else 0, len(owners))


def is_gov_lien(li: Listing) -> bool:
    raw = li.raw if isinstance(li.raw, dict) else {}
    return str(li.source or "") in REGISTRY_LIEN_SOURCES or any(raw.get(k) for k in _GOV_LIEN_BLOCKS)


def _dated_sale_days(li: Listing, today: date) -> Optional[int]:
    """Days to this row's own sale date, for the sale_near label only (never rank). None for no
    sale date, our own estimate, or a sale the verification ledger says is off or not this one."""
    r = li.raw if isinstance(li.raw, dict) else {}
    sd = _sale_date_of(li, r)
    if sd is None or estimated_sale_date(r, sd) or "foreclosure_sale" in suppressed_scorer_signals(r, today):
        return None
    return (sd - today).days


CAUTION_VALUE_UNVERIFIED = "value not verified: the county shows a different figure"
CAUTION_ONE_BILL = "tax balance not verified with the county: it may be one bill, not the total past due"


def _labels_and_cautions(active: list, names: set, life_estate: bool, today: date,
                         life_tenant: bool = False) -> tuple[list, list]:
    """Words shown on the row. They never change rank."""
    from .call_ready import owner_kind
    labels: list[str] = []
    cautions: list[str] = []
    if "vacant_lot" in names:
        labels.append(LABEL_VACANT_LOT)
    for li in active:
        d = acquisition_date(li.raw if isinstance(li.raw, dict) else {})
        if d and 0 <= (today - d).days <= ENTITY_RECENT_DAYS and owner_kind(li) == "entity":
            labels.append(LABEL_ENTITY_RECENT)
            break
    n = max((owner_count(li) for li in active), default=0)
    if n > OWNER_COUNT_CAUTION:
        cautions.append(f"{n} owners or heirs named: "
                        + ("strong caution" if n >= OWNER_COUNT_STRONG else "caution"))
    if any(is_gov_lien(li) for li in active):
        cautions.append(CAUTION_GOV_LIEN)
    if life_estate:
        cautions.append(CAUTION_LIFE_ESTATE)
    if life_tenant and not names & _DEATH_SIGNALS:
        labels.append(LABEL_LIFE_TENANT)
    for li in active:
        raw = li.raw if isinstance(li.raw, dict) else {}
        vc, to = raw.get("value_check"), raw.get("tax_owed")
        if isinstance(vc, dict) and vc.get("status") == "unverified" and vc.get("board_value") == li.market_value:
            cautions.append(CAUTION_VALUE_UNVERIFIED)
        if isinstance(to, dict) and to.get("balance_basis") == "one_bill_unverified":
            cautions.append(CAUTION_ONE_BILL)
    cautions = list(dict.fromkeys(cautions))
    if names & _DEATH_SIGNALS or any(owner_names_a_death(li.owner_name) for li in active):
        cautions.append(CAUTION_ESTATE)
    return labels, cautions


#: Owner rule (docs/DPA_LEAD_RULES.md 1.0 item 1): an SC tax lead goes by stage. A parcel whose
#: only problem is county property tax is not HOT before the county can issue execution (17 March).
SC_BEFORE_EXECUTION = "SC tax only: not yet in execution"
_SC_EXECUTED_STAGES = frozenset({"in_execution", "sale_scheduled", "on_sale_list_result_unknown",
                                 "sold_in_redemption", "flc_held", "past_redemption_unknown_sale_result"})
_COUNTY_TAX_SIGNALS = frozenset({"tax_lien", "tax_sale", "tax_lien_chronic"})


def _tax_unpaid_years(li: Listing) -> list:
    from .tax_ingest_guard import unpaid_years
    return unpaid_years(li)


def sc_tax_only_before_execution(active: list[Listing], sigs: list, sold: Optional[dict],
                                 today: date) -> bool:
    """True when the parcel is SC, its only problems are property tax, and nothing on its rows
    shows the in_execution stage or a later one. No bill year on file shows nothing."""
    if not any(n in _COUNTY_TAX_SIGNALS for n, *_ in sigs):
        return False
    if any(w >= _HOT_PROBLEM_MIN_WEIGHT and n not in _TAX_ONLY_SIGNALS and n not in _DIVORCE_SIGNALS
           for n, _c, w, _e in sigs):
        return False
    rows = [li for li in active if (li.state or "").upper() == "SC" and not other_lien_listing(li)]
    # a redemption undoes the tax sale: the parcel is back to unpaid tax, not past execution
    if not rows or (sold and sold.get("status") != "redeemed"):
        return False
    for li in rows:
        raw = li.raw if isinstance(li.raw, dict) else {}
        block = raw.get("sc_tax_stage")
        if isinstance(block, dict) and block.get("stage") in _SC_EXECUTED_STAGES:
            return False
        if is_flc_source(li.source) or (_ltype(li) == "tax_sale" and _sale_date_of(li, raw)):
            return False
        years = set(_tax_unpaid_years(li))
        status = _tax_year_status(raw, li.state, li.county, today) or {}
        years |= {y for y in status.get("delinquent_years") or [] if isinstance(y, int)}
        if years and _sc_classify(min(years), today=today).stage == "in_execution":
            return False
    return True


def _same_record_key(li: Listing) -> Optional[tuple]:
    """What makes two rows the same source record held twice; None when too thin to say."""
    owner = " ".join(str(li.owner_name or li.defendant or "").upper().split())
    address = " ".join(str(li.street_address or "").upper().split())
    if not owner or not str(li.parcel_id or "").strip():
        return None
    return (str(li.source or ""), str(li.parcel_id), owner, address, li.opening_bid)


def _refused_on_copies(active: list[Listing]) -> dict:
    """{record key: signals a name check refused}, so a copy of a checked row is not left saying
    what the check refused (rule 57)."""
    out: dict = {}
    for li in active:
        raw = li.raw if isinstance(li.raw, dict) else {}
        refused, key = refused_signals(raw, li.parcel_id), _same_record_key(li)
        if refused and key:
            out[key] = out.get(key, frozenset()) | refused
    return out


def _score_group(active: list[Listing], prior_prices: dict, today: date,
                 context: tuple = ()) -> dict:
    """The `distress_stack` of one parcel group (every listing on it, sold ones excluded).

    `context` is the parcel's non-lead rows (unscored_category): none of their signals, equity or
    mailing count. Only the facts that hold a tier DOWN are read from them: a bankruptcy stay, an
    ended sale or roll claim, a surviving senior lien and an SC tax sale."""
    sigs: list[tuple[str, str, int, str]] = []
    stale: list[str] = []
    events: list[tuple[str, int, bool]] = []
    stay: Optional[dict] = None
    big_old = False
    two_year = False
    held: list[str] = []
    year_gated: list[tuple] = []
    years_unknown = False
    recheck = False
    life_estate = False
    life_tenant = False
    name_matched: set[str] = set()
    record_matched: set[str] = set()
    methods: set[str] = set()
    proof: set[str] = set()
    roll_ended = False
    tax_standing: Optional[tuple] = None
    tax_arrears: Optional[float] = None
    on_copies = _refused_on_copies(active)
    for li in active:
        prior_price = prior_prices.get(li.dedupe_key()) if prior_prices else None
        col = _collect(li, prior_price, today)
        if on_copies and not (li.raw or {}).get("name_check"):
            gone = on_copies.get(_same_record_key(li), frozenset())
            if gone:
                col.signals[:] = [x for x in col.signals if x[0] not in gone]
                col.events = [e for e in col.events if e[0] not in gone]
                col.year_gated = [x for x in col.year_gated if x[0] not in gone]
                col.years_unknown = col.years_unknown and bool(col.year_gated)
                col.recheck = col.recheck and col.years_unknown
                if gone & {"recorded_debt", "tax_lien", "tax_sale"}:
                    col.big_old = col.two_year = False
        held.extend(col.held)
        year_gated.extend(col.year_gated)
        years_unknown = years_unknown or col.years_unknown
        recheck = recheck or col.recheck
        life_estate = life_estate or col.life_estate
        life_tenant = life_tenant or col.life_tenant
        name_matched |= col.name_matched
        methods |= col.methods
        proof |= col.estate_proof
        roll_ended = roll_ended or col.roll_claim_ended
        record_matched |= {x[0] for x in (*col.signals, *col.year_gated)} - col.name_matched
        # the parcel's late-year count is the largest any of its tax rows shows
        if col.tax_standing and (col.tax_standing[1] or 0) > ((tax_standing or (None, 0))[1] or 0):
            tax_standing, tax_arrears = col.tax_standing, col.tax_arrears
        sigs.extend(col.signals)
        stale.extend(col.stale)
        events.extend(col.events)
        stay = stay or col.stay
        big_old = big_old or col.big_old
        two_year = two_year or col.two_year

    for li in context:
        col = _collect(li, None, today)
        stale.extend(col.stale)
        stay = stay or col.stay
        roll_ended = roll_ended or col.roll_claim_ended

    if roll_ended:                       # a sibling's owner name repeats the ended roll claim
        proof.discard("owner_name")
    names = {n for n, _c, _w, _e in sigs}
    # SCOPE GUARD for the year rule (docs/DPA_LEAD_RULES.md 1.2): it gates only a parcel whose
    # sole reason is a plain tax balance. Beside a death or estate fact, or any foreclosure
    # stage, the one-year tax signal counts as it did before the rule.
    unknown_exempt = False
    if year_gated:
        established = bool(tax_standing and (tax_standing[1] or 0) >= TAX_LEAD_MIN_COMPLETED_YEARS
                           and tax_standing[0] != "stage_rule_state") or "tax_lien_chronic" in names
        beside = (bool(names & YEAR_GATE_EXEMPT) or life_estate
                  or any(death_or_estate_fact(li) for li in active))
        if established or beside:
            sigs.extend(year_gated)
            names = {n for n, _c, _w, _e in sigs}
            unknown_exempt = years_unknown and not established
        else:
            held.append(TAX_HELD_UNKNOWN_YEARS if years_unknown else TAX_HELD_ONE_YEAR)
            if recheck:
                held.append(TAX_HELD_EXPIRED_CHECK)
    # A divorce is a modifier, never a qualifier: with no tax or title story on the parcel it
    # earns nothing (owner decision 2026-12-22; docs/DPA_LEAD_RULES.md 2.8, Part 7 item 12).
    if names & _DIVORCE_SIGNALS and not names & _STORY_SIGNALS:
        sigs = [s for s in sigs if s[0] not in _DIVORCE_SIGNALS]
        held.append(DIVORCE_HELD_NO_STORY)
        names = {n for n, _c, _w, _e in sigs}
    # F5: an REO or auction listing on a parcel that also has an enforcement record is the
    # OUTCOME of that enforcement, not a second kind of distress.
    if names & _ENFORCEMENT_CHAIN:
        sigs = [(n, "FINANCIAL" if (n in ("reo", "auction") and c == "SALES") else c, w, e)
                for n, c, w, e in sigs]
    # F3: a stayed foreclosure is not evidence of a second, independent distress.
    if stay:
        sigs = [s for s in sigs if s[0] != "bankruptcy"]
        names = {n for n, _c, _w, _e in sigs}

    categories, cat_w, cat_ev, strong, counted, uncounted, by_cat = _categories(sigs)
    # Owner decision 2026-12-22 (evening): vacant land beside tax signals alone cannot make a
    # row HOT. A tax sale or tax balance plus recorded debt on a vacant lot is a foreclosure-lane
    # row, not a title lead. ONLY the HOT test is affected: the stack count, and so the WARM
    # test, are unchanged (a first, wider version dropped 4,023 WARM rows to COLD and was
    # narrowed the same evening). Whether tax + vacant land deserves WARM is the owner's to rule.
    hot_blocked = (VACANT_LOT_BESIDE_TAX_ONLY
                   if (set(counted) == {"FINANCIAL", "PROPERTY"}
                       and {n for n, _w, _e in by_cat["PROPERTY"]} == {"vacant_lot"}
                       and {n for n, _w, _e in by_cat["FINANCIAL"]} <= _TAX_ONLY_SIGNALS) else None)
    stack, stack_capped, score = _stack_of(categories, cat_w, counted)
    signals = sorted(names)
    record_linked = bool(strong)
    non_attribute = any(w >= 12 for _n, _c, w, _e in sigs)

    # ---- equity (best across the group), contactability, senior lien -----------------------
    # `_equity_info` returns None on a contradicted/withheld ARV, so a parcel group whose every
    # listing carries a bad valuation contributes no band and cannot satisfy `eq_ok`. If ONE
    # listing has a clean valuation and another does not, the clean one supplies the band.
    #
    # F20 (2026-09-29 audit of the "unlocatable" cohort, docs/extraction_gaps.md): a listing
    # with NEITHER a street_address NOR a parcel_id was never tied to a specific property, so
    # any ARV on it came from comps run against a ZIP/county centroid (raw['geo_imprecise'] ==
    # 'centroid_snap') -- comps for AN UNKNOWN HOUSE, not this one. `enrichment_calc`'s own
    # data_quality block already says so on the card ("no address resolved ... ARV UNVERIFIED
    # ... no deal verdict is published"), but the scorer read raw['equity'] directly and never
    # checked location, so a bare lis_pendens (score 28, no mailing, no other evidence) rode a
    # phantom "equity_band": "high" straight to WARM -- measured live on 2,653 of 39,564
    # unlocatable board rows (6.7%), nearly all uncontactable and unevidenced.
    # `_equity_info`/`_equity_band` themselves stay unconditional (other readers, e.g. the card
    # UI, still publish the number with its own disclaimer) -- only the TIER decision, which
    # is a spend-money-on-outreach instruction, stops trusting an unresolved listing's equity.
    # A group keyed by a REAL parcel_id (see `_parcel_key`) can never contain an unlocatable
    # listing (only a listing with no valid parcel_id falls back to the `id:` singleton key),
    # so this is a no-op for every ordinarily-grouped parcel and only bites the singletons.
    located = [li for li in active if (li.street_address or li.parcel_id)]
    # Value basis, per parcel (owner decision 2026-12-27): ARV only for a foreclosure-lane parcel
    # with no distress story. A parcel in both lanes keeps as-is for its band and tier, and
    # carries the ARV band beside it for the foreclosure side (equity_band_fc).
    sold = sc_tax_sale_status(
        [(li.raw, li.redemption_deadline, li.source, li.sale_date) for li in (*active, *context)
         if (li.state or "").upper() == "SC"], today)
    fc = any(foreclosure_stage(li, names, today, sold) for li in active)
    story = any(distress_story(li, names, today, sold) for li in active)
    basis = ARV if fc and not story else AS_IS
    infos = [_equity_info(li, basis) for li in located]
    eq, eq_evidenced, _picked_conflict = _pick_equity(infos)
    eq_fc = _pick_equity([_equity_info(li, ARV) for li in located])[0] if fc and story else None
    # Visibility, independent of which row's info got picked for the band itself (a
    # conflicted row's info is never picked over a real band, since conflict always
    # means band=None -- see _equity_info): did ANY row in this group have an as-is
    # anchor we distrust? Additive, so it costs nothing on the (overwhelming) common case.
    any_equity_conflict = any(i[2] for i in infos)
    # owner_mailing is usually a dict but some sources emit a bare string (F14): mailing_dict
    # turns that into {"mailing": text}, so those leads are contactable and can reach HOT.
    _oms = [mailing_dict((li.raw or {}).get("owner_mailing")) for li in active]
    _oms = [heir_roll_mailing(li, om) for li, om in zip(active, _oms)]
    mailing_set_aside = False
    if RULE_PERMIT_MAILING_NEEDS_CONFIRMED_OWNER:
        for _i, (_li, _om) in enumerate(zip(active, _oms)):
            if _om and not permit_mailing_usable(_li, _om):
                _oms[_i] = {}
                mailing_set_aside = True
    # Absentee means the owner mails from somewhere other than the property. That comparison
    # needs a situs with a real house number: against "0 Pine Mountain Dr" every mailing address
    # differs, so the flag is unknown there, not true. Out-of-state is kept: a mailing address in
    # another state says the owner is away whatever the situs is. Mac dry run 2026-12-23:
    # 12,790 WARM rows to COLD (835 of 1,192 Burke risers were lots numbered 0), no HOT parcel.
    # a flag stored by an older rule is dropped when the mailing is plainly the situs
    _flag = [bool(om.get("absentee")) and not mailed_to_the_property(li, om) for li, om in zip(active, _oms)]
    _abs = [f and (not RULE_ABSENTEE_NEEDS_HOUSE_NUMBER or absentee_comparable(li, om))
            for f, li, om in zip(_flag, active, _oms)]
    absentee = any(_abs)
    absentee_set_aside = (not absentee) and any(_flag)
    # A mailing line counts only when mail can go there (absentee_rule.mailing_usable: a street
    # number or a box). "TRYON 28782", a care-of line alone or a placeholder is not an address,
    # so it makes a row neither contactable nor out of state.
    # A stored out_of_state counts only with a real other-state code behind it (absentee_rule.
    # other_state_code): a street suffix read as a state is not one.
    _oos = [out_of_state_owner(om, li.state, absentee_situs(li, om), li.street_address)
            for li, om in zip(active, _oms)]
    if RULE_MAILING_MUST_BE_USABLE:
        _usable = [bool(usable_mailing_line(om)) for om in _oms]
        oos = any(o and u for o, u in zip(_oos, _usable))
        mailable = any(_usable)
    else:
        oos = any(_oos)
        mailable = any(om.get("mailing") for om in _oms)
    if absentee:
        score += 8
    if oos:
        score += 4
    # Title-wipeout trap: a junior-lien / HOA / credit-union / individual
    # foreclosure where a senior bank mortgage likely SURVIVES the sale is a
    # bidding trap, not a clean acquisition: penalize it and keep it out of HOT.
    trs = [tr for li in active for tr in [(li.raw or {}).get("title_risk")] if isinstance(tr, dict)]
    senior_survives = any(tr.get("surviving_senior_debt_risk") for tr in trs) or any(
        isinstance(tr, dict) and tr.get("surviving_senior_debt_risk")
        for tr in ((li.raw or {}).get("title_risk") for li in context))
    if senior_survives:
        score -= 20
    bidder = bool(names & _BIDDER_SIGNALS)
    if senior_survives:
        title_status = "junior_risk"
    elif any(tr.get("kind") == "senior_lien_foreclosure" for tr in trs):
        title_status = "clean"
    elif trs:
        title_status = "unknown"
    else:
        title_status = "missing"

    # ---- lane, days to event, stale ---------------------------------------------------------
    lane_days = [d for _k, d, in_lane in events if in_lane]
    lane = "foreclosure" if lane_days else "distressed"
    all_days = [d for _k, d, _l in events]
    days_to_event = min(lane_days) if lane_days else (min(all_days) if all_days else None)
    live_chain = bool(names & _ENFORCEMENT_CHAIN)
    stale_reason = "; ".join(sorted(set(stale))) if (stale and not live_chain) else None

    # A vacant lot alone does not lift a row to WARM (owner, 2026-12-27): keep what the stack is
    # without it, for _derive_base_tier. Heir-estate parcels keep their decided score (2026-12-24).
    without_lot = None
    # Owner, 2026-12-28: a lot that also owes late taxes (2+ years; one-year and unknown-year NC
    # rows were already held out of `sigs`) or has an heir or estate fact keeps its WARM.
    if ("vacant_lot" in names and not names & (_LOT_KEEPS_WARM_TAX | _DEATH_SIGNALS)
            and not any(death_or_estate_fact(li) for li in active)
            and not any(str(li.source or "") in KEEP_SCORE_SOURCES for li in active)):
        rest = [x for x in sigs if x[0] != "vacant_lot"]
        r_cats, r_w, _r_ev, r_strong, r_counted, _r_un, _r_by = _categories(rest)
        r_stack, _r_cap, r_score = _stack_of(r_cats, r_w, r_counted)
        r_score += (8 if absentee else 0) + (4 if oos else 0) - (20 if senior_survives else 0)
        without_lot = {"stack": r_stack, "score": round(r_score), "record_linked": bool(r_strong),
                       "non_attribute": any(w >= 12 for _n, _c, w, _e in rest)}

    ds: dict = {"tier": "COLD", "stack": stack, "categories": categories,
                "signals": signals, "score": round(score),
                "equity_band": eq, "absentee": absentee, "out_of_state": oos,
                "contactable": mailable, "surviving_senior_debt_risk": senior_survives}
    # Additive fields. Kept compact on purpose (distress_stack ships in full on the slim
    # board): each appears only when it differs from the default a reader assumes.
    ev_map = {n: e for n, _c, _w, e in sigs if e != REC}
    # The evidence LABEL of a signal only a name match supports. The stack above is not changed:
    # nothing is demoted on these until every second check has been tried (owner, 2026-12-27).
    name_labelled = names & (name_matched - record_matched)
    for n in name_labelled:
        ev_map.setdefault(n, NJ)
    if name_labelled and methods:
        ds["name_matched_by"] = sorted(methods)
    if ev_map:
        ds["evidence"] = ev_map
    if sigs and not record_linked:
        ds["record_linked"] = False
    if eq is not None:
        ds["equity_evidenced"] = bool(eq_evidenced)
    if any_equity_conflict:
        ds["equity_value_conflict"] = True
    if fc:
        ds["value_basis"] = BOTH if story else ARV     # absent means as-is, no ARV shown
    if eq_fc is not None:
        ds["equity_band_fc"] = eq_fc               # ARV band, foreclosure side of a both-lane parcel
    if sigs and not non_attribute:
        ds["non_attribute"] = False
    if lane == "foreclosure":
        ds["lane"] = "foreclosure"
    if days_to_event is not None:
        ds["days_to_event"] = days_to_event
    if bidder:
        ds["bidder"] = True
        ds["title_status"] = title_status
    if uncounted:
        ds["uncounted_categories"] = uncounted
    if hot_blocked:
        ds["hot_blocked"] = hot_blocked
    if stack_capped:
        ds["stack_capped"] = stack_capped
    if stale_reason:
        ds["stale_reason"] = stale_reason
    if stay:
        ds["stay"] = stay
    if big_old:
        ds["tax_big_old"] = "contact" if owner_contact_on_file(active) else "no_contact"
    if two_year:
        ds[TWO_YEAR_TAX_STAMP] = "approved"
    if tax_sale_amount_missing(active):
        ds[TAX_SALE_NO_AMOUNT] = True
    # "mail goes elsewhere": absentee, or a usable out-of-state mailing even with no house number
    if proof and (absentee or oos) and any(li.parcel_id or li.street_address for li in active):
        ds["estate_proof"] = sorted(proof)
    if mailing_set_aside:
        ds["mailing_set_aside"] = PERMIT_MAILING_SET_ASIDE
    if absentee_set_aside:
        ds["absentee_unknown"] = ABSENTEE_UNKNOWN_NO_HOUSE_NUMBER
    if held:
        ds["held_signals"] = sorted(set(held))
    if without_lot:
        ds["without_lot"] = without_lot
    labels, cautions = _labels_and_cautions(active, names, life_estate, today, life_tenant)
    if unknown_exempt:
        labels.append(TAX_UNKNOWN_EXEMPT_LABEL)
    if labels:
        ds["labels"] = labels
    if cautions:
        ds["cautions"] = cautions
    near = [d for k, d, _l in events if k in _SALE_NEAR_KINDS and 0 <= d <= SALE_NEAR_DAYS]
    # also any row with its own dated sale, scored or not (a lis pendens row carrying an auction
    # date, a sale whose signal was held). A sale its county or firm list dropped is not flagged.
    near += [d for d in (_dated_sale_days(li, today) for li in active)
             if d is not None and 0 <= d <= SALE_NEAR_DAYS]
    if near:
        ds["sale_near"] = {"days": min(near), "sale_date": (today + timedelta(days=min(near))).isoformat()}
    # Shown on the row (the dashboard reads distress_stack): how many completed late years the
    # scored tax claim has, and for 5 or more the caution with the arrears set against the as-is
    # value. 5+ earns the same weight as 2 to 4, never more (owner decision 2026-12-22).
    if tax_standing and (tax_standing[1] or 0) >= TAX_LEAD_MIN_COMPLETED_YEARS \
            and names & {"tax_lien", "tax_sale", "tax_lien_chronic"}:
        ds["tax_years_late"] = tax_standing[1]
        if tax_standing[1] >= TAX_CAUTION_YEARS:
            ds["tax_caution"] = _tax_caution(active, tax_arrears)
    if sold and sold["status"] != "redeemed":
        ds["sc_sold"] = sold                       # label: sold["label"], deadline: sold["redeem_by"]
        if sold["status"] in SOLD_OUT_OF_DISTRESS:
            ds["distress_excluded"] = "sc_tax_sale_sold"
    gone = owner_sold([*active, *context])
    if gone and lane != "foreclosure":
        ds["owner_sold"] = gone                    # the row and its facts stay
        ds.setdefault("distress_excluded", "owner_sold")
    # written only where it decides the tier: one problem, with the equity and mailing HOT needs
    if stack == 1 and mailable and eq in ("high", "med") and not hot_problem_on_record(sigs):
        ds["hot_problem"] = False
    ds["tier"] = _derive_tier(ds, eq in ("high", "med"), bool(eq_evidenced) if eq else None)
    if ds["tier"] == "HOT" and sc_tax_only_before_execution(active, sigs, sold, today):
        ds["hot_blocked"] = SC_BEFORE_EXECUTION
        ds["tier"] = _derive_tier(ds, eq in ("high", "med"), bool(eq_evidenced) if eq else None)
    return ds


#: OWNER DECISION 2026-12-24: heir-estate parcels stay as they are (WARM). A parcel that holds a
#: row of one of these sources, and whose rows all carry a score already, is not scored again by
#: any pass that comes through score_board; a new row with no score is still scored. Pass
#: leave_scored_sources=() to score them (scripts/score_board_streaming.py --include-source).
KEEP_SCORE_SOURCES = frozenset({"counties_nc.nc_heir_estate_parcels"})


def _score_stands(group: list, leave: frozenset) -> bool:
    return bool(leave) and any(str(li.source or "") in leave for li in group) and all(
        isinstance(li.raw, dict) and isinstance(li.raw.get("distress_stack"), dict)
        and li.raw["distress_stack"].get("tier") for li in group)


def score_board(listings: list[Listing], previous_path: Optional[Path] = None,
                today: Optional[date] = None, *,
                suspicious_keys: Optional[frozenset] = None,
                leave_scored_sources: Optional[frozenset] = None,
                whole_board: bool = False) -> dict:
    """Compute and attach raw['distress_stack'] to each listing. Returns a
    tier histogram.

    previous_path points at the prior run's docs/listings.json snapshot (same
    file enrichment_pulled_sales.py diffs). It powers the price_cut MLS signal
    by comparing each listing's list price against its prior-run ask; it is only read when
    some listing actually has MLS fields. Defaults to docs/listings.json; pass a path (or a
    non-existent one) to control it. `today` (default date.today()) is the reference date
    for the lifecycle rules and is injectable for tests. `suspicious_keys` replaces the
    over-shared parcel set computed from `listings` (score_late_rows passes the whole board's).
    `whole_board=True` says `listings` IS the board: only then are the lane ranks written
    (LANE_SCORES=1), because a percentile inside a batch of new rows means nothing.

    Raises ScoreBoardError when any group could not be scored (after scoring the rest)."""
    today = _as_today(today)
    LAST_STATS.clear()
    # group by parcel. A parcel id shared by many distinct addresses (a subdivision's lots all
    # citing one pre-split tract PIN in a lien-agent filing batch) is not a real grouping key
    # and is ungrouped by _parcel_key (audit 2026-09-22, Pender County 3208-90-5620-0000).
    from .dedupe import suspicious_parcel_keys
    # suspicious_keys: the set computed over a larger board (score_late_rows scores a subset)
    suspicious = suspicious_parcel_keys(listings) if suspicious_keys is None else suspicious_keys
    LAST_STATS["suspicious_parcel_ids"] = len(suspicious)
    groups: dict[str, list[Listing]] = {}
    for li in listings:
        groups.setdefault(_parcel_key(li, suspicious), []).append(li)

    # price_cut is gated to MLS listings, so the (expensive) prior-run read is skipped when none exist
    prior_prices = _prior_price_index(previous_path) if any(_mls_fields(li) for li in listings) else {}

    hist = {"HOT": 0, "WARM": 0, "COLD": 0}
    counts = {"lane_foreclosure": 0, "stale_capped": 0, "stay_capped": 0, "scope_capped": 0, "errors": 0,
              "tier_floor_tax_big_old": 0, "tier_floor_tax_two_year": 0, "tier_floor_estate_absentee": 0,
              TAX_SALE_NO_AMOUNT: 0}
    failures: list[tuple[str, str]] = []
    leave = KEEP_SCORE_SOURCES if leave_scored_sources is None else frozenset(leave_scored_sources)
    counts["score_left_standing"] = 0
    for key, group in groups.items():
        if _score_stands(group, leave):
            counts["score_left_standing"] += len(group)
            hist[group[0].raw["distress_stack"]["tier"]] = hist.get(group[0].raw["distress_stack"]["tier"], 0) + 1
            continue
        # exclude sold/closed properties from active scoring
        active_all = [li for li in group if not (li.raw or {}).get("sold_confirmed")]
        if not active_all:
            for li in group:
                if isinstance(li.raw, dict):
                    li.raw.pop("distress_stack", None)
            continue
        # A stamped flip outside the footprint contributes NOTHING to its parcel and gets a visible
        # COLD stack with the reason. A distressed-type lead on the same parcel is scored on its own.
        capped = [li for li in active_all if flip_outside_footprint(li)]
        active = [li for li in active_all if not flip_outside_footprint(li)]
        for li in capped:
            if not isinstance(li.raw, dict):
                li.raw = {}
            li.raw["distress_stack"] = {
                "tier": "COLD", "stack": 0, "categories": [], "signals": [], "score": 0,
                "equity_band": None, "absentee": False, "out_of_state": False, "contactable": False,
                "surviving_senior_debt_risk": False, "scope_capped": OUT_OF_FOOTPRINT}
        counts["scope_capped"] += len(capped)
        if not active:
            hist["COLD"] += 1
            continue
        # non-lead rows leave the group BEFORE it is scored, so nothing of theirs can lift a
        # sibling; they are scored among themselves and then zeroed below
        others = tuple(li for li in active if RULE_UNSCORED_ZERO_SCORE and unscored_category(li))
        other_ids = {id(li) for li in others}                 # identity, not Listing equality
        leads = [li for li in active if id(li) not in other_ids]
        try:
            ds = _score_group(leads, prior_prices, today, others) if leads else None
            ds_other = _score_group(list(others), prior_prices, today) if others else None
            by_row = {id(li): ds_other for li in others}
            by_row.update({id(li): ds for li in leads})
            ds = ds or ds_other
        except Exception as exc:  # noqa: BLE001  - one bad group must not hide the rest, or pass silently
            counts["errors"] += 1
            if len(failures) < 5:
                failures.append((str(active[0].source), f"{type(exc).__name__}: {exc}"[:200]))
            log.error("distress_score.group_failed", source=active[0].source, error=str(exc)[:200])
            for li in active:
                if not isinstance(li.raw, dict):
                    li.raw = {}
                # never leave the PREVIOUS run's tier standing on a row we could not score
                li.raw["distress_stack"] = {"tier": "COLD", "stack": 0, "categories": [], "signals": [],
                                            "score": 0, "score_error": f"{type(exc).__name__}"}
            continue
        for li in active:
            if not isinstance(li.raw, dict):
                li.raw = {}
            # each listing gets its OWN copy: a shared dict meant enrich_board_quality's
            # in-place downrank on one sibling re-tiered every other listing on the parcel (F9)
            li.raw["distress_stack"] = _copy_ds(by_row[id(li)])
            if no_lane(li):                    # not a lead: neither lane, so no ARV shown
                li.raw["distress_stack"].pop("value_basis", None)
                li.raw["distress_stack"].pop("equity_band_fc", None)
            if li.raw["distress_stack"].get("tier_floor") == "tax_two_year" and isinstance(li.raw.get(TWO_YEAR_TAX_EXCLUDED), dict):
                # a row the list check removed does not ride its parcel's floor (the floor is the
                # only thing that raised this stack: without it the tier is COLD)
                own = li.raw["distress_stack"]
                own["tier"] = "COLD"
                own.pop("tier_floor", None)
                own["tier_floor_withheld"] = "tax_two_year"
            if str(li.source or "") in REGISTRY_LIEN_SOURCES:
                # rule 99: registry liens are counted apart, under their own category
                li.raw.setdefault("board_category", REGISTRY_LIEN_CATEGORY)
                li.raw["distress_stack"]["lien_category"] = REGISTRY_LIEN_CATEGORY
            _cat = unscored_category(li)
            if _cat:
                own = li.raw["distress_stack"]
                if RULE_UNSCORED_ZERO_SCORE and _cat in ("bank_owned", "listed_for_sale"):
                    li.raw.setdefault("board_category", _cat)      # label the REO / listing row
                ranked = own.get("tier") in ("HOT", "WARM")
                if ranked:
                    own["tier_withheld"] = own["tier"]      # what the stack alone would have given
                    own["tier"] = "COLD"
                    own["unscored_category"] = _cat
                    _drop_floor(own)
                    counts["unscored_category_capped"] = counts.get("unscored_category_capped", 0) + 1
                if RULE_UNSCORED_ZERO_SCORE and (ranked or own.get("score") or own.get("stack")):
                    own.update(score=0, stack=0, unscored_category=_cat)   # the facts stay
        hist[ds["tier"]] += 1
        counts["lane_foreclosure"] += ds.get("lane") == "foreclosure"
        counts["stale_capped"] += bool(ds.get("stale_reason"))
        counts["stay_capped"] += bool(ds.get("stay"))
        counts["tier_floor_tax_big_old"] += ds.get("tier_floor") == "tax_big_old"
        counts["tier_floor_tax_two_year"] += ds.get("tier_floor") == "tax_two_year"
        counts["tier_floor_estate_absentee"] += ds.get("tier_floor") == "estate_absentee"
        counts[TAX_SALE_NO_AMOUNT] += bool(ds.get(TAX_SALE_NO_AMOUNT))
    # R11, behind LANE_SCORES=1: two lane scores beside the stack. A county's percentile needs
    # the whole board, so only a caller that says it holds the whole board gets them.
    from . import lane_scores            # lazy: lane_scores imports this module
    if whole_board and lane_scores.enabled():
        counts["lane_scores_rows"] = lane_scores.attach(listings, today, suspicious_keys=suspicious)
    LAST_STATS.update(counts)
    LAST_STATS["tiers"] = dict(hist)
    log.info("distress_score.done", **hist, **counts)
    if counts["errors"]:
        raise ScoreBoardError(
            f"score_board: {counts['errors']} parcel group(s) failed to score; first: {failures[0]}",
            failed=counts["errors"], hist=hist, failures=failures)
    return hist


def score_late_rows(board: list[Listing], late: list[Listing],
                    previous_path: Optional[Path] = None,
                    today: Optional[date] = None) -> dict:
    """Score rows that joined the board AFTER `score_board` ran.

    enrichment_reo_freshness lands HomePath listings the scrape phase never landed, and it
    runs after the scorer (main.run_enrich_tail), so those rows reached the board with no
    `distress_stack` and no tier (2026-10-06: 415 fannie_homepath rows of the 10/5 run).

    Each late row is scored with every board row on its parcel group, through `score_board`
    itself, so the stack equals what a whole-board pass would give that group. A late row with
    no usable parcel id is its own group and the board is not scanned. `LAST_STATS` keeps the
    whole-board call's counters (the run log reads them). Returns the tier histogram of the
    groups scored; raises ScoreBoardError like `score_board` (failed groups are COLD)."""
    if not late:
        return {"HOT": 0, "WARM": 0, "COLD": 0}
    from .dedupe import suspicious_parcel_keys
    late_ids = {id(li) for li in late}
    grouped = any(_parcel_key(li).startswith("p:") for li in late)
    suspicious = suspicious_parcel_keys(board) if grouped else frozenset()
    keys = {_parcel_key(li, suspicious) for li in late}
    subset = list(late)
    if any(k.startswith("p:") for k in keys):
        subset += [li for li in board
                   if id(li) not in late_ids and _parcel_key(li, suspicious) in keys]
    saved = dict(LAST_STATS)
    try:
        return score_board(subset, previous_path=previous_path, today=today,
                           suspicious_keys=suspicious)
    finally:
        LAST_STATS.clear()
        LAST_STATS.update(saved)
