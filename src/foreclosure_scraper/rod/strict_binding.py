"""Owner directive, 2026-12-23: a name-index deed chain (ROD name search, any platform) may
never be stored on a row unless it is bound by something OTHER than the name. The 30-row
Columbus trial this directive followed found 4/9 (44%) of name-matched results differed from
the board's own owner_name in middle name or suffix -- e.g. board "PARKER CRYSTAL V" matched a
deed to "PARKER CRYSTAL H.". bind_chain() (enrichment_rod_chain.py) already distinguishes
"book_page"/"sale_date" (confirmed against the row's own gis/county record) from "name_only"
(found by name alone, unconfirmed) -- this module adds the one additional fallback the owner
asked for (first+middle+suffix all agree AND the instrument's own property description names
this parcel) and the single gate function every caller (the Columbus loop, a future
Burke/Cleveland wrapper, and deed_chain_v2's own synthesis) must use before writing a chain to
a row. Anything the gate rejects belongs in a candidates file, never on the board.
"""
from __future__ import annotations

import re
from typing import Any, Optional

# Bare "V" is deliberately excluded: in US name data it is overwhelmingly a middle initial
# (e.g. "CRYSTAL V" = Crystal V.) -- confirmed the hard way, this test module's own first run
# mis-parsed "PARKER CRYSTAL V" as suffix "V" rather than middle initial "V", which silently
# swallowed the real 44%-mismatch case it exists to catch (see test_real_trial_mismatches_rejected).
_SUFFIXES = {"JR", "SR", "II", "III", "IV"}

# Boilerplate abbreviations that appear in nearly every NC/SC deed property description --
# sharing only these proves nothing about which specific parcel is meant (every deed in a
# township says "TW"; every acreage deed says "AC"). A real match needs a shared token outside
# this set (a placename, subdivision name, or distinctive number).
_DESC_STOPWORDS = {
    "PD", "TW", "AC", "BK", "PG", "LT", "LTS", "LOT", "LOTS", "BL", "MAP", "TWNSHP",
    "SUB", "TRS", "TR", "SEC", "SUBDIVISION", "TOWNSHIP", "TRACT", "TRACTS", "SNB", "BB",
    "TC", "MMC", "SONC", "RD", "ST", "LN", "DR", "AVE", "CT", "HWY",
}


def parse_name_parts(name: Optional[str]) -> dict:
    """Best-effort (last, first, middle, suffix) from a name string in either
    'LAST FIRST MIDDLE SUFFIX' (board owner_name) or 'LAST, FIRST MIDDLE' /
    'LAST FIRST M.' (deed party) shape. Trailing parenthetical suffixes like
    '(JR)' are normalized to a bare suffix token first."""
    s = (name or "").strip().upper()
    if not s:
        return {"last": "", "first": "", "middle": "", "suffix": ""}
    s = re.sub(r"\(\s*(JR|SR|II|III|IV|V)\s*\)", r" \1", s)
    s = s.replace(",", " ")
    tokens = [t for t in re.split(r"\s+", s) if t]
    suffix = ""
    if tokens and tokens[-1].rstrip(".") in _SUFFIXES:
        suffix = tokens.pop().rstrip(".")
    last = tokens[0] if tokens else ""
    first = tokens[1] if len(tokens) > 1 else ""
    middle = " ".join(tokens[2:]) if len(tokens) > 2 else ""
    return {"last": last, "first": first, "middle": middle, "suffix": suffix}


def _middle_compatible(a: str, b: str) -> bool:
    """True if two middle-name tokens could be the same person's: equal, or one is a
    single-letter initial of the other's first letter (e.g. 'H' vs 'H.' vs 'HAROLD'),
    or either is simply absent (not enough information to contradict a match)."""
    a, b = a.strip().rstrip("."), b.strip().rstrip(".")
    if not a or not b:
        return True
    if a == b:
        return True
    if len(a) == 1 or len(b) == 1:
        return a[0] == b[0]
    return False


def _suffix_conflicts(o: dict, d: dict) -> bool:
    """True if the two sides' generational-suffix slots disagree. Both-present-and-different
    is an obvious conflict; one side having a suffix (JR/SR/...) while the other side put a
    *different* value (a middle name/initial) in that same trailing slot is also a conflict --
    confirmed on the real trial's "GREEN JOHN (JR)" vs. deed "GREEN JOHN A" case, where the
    deed's trailing "A" is incompatible information, not merely missing information."""
    o_suf, d_suf = o["suffix"], d["suffix"]
    if o_suf and d_suf:
        return o_suf != d_suf
    if o_suf and not d_suf:
        return bool(d["middle"])
    if d_suf and not o_suf:
        return bool(o["middle"])
    return False


