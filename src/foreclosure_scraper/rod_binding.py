"""Where a deed-office search BY OWNER NAME is stored on a row.

A search by owner name returns every instrument indexed under that name in the county. It is
not tied to the row's parcel: a common name, a prior owner of the same name or another parcel
of the same owner all come back. Decision 2026-12-23: such a result is a candidate, not a
finding about the parcel.

  raw['rod_candidates']  the whole name-search summary, with `reason` and `withheld_on`.
                         Nothing scores, flags, filters or exports from it.
  raw['rod']             ONLY the instruments whose book and page equal the row's own deed
                         reference (the parcel record's latest-deed book and page) AND on which
                         the row's owner is the buyer (hand-read 2026-12-23: on about 1 in 12
                         the row's owner is the SELLER, i.e. the row's owner is out of date; those
                         stay in the candidates block under `bound_not_kept`). No counts
                         and no mortgage or lien fields: those describe the name search, not
                         this deed. Absent when nothing is bound.

The enrichers that search by name (Gaston, the generic family, Aumentum, CCHS, Spartanburg) and
their backfill scripts all store through `store_name_search`, and decide "already searched" with
`name_search_block`, so a withdrawn block is not put back and a searched row is not searched again.
"""
from __future__ import annotations

import re
from datetime import date
from typing import Any, Optional

NAME_ONLY_REASON = "deed-office search by owner name, not bound"
BOUND_BY = "book and page equal the parcel's deed reference"
BOUND_SCOPE = "bound_instruments_only"
UNCONFIRMED_NOTE = "deed search by owner name on file, not confirmed for this parcel"
#: raw['rod'].source values written by a search by owner name
NAME_SEARCH_SOURCES = frozenset({"gaston_rod", "generic_rod", "aumentum_rod", "cchs_rod",
                                 "spartanburg_rod_render"})
#: (block, book field, page field): where a row carries its parcel's own deed reference
_DEED_REF_FIELDS = (("county_deed_ref", "book", "page"),
                    ("gis_attrs_full", "txt_deedbook", "txt_deedpage"),
                    ("gis", "deed_book", "deed_page"))


def book_page(book: Any, page: Any) -> Optional[tuple]:
    """(book, page) reduced to letters and digits with leading zeros dropped, or None when either
    is empty. '0140-R' / '012' and '140R' / '12' compare equal."""
    b = re.sub(r"[^0-9A-Z]", "", str(book or "").upper()).lstrip("0")
    p = re.sub(r"[^0-9A-Z]", "", str(page or "").upper()).lstrip("0")
    return (b, p) if b and p else None


def row_deed_refs(raw: Any) -> set:
    """Every (book, page) the row's own parcel record gives as its deed reference."""
    out = set()
    if not isinstance(raw, dict):
        return out
    for block, bk, pg in _DEED_REF_FIELDS:
        d = raw.get(block)
        if isinstance(d, dict):
            ref = book_page(d.get(bk), d.get(pg))
            if ref:
                out.add(ref)
    return out


def bound_instruments(raw: Any, summ: Any) -> list:
    """The instruments of a name-search summary whose book and page equal the row's deed reference."""
    refs = row_deed_refs(raw)
    if not refs or not isinstance(summ, dict):
        return []
    return [dict(i) for i in (summ.get("instruments") or [])
            if isinstance(i, dict) and book_page(i.get("book"), i.get("page")) in refs]


_NAME_NOISE = frozenset({"LLC", "INC", "THE", "AND", "TRUST", "TRUSTEE", "HEIRS", "ESTATE", "ETAL"})


def _name_words(name: Any) -> set:
    return {w for w in re.sub(r"[^A-Z ]", " ", str(name or "").upper()).split()
            if len(w) > 2 and w not in _NAME_NOISE}


def owner_side(owner_name: Any, instrument: dict) -> str:
    """Which side of a bound instrument the row's owner name is on, by how many of the owner's
    name words each side shares: 'grantee' (the deed vests the row's owner), 'grantor' (the
    parcel's latest deed conveys AWAY from the row's owner: the owner on the row may be out of
    date), 'both' (equal on both sides, e.g. an owner adding a spouse) or 'neither'."""
    own = _name_words(owner_name)
    ge, gr = len(own & _name_words(instrument.get("grantee"))), len(own & _name_words(instrument.get("grantor")))
    if not ge and not gr:
        return "neither"
    return "grantee" if ge > gr else "grantor" if gr > ge else "both"


