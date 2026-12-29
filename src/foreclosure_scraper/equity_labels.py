"""Value-floor, spread and per-owner labels on the as-is figures. Labels only: no score, tier or
rank reads them; the dashboard sorts a below-floor row lower inside its own tier.

  raw['calc']    under_value_floor, value_floor      county as-is value under the floor
  raw['equity']  owners_named, owners_complete, per_owner_as_is, per_owner_note,
                 under_per_owner_caution, under_spread_floor

As-is value is the county's own value (calc.as_is_source), never an after-repair value.
Nothing is guessed: a parcel whose heirs were not counted has no per-owner figure, and an owner
list that may be incomplete gives an upper limit, labelled as one.
"""
from __future__ import annotations

import html
import re
from typing import Optional

from .lead_settings import value as setting
from .signal_freshness import owner_names_a_death

CALC_KEYS = ("under_value_floor", "value_floor")
EQUITY_KEYS = ("owners_named", "owners_complete", "per_owner_as_is", "per_owner_note",
               "under_per_owner_caution", "under_spread_floor")

NOTE_EVEN = "even split among the owners named on the row; shares not on record"
NOTE_AT_MOST = "at most this: there may be more owners than the row names"
NOTE_HEIRS_UNKNOWN = "unknown: heirs not counted"
NOTE_NO_OWNER = "unknown: no owner name on the row"
NOTE_LIFE_ESTATE = "unknown: life estate; the life tenant does not hold the full equity"

#: wording that says the name list is not the whole list
_MORE_OWNERS_RE = re.compile(
    r"\bET\.?\s*(ALS?|UX|VIR)\b|\bETALS?\b|\bETUX\b|\bETVIR\b|\bOTHERS\b"
    # wording that means at least one more owner than is named
    r"|\bSURVIVORSHIP\b|(?:&|\bAND\b)\s*(?:WIFE|HUSBAND|SPOUSE)\b|\bSPOUSE\b|\bH\s*&\s*W\b"
    # a trailing LE is usually life-estate shorthand: never call it a complete single owner
    r"|[\s\-]LE\s*$", re.I)
_LIFE_RE = re.compile(r"\bLIFE[\s\-]*(?:ESTATE|EST\b|TENANT)|\bLF[\s\-]+EST\b|\bL/E\b"
                      r"|\(\s*(?:LE|LIFE|L[\s\-]EST)\s*\)|\bREMAINDER", re.I)
#: a life-estate ending cut off by the source's field width
_LIFE_CUT_RE = re.compile(r"\(?\bLIFE(?:[\s\-]+(ONLY|ESTAT|ESTA|EST|ES|E))?[\s.)]*(?=$|;|&|\+)", re.I)
#: "... LIFE" after one of these is a name ("WORD OF LIFE", "NEW LIFE")
_LIFE_NAME_WORDS = frozenset("OF FOR IN NEW ABUNDANT CHURCH MINISTRIES".split())
#: the last word of a company's name
_CO_SUFFIX = frozenset("LLC INC CORP CO LP LLP LTD PLLC PC COMPANY CORPORATION INCORPORATED".split())
_PERSON_SUFFIX = frozenset("JR SR II III IV".split())
#: words that belong to a company's own name and do not by themselves make a second holder
_CO_WORDS = _CO_SUFFIX | frozenset(
    "SON SONS DAUGHTER DAUGHTERS BROTHER BROTHERS BRO BROS ASSOC ASSOCIATES PARTNER PARTNERS GROUP "
    "BANK TRUST BUILDING SUPPLY SERVICE SERVICES PROPERTIES PROPERTY HOLDINGS INVESTMENTS INVESTMENT "
    "ENTERPRISES DEVELOPMENT CONSTRUCTION REALTY FARM FARMS RENTALS THE".split())
#: a care-of line runs to the end of its ';' field ("% NAME" is the same line; "50% INT" is not)
_CARE_RE = re.compile(r"(?:\bC/O\b|(?<!\d)(?<!\d )%(?=\s*[A-Z]))[^;]*", re.I)
_ALIAS_RE = re.compile(r"(?:\b[AFN]/K/A\b|\bD/B/A\b|\(\s*AKA\s*\))[^;&+]*", re.I)
_SPOUSE_RE = re.compile(r"\b[HW]/[HW]\b", re.I)
_FRACTION_RE = re.compile(r"\d+\s*/\s*\d+|\d+(?:\.\d+)?\s*%")
_JOINT_RE = re.compile(r"\(?\s*\b(?:JTWROS|JTROS|WROS)\b\s*\)?", re.I)
_JOINER_RE = re.compile(r"&|\+|/|\bAND\b", re.I)
_SUFFIX_COMMA_RE = re.compile(r",\s*(?:JR|SR|II|III|IV|ET\s*AL|ETAL|HEIRS?|TRUSTEES?|LLC|INC)\b\.?", re.I)
#: a piece made only of these words is not another owner
_NOT_A_NAME = frozenset("ET AL ETAL UX ETUX VIR ETVIR OTHERS HEIR HEIRS ASSIGNS DEVISEES UNKNOWN TRUSTEE "
                        "TRUSTEES TR WIFE HUSBAND SPOUSE JR SR II III IV OF THE".split())