def full_identity_match(board_owner: Optional[str], deed_party: Optional[str]) -> bool:
    """True only if last, first, AND middle/suffix are all consistent -- stricter than the
    last+first-only match the ROD adapters themselves use to find index candidates."""
    o = parse_name_parts(board_owner)
    d = parse_name_parts(deed_party)
    if not o["last"] or not o["first"] or not d["last"] or not d["first"]:
        return False
    if o["last"] != d["last"] or o["first"] != d["first"]:
        return False
    if _suffix_conflicts(o, d):
        return False
    if not _middle_compatible(o["middle"], d["middle"]):
        return False
    return True


def _normalize_desc_tokens(text: Optional[str]) -> set[str]:
    """Keep decimal numbers intact (0.57 acres is one fact, not '0' and '57') and drop
    boilerplate abbreviations that say nothing about which parcel is meant."""
    raw = set(re.findall(r"\d+\.\d+|[A-Z0-9]+", (text or "").upper()))
    return {t for t in raw if t not in _DESC_STOPWORDS}


def description_references_parcel(instrument_description: Optional[str], li: Any) -> bool:
    """True if the instrument's own free-text property description shares enough with this
    row's legal description or street address to plausibly name the same parcel. Deliberately
    loose (token overlap, not exact match) since county description abbreviations vary widely
    (e.g. 'PD:WMS TW 0.57 AC'), but boilerplate tokens (PD/TW/AC/...) are stripped first since
    nearly every deed in the county shares them -- a real match needs >=2 shared tokens outside
    that stoplist (a placename, subdivision, or a specific acreage/measurement figure)."""
    desc_tokens = _normalize_desc_tokens(instrument_description)
    if not desc_tokens:
        return False
    candidates = []
    legal = getattr(li, "legal_description", None)
    if legal:
        candidates.append(_normalize_desc_tokens(legal))
    addr = getattr(li, "street_address", None)
    if addr:
        candidates.append(_normalize_desc_tokens(addr))
    for cand in candidates:
        shared = desc_tokens & cand
        shared = {t for t in shared if len(t) >= 2}
        if len(shared) >= 2:
            return True
    return False


def _grantees(last_deed: dict) -> list[str]:
    """The party or parties who RECEIVED title on this deed -- the side that should match the
    board's owner_name, never the grantor (the seller, always a different person/entity by
    definition). Real stored last_deed dicts (nc_chain.py's IndexRecord.to_dict(), used by every
    NC chain adapter) carry this as a plural 'grantees' list, not a singular 'grantee' string --
    confirmed against real board data 2026-12-23 after the gate's first singular-key version
    returned no match on any real row. The singular key is kept as a fallback only for a
    hand-built caller that used it."""
    grantees = last_deed.get("grantees")
    if isinstance(grantees, list) and grantees:
        return [g for g in grantees if g]
    single = last_deed.get("grantee")
    return [single] if single else []


def gate_chain_binding(binding: Optional[dict], li: Any, last_deed: Optional[dict]) -> tuple[bool, str]:
    """(store_on_board, reason). store_on_board is True only when:
      - binding status is already "book_page" or "sale_date" (bind_chain()'s own
        row-record-confirmed tiers), or
      - binding status is "name_only" (or missing) but first+middle+suffix all agree with AT
        LEAST ONE of the deed's grantees AND the chain's last_deed description references this
        parcel/address.
    Every other case (no binding at all, "contradicted", "unbound", a bare name match with no
    description corroboration) returns False -- the caller must write the result to a
    candidates file only, never to the row."""
    status = (binding or {}).get("status")
    if status in ("book_page", "sale_date"):
        return True, status
    if status in ("contradicted", "unbound"):
        return False, status
    last_deed = last_deed or {}
    owner = getattr(li, "owner_name", None)
    desc_ok = description_references_parcel(last_deed.get("description"), li)
    if desc_ok and any(full_identity_match(owner, g) for g in _grantees(last_deed)):
        return True, "strict_name_and_description"
    return False, status or "name_only"
