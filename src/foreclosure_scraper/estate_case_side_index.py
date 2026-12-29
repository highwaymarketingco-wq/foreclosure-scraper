"""A side index of staged estate-case records (counties_nc.nc_ecourts_estates and similar
probate/estate sources) and a matcher that attaches one to an existing board row.

WHY A SIDE INDEX, NOT BOARD ROWS (owner decision 2026-12-22). The board is keyed on property:
12,597 staged nc_ecourts_estates cases carry no parcel_id or street_address at all (every one
of them -- see docs/handoff/stealth_leads/counties_nc.nc_ecourts_estates.000.jsonl), so appending
them as board rows would create 12,597 property-less person records nobody could work. They live
here instead, and only a MATCH to a real, property-bearing board row ever surfaces one.

THE MATCH RULE is deliberately two-tier, because name-plus-county alone is not enough to attach
a death claim to someone else's property record:
  * STRICT — attach, as one unproven death_bound source (never date_of_death; see
    call_ready.death_bound()'s own docstring on why a bound is not a date): name and county
    agree AND at least one more field agrees (an address in the case's own party text matching
    the board row's mailing/situs address, or an executor/heir surname matching one of the
    board row's own co-owners via block_binding.roll_owners()).
  * POSSIBLE, UNVERIFIED — name and county agree but nothing else does. Listed, never attached;
    a person still has to read it.

DPA audit 2026-12-22 finding, BEFORE this module is used for real: every one of the 12,597
staged rows has executor=None and heirs=None (the Smart Search hitlist sweep that staged them
captured only the decedent party; the scraper's own per-case party parser CAN fill executor/
heirs -- see nc_ecourts_estates.py's _EXECUTOR_ROLE_RE/_HEIR_ROLE_RE -- but this batch never
visited a case detail page to get them). So on this batch specifically, match_strength() can
only ever return "possible" or "none" -- the strict path is real code, correctly exercised by
this module's own synthetic tests, but has nothing to fire on until a deeper per-case crawl
backfills executor/heirs (or an address) onto these staged records.
"""
from __future__ import annotations

import re

from datetime import date
from typing import Any, Iterable, Optional

from .block_binding import roll_owners
from .call_ready import names_agree
from .name_normalize import core_tokens, is_entity, person_orderings


def build_side_index(staged_rows: Iterable[dict]) -> list[dict]:
    """A staged nc_ecourts_estates-shape dict (the Listing's own JSON, as
    stealth_handoff_store.py writes it) -> one flat index entry: {case_number, decedent_name,
    county, state, case_type, filing_date, executor, heirs, source}. `filing_date` is the ISO
    string (filed_date_iso), falling back to the raw filed_date when no ISO form was captured."""
    out = []
    for row in staged_rows:
        blk = (row.get("raw") or {}).get("nc_ecourts_estates")
        if not isinstance(blk, dict):
            continue
        decedent = blk.get("decedent") or row.get("owner_name")
        if not decedent:
            continue
        out.append({
            "case_number": row.get("case_number"),
            "decedent_name": decedent,
            "county": row.get("county"),
            "state": row.get("state") or "NC",
            "case_type": blk.get("case_type"),
            "filing_date": blk.get("filed_date_iso") or blk.get("filed_date"),
            "executor": blk.get("executor"),
            "heirs": blk.get("heirs") or [],
            "source": row.get("source") or "counties_nc.nc_ecourts_estates",
        })
    return out


def _words(addr: Any) -> str:
    return " ".join(re.findall(r"[0-9A-Z]+", str(addr or "").upper()))


def _case_party_text(case: dict) -> str:
    """Every string the case itself carries that an address could appear in -- today just the
    executor and heir names (no address field exists on this source yet; see module docstring).
    A future per-case-detail crawl that adds pr_address/pr_mailing-shaped fields plugs in here."""
    parts = [str(case.get("executor") or "")]
    parts += [str(h) for h in (case.get("heirs") or [])]
    for key in ("pr_address", "pr_mailing", "mailing_address"):
        if case.get(key):
            parts.append(str(case[key]))
    return " ".join(parts)


def _board_addresses(board_row: Any) -> list[str]:
    """The board row's own known addresses, for the case-party-text substring check: situs/
    street address and whatever raw['owner_mailing']['mailing'] carries (the real key -- see
    the 2026-12-22 blank-mailing correction, it is NOT 'mailing_address')."""
    out = []
    raw = board_row.get("raw") if isinstance(board_row, dict) else getattr(board_row, "raw", None)
    raw = raw if isinstance(raw, dict) else {}
    street = board_row.get("street_address") if isinstance(board_row, dict) \
        else getattr(board_row, "street_address", None)
    if street:
        out.append(street)
    om = raw.get("owner_mailing")
    if isinstance(om, dict):
        for key in ("mailing", "situs"):
            if om.get(key):
                out.append(om[key])
    return out


def address_match(case: dict, board_row: Any) -> bool:
    """A board address (street or mailing/situs) appears inside the case's own party text as
    whole words, so "1 Elm St" is not found inside "11 Elm St". False whenever the case carries
    no address-shaped text at all (today: always, per the module docstring's audit finding) --
    never a guess, never a fuzzy score."""
    party_text = f" {_words(_case_party_text(case))} "
    for addr in _board_addresses(board_row):
        na = _words(addr)
        if re.search(r"\d", na) and len(na) >= 6 and f" {na} " in party_text:
            return True
    return False