def _key(text) -> str:
    return " ".join(re.findall(r"[A-Z0-9]+", html.unescape(str(text or "")).upper()))


def _care_of(entry) -> bool:
    texts = (entry.get("raw"), entry.get("name")) if isinstance(entry, dict) else (entry,)
    return any(str(t or "").lstrip().upper().startswith(("C/O", "%")) for t in texts)


def _words(text) -> list:
    """Name words, with dotted initials run together ("L.L.C." -> "LLC")."""
    return _key(str(text or "").replace(".", "")).split()


def _cut_life(name: str) -> str:
    """``name`` without any cut-off life-estate ending. A company name ending in LIFE is kept."""
    from .name_normalize import classify_entity_type

    def drop(m):
        before = re.split(r"[;&+]", m.string[:m.start()])[-1]
        words = _words(before)
        if not words or classify_entity_type(before) in ("entity", "government"):
            return m.group(0)
        if not m.group(1) and (len(words) < 2 or words[-1] in _LIFE_NAME_WORDS):
            return m.group(0)
        return " "

    return _LIFE_CUT_RE.sub(drop, name)


def _company_holders(text: str) -> tuple[list, bool]:
    """(holders in a company's owner field, may one of them be a second owner).

    A joiner separates two where it follows a whole company name, or links a company to a piece
    that is plainly a person. "SMITH & SONS LLC" is one. "DOE JANE & ACME LLC" reads the same as
    "TURNER HEATING AND AIR LLC": counted as one, and the list is called possibly short."""
    def personlike(words):
        return (len(words) > 1 and any(len(w) > 1 for w in words)      # "A R" is no name
                and not _CO_WORDS.intersection(words))

    def plain_person(piece, words):
        return personlike(words) and ("," in _SUFFIX_COMMA_RE.sub("", piece)
                                      or bool(_PERSON_SUFFIX.intersection(words))
                                      or (len(words) > 2 and len(words[-1]) == 1     # "DOE JANE A", not "U S FIDELITY"
                                              and len(words[0]) > 1 and len(words[1]) > 1))

    holders: list = []
    unsure = False
    if text.lstrip().startswith(","):                # what trails a survivorship tag
        return holders, unsure
    text = re.sub(r"\b([A-Z])&([A-Z])\b", r"\1\2", text, flags=re.I)       # "P&W" is one word
    for piece in _JOINER_RE.split(text):
        words = _words(piece)
        described = words[:1] == ["A"] and len(words) > 2 and words[-1] in _CO_SUFFIX   # "/A OHIO CORP"
        if described or not set(words) - _NOT_A_NAME - _CO_SUFFIX:
            if holders:
                holders[-1] += " " + piece
            continue
        if not holders:
            holders.append(piece)
            continue
        prev = _words(holders[-1])
        company = bool(_CO_SUFFIX.intersection(words))
        if set(words) - _CO_WORDS - _NOT_A_NAME:     # the piece has a name of its own
            if (prev[-1] in _CO_SUFFIX
                    or (company and plain_person(holders[-1], prev))
                    or (_CO_WORDS.intersection(prev) and plain_person(piece, words))):
                holders.append(piece)
                continue
            unsure = unsure or (company and personlike(prev)) \
                or bool(_CO_WORDS.intersection(prev) and personlike(words))
        holders[-1] += " & " + piece
    return holders, unsure


def value_floor_fields(as_is_value) -> dict:
    """{} at or above the floor, or with no as-is value."""
    floor = setting("value_floor_as_is")
    if not as_is_value or as_is_value <= 0 or as_is_value >= floor:
        return {}
    return {"under_value_floor": True, "value_floor": floor}


def life_estate_on_row(li) -> bool:
    raw = li.raw if isinstance(li.raw, dict) else {}
    heirs = raw.get("heir_estate") if isinstance(raw.get("heir_estate"), dict) else {}
    return bool(heirs.get("life_estate") or heirs.get("match") == "life_estate"
                or _LIFE_RE.search(str(li.owner_name or ""))
                or _cut_life(str(li.owner_name or "")) != str(li.owner_name or ""))