#: a bound instrument is kept in raw['rod'] only when the row's owner is the buyer on it
KEPT_OWNER_SIDES = frozenset({"grantee", "both"})
NOT_KEPT_NOTE = ("the parcel's deed reference matches an instrument on which the row's owner is "
                 "not the buyer: the owner on the row may be out of date")


def split_name_search(raw: Any, summ: dict, today: Optional[date] = None, owner_name: Any = None) -> tuple:
    """(candidates block, bound block or None) for one name-search summary on one row."""
    cand = dict(summ)
    cand.setdefault("reason", NAME_ONLY_REASON)
    cand.setdefault("withheld_on", (today or date.today()).isoformat())
    matched = bound_instruments(raw, summ)
    for i in matched:
        i["bound_by"] = BOUND_BY
        i["owner_side"] = owner_side(owner_name, i)
    kept = [i for i in matched if i["owner_side"] in KEPT_OWNER_SIDES]
    if matched and not kept:
        cand["bound_not_kept"] = {"note": NOT_KEPT_NOTE, "instruments": matched}
    if not kept:
        return cand, None
    bound = {"source": summ.get("source"), "scope": BOUND_SCOPE, "bound_by": BOUND_BY,
             "instruments": kept, "bound_instrument_count": len(kept)}
    if summ.get("fetched_at"):
        bound["fetched_at"] = summ["fetched_at"]
    return cand, bound


def store_name_search(li: Any, summ: dict, today: Optional[date] = None) -> Optional[dict]:
    """Store a name-search summary on a listing. Returns the bound block, or None."""
    if not isinstance(li.raw, dict):
        li.raw = {}
    cand, bound = split_name_search(li.raw, summ, today, getattr(li, "owner_name", None))
    li.raw["rod_candidates"] = cand
    # A small marker a display may read ("mortgage: unconfirmed") without reading the candidates.
    li.raw["rod_unconfirmed"] = {"note": UNCONFIRMED_NOTE, "has_mortgage": bool(summ.get("has_mortgage")),
                                 "has_adverse_lien": bool(summ.get("has_adverse_lien")),
                                 "on": cand["withheld_on"]}
    old = li.raw.get("rod")
    if isinstance(old, dict) and not is_name_search_block(old) and not is_bound_only(old):
        return None                      # another writer's deed block (a scraped notice): left as it is
    if bound:
        li.raw["rod"] = bound
    elif old is not None:
        # An older whole name-search block, or a bound block the parcel record no longer supports.
        # Set to None, not popped: a merge patch cannot say "delete" by leaving a key out.
        li.raw["rod"] = None
    return bound


def is_name_search_block(block: Any) -> bool:
    """Is this raw['rod'] a WHOLE name-search summary (not the bound-only form)?"""
    if not isinstance(block, dict) or block.get("scope") == BOUND_SCOPE:
        return False
    src = str(block.get("source") or "")
    return src in NAME_SEARCH_SOURCES or src.startswith("nc_render:")


def is_bound_only(block: Any) -> bool:
    return isinstance(block, dict) and block.get("scope") == BOUND_SCOPE


def name_search_block(raw: Any) -> Optional[dict]:
    """The row's stored name-search summary, wherever it is: raw['rod_candidates'], else an older
    whole block still in raw['rod']. Enrichers use it for "already searched" and its fetched_at."""
    if not isinstance(raw, dict):
        return None
    cand = raw.get("rod_candidates")
    if isinstance(cand, dict):
        return cand
    rod = raw.get("rod")
    return rod if isinstance(rod, dict) and not is_bound_only(rod) else None


def name_search_done(raw: Any) -> bool:
    """Has a deed search already been stored on this row (in either field)?"""
    return isinstance(raw, dict) and (raw.get("rod_candidates") is not None or raw.get("rod") is not None)


def name_search_patch(raw: Any) -> Optional[dict]:
    """The raw patch a backfill script sends for a row `store_name_search` has stamped, or None
    when the row was not stamped: the candidates block, plus raw['rod'] when it is the bound block
    or was cleared (None). A row whose raw['rod'] is another writer's block sends no 'rod' key."""
    if not isinstance(raw, dict) or not isinstance(raw.get("rod_candidates"), dict):
        return None
    out = {"rod_candidates": raw["rod_candidates"]}
    if isinstance(raw.get("rod_unconfirmed"), dict):
        out["rod_unconfirmed"] = raw["rod_unconfirmed"]
    if "rod" in raw and (raw["rod"] is None or is_bound_only(raw["rod"])):
        out["rod"] = raw["rod"]
    return out