# Surnames common enough in the US that a bare surname-plus-one-given-token
# agreement is weaker signal than usual -- these require a SECOND given token
# (or the whole given name) to agree, not just the first, before counting.
# Not exhaustive; a guard, not a full census list.
_COMMON_SURNAMES = frozenset({
    "SMITH", "JOHNSON", "WILLIAMS", "BROWN", "JONES", "GARCIA", "MILLER",
    "DAVIS", "RODRIGUEZ", "MARTINEZ", "HERNANDEZ", "LOPEZ", "GONZALEZ",
    "WILSON", "ANDERSON", "THOMAS", "TAYLOR", "MOORE", "JACKSON", "MARTIN",
    "LEE", "PEREZ", "THOMPSON", "WHITE", "HARRIS", "SANCHEZ", "CLARK",
    "RAMIREZ", "LEWIS", "ROBINSON", "WALKER", "YOUNG", "ALLEN", "KING",
    "WRIGHT", "SCOTT", "TORRES", "NGUYEN", "HILL", "FLORES", "GREEN",
    "ADAMS", "NELSON", "BAKER", "HALL", "RIVERA", "CAMPBELL", "MITCHELL",
    "CARTER", "ROBERTS",
})


def _strict_surname_pair_match(a: str, b: str) -> bool:
    """One pair comparison for surname_match(). An entity on either side forces exact
    normalized token-set equality (an entity has no surname position to read, and this is
    what rejects 'Thomas-James Construction LLC' ~ 'Thomas James Clark' and 'DAVIS REVOCABLE
    TRUST' ~ 'Betty Ruth Foster Davis' -- TRUST/LLC make the entity side's core_tokens() too
    narrow to equal a real person's full name). Otherwise requires a positional surname read
    (name_normalize.person_orderings(), the same machinery match_owner() uses) AND at least
    one agreeing given-name token -- surname alone is never enough (rejects 'BAKER J D' ~
    'Howard A. Baker, Jr.': only the bare surname agrees, no given token does, since 'J'/'D'
    are bare initials core_tokens() drops). A common surname (_COMMON_SURNAMES) additionally
    requires TWO agreeing given tokens, not one, since a single shared first name is weak
    signal on a surname this frequent."""
    if is_entity(a) or is_entity(b):
        ta, tb = set(core_tokens(a)), set(core_tokens(b))
        return bool(ta) and ta == tb
    for pa in person_orderings(a):
        if not pa.given:
            continue
        for pb in person_orderings(b):
            if pa.surname != pb.surname or not pb.given:
                continue
            shared_given = set(pa.given) & set(pb.given)
            # A bare 'A B' name is ambiguous (person_orderings returns both readings), so the
            # common-surname guard must look at every token this PAIRING puts in play, not
            # just whichever slot this particular reading happened to call "surname" -- else
            # 'SMITH JANE' ~ 'SMITH JOHN AND JANE' slips through need=1 via the reading where
            # JANE (not SMITH) sits in the surname slot and SMITH sits in the given set.
            need = 2 if (shared_given | {pa.surname, pb.surname}) & _COMMON_SURNAMES else 1
            if len(shared_given) >= need:
                return True
    return False


def surname_match(case: dict, board_row: Any) -> bool:
    """An executor or heir surname on the case matches a surname among the board row's own
    co-owners (block_binding.roll_owners() -- a county-roll block's listed owners, NOT the
    case's own decedent/board owner, which name_county_agree already checked).

    Rebuilt 2026-12-22 (owner directive): the original bag-of-tokens version (every token of
    both names dumped into two sets and intersected, no position, no minimum count, no entity
    exclusion) produced live false positives on a hand-read of real VM3 rows -- an entity
    matching a person on a shared non-surname word, and a bare common-surname match with no
    given-name agreement at all. See _strict_surname_pair_match's docstring for the rule and
    the three concrete false positives it closes."""
    case_names = [n for n in ([case.get("executor")] + list(case.get("heirs") or [])) if n]
    co_owners = [n for n in roll_owners(board_row) if n]
    if not case_names or not co_owners:
        return False
    return any(_strict_surname_pair_match(cname, oname)
               for cname in case_names for oname in co_owners)


def match_strength(case: dict, board_row: Any) -> str:
    """'strict' | 'possible' | 'none'. name_county_agree is the gate; strict needs one more
    agreeing field on top (address_match or surname_match) per the owner's 2026-12-22 rule.
    county comparison is case-insensitive exact (both sides are written as a plain county name,
    the same convention _strip_court_suffix() now also produces -- see nc_ecourts_estates.py)."""
    board_county = board_row.get("county") if isinstance(board_row, dict) \
        else getattr(board_row, "county", None)
    board_state = board_row.get("state") if isinstance(board_row, dict) \
        else getattr(board_row, "state", None)
    if str(board_county or "").strip().casefold() != str(case.get("county") or "").strip().casefold():
        return "none"
    if str(board_state or "").strip().upper() != str(case.get("state") or "").strip().upper():
        return "none"
    board_owner = board_row.get("owner_name") if isinstance(board_row, dict) \
        else getattr(board_row, "owner_name", None)
    if names_agree(case.get("decedent_name"), board_owner) is not True:
        return "none"
    if address_match(case, board_row) or surname_match(case, board_row):
        return "strict"
    return "possible"


def death_bound_from_case(case: dict) -> Optional[dict]:
    """The death_bound() shape (call_ready.py) a STRICT match attaches: 'dead_on_or_before' the
    case's own filing date. Never date_of_death -- see call_ready.death_bound()'s docstring."""
    fd = case.get("filing_date")
    if not fd:
        return None
    return {"kind": "dead_on_or_before", "date": str(fd)[:10]}