def _split_names(name: str, trust: bool) -> tuple[list, bool]:
    """(distinct owner names printed in the field, may the list be short or mis-split)."""
    short = bool(_MORE_OWNERS_RE.search(name)) or bool(_SPOUSE_RE.search(name)) \
        or bool(_ALIAS_RE.search(name))
    text = _cut_life(_CARE_RE.sub(" ", name))
    for pattern in (_ALIAS_RE, _SPOUSE_RE, _LIFE_RE, _FRACTION_RE):
        text = pattern.sub(" ", text)
    text, joint = _JOINT_RE.subn(";", text)
    text = re.sub(r"\([^()]*\)", " ", text)
    if "(" in text:                                   # a name cut off mid-field
        short, text = True, re.sub(r"\([^;]*", " ", text)
    names: dict = {}
    for segment in text.split(";"):
        if _SUFFIX_COMMA_RE.sub("", segment).count(",") > 1:   # "DOE, JANE, ROE, JOHN"
            short = True
        pieces = _JOINER_RE.split(segment)
        if len(pieces) > 1:
            short = True
            if trust:                                 # "THE A AND B TRUST" is one holder
                pieces = [segment]
        for piece in pieces:
            key = _key(piece)
            if set(key.split()) - _NOT_A_NAME:
                names.setdefault(key, piece)
    if joint and len(names) < 2:                      # survivorship takes at least two
        short = True
    return list(names), short


def owners_on_row(li) -> tuple[int, bool, bool]:
    """(owners named on the row, is that the whole list, is this an estate).

    A care-of line and a heir-roll entry with role "other" are not owners."""
    from .call_ready import owner_kind           # lazy: call_ready imports the scorer
    raw = li.raw if isinstance(li.raw, dict) else {}
    heirs = raw.get("heir_estate") if isinstance(raw.get("heir_estate"), dict) else {}
    named = heirs.get("heir_names") if isinstance(heirs.get("heir_names"), list) else []
    owners, not_owners = [], set()
    for h in named:
        if _care_of(h) or (isinstance(h, dict) and h.get("role") in ("other", "care_of")):
            if isinstance(h, dict):
                not_owners.update(_key(h.get(k)) for k in ("raw", "name") if h.get(k))
        else:
            owners.append(h)
    name = html.unescape(str(li.owner_name or ""))
    name = ";".join(p for p in name.split(";") if _key(p) and _key(p) not in not_owners)
    estate = bool(heirs) or owner_names_a_death(str(li.owner_name or ""))
    kind = owner_kind(li) if name else "unknown"
    if not estate and kind == "entity" and ";" not in name and _key(_CARE_RE.sub(" ", name)):
        # one owner of record, unless the field says otherwise or joins it to someone else
        text = _cut_life(_CARE_RE.sub(" ", name))
        for pattern in (_ALIAS_RE, _SPOUSE_RE, _LIFE_RE, _FRACTION_RE, _MORE_OWNERS_RE):
            text = pattern.sub(" ", text)
        parts = [_company_holders(part) for part in _JOINT_RE.split(text)]
        holders = {_key(h) for found, _ in parts for h in found}
        unsure = any(u for _, u in parts)
        flagged = any(p.search(name) for p in (_MORE_OWNERS_RE, _SPOUSE_RE, _JOINT_RE)) \
            or life_estate_on_row(li)
        return max(len(holders), 1), len(holders) < 2 and not (flagged or unsure), False
    names, short = _split_names(name, kind == "trust")
    n = max(len(owners), len(names))
    complete = bool(n) and not estate and not short and not life_estate_on_row(li)
    return n, complete, estate


def per_owner_fields(li, value_as_is, as_is_value=None, evidenced: bool = False) -> dict:
    """The per-owner and spread fields for an equity block with an as-is equity figure."""
    if value_as_is is None:
        return {}
    out: dict = {}
    n, complete, estate = owners_on_row(li)
    out["owners_named"], out["owners_complete"] = n, complete
    # one name on an estate parcel is the person who died, not an heir
    life = life_estate_on_row(li)
    if life and (n or str(li.owner_name or "").strip()):
        # life tenant and remainder holders do not own equal shares: no split at any count
        out.update(per_owner_as_is=None, per_owner_note=NOTE_LIFE_ESTATE)
    elif estate and n < 2:
        out.update(per_owner_as_is=None, per_owner_note=NOTE_HEIRS_UNKNOWN)
    elif not n:
        out.update(per_owner_as_is=None, per_owner_note=NOTE_NO_OWNER)
    else:
        each = round(value_as_is / n, -2)
        out.update(per_owner_as_is=each, per_owner_note=NOTE_EVEN if complete else NOTE_AT_MOST)
        # an upper limit under the line is still under the line
        if each < setting("equity_per_owner_caution"):
            out["under_per_owner_caution"] = True
    # Spread = value less debts and costs, so it is never above the equity. Equity under the floor
    # on a recorded debt, or a whole value under it, puts the spread under it too.
    floor = setting("spread_floor")
    if (evidenced and value_as_is < floor) or (as_is_value and as_is_value < floor):
        out["under_spread_floor"] = True
    return out
