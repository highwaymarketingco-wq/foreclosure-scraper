"""Does the owner mail from somewhere other than the property? Three-valued (2026-12-23).

    False  not absentee: same house number and same street, and the city or zip agree (or the
           property gives neither and the mailing's tail is only a city, state and zip)
    True   absentee: the number differs, the street differs, or city and zip both differ
    None   unknown: a PO box, a property with no real house number, a suffix that conflicts
           on an otherwise equal street, or one of city / zip differing with the other missing

Unknown is not a difference: it earns no bonus and opens no route to WARM.

The old test (enrichment_owner_mailing._is_absentee) was "the property text is a substring of
the mailing, or every property word occurs in the mailing". '1407 DOGWOOD ROAD' is not a
substring of '1407 DOGWOOD RD WEST COLUMBIA SC 29172', so 43,727 rows whose owner mails to
the property were stored absentee, 36,519 of them Lexington and York HOMESTEAD rows.
"""
from __future__ import annotations

import re
from typing import Optional

_SUFFIX = {"STREET": "ST", "ROAD": "RD", "AVENUE": "AVE", "AV": "AVE", "DRIVE": "DR", "LANE": "LN",
           "COURT": "CT", "PLACE": "PL", "CIRCLE": "CIR", "TERRACE": "TER", "TRAIL": "TRL", "TR": "TRL",
           "BOULEVARD": "BLVD", "HIGHWAY": "HWY", "HY": "HWY", "PARKWAY": "PKWY", "PKY": "PKWY",
           "EXTENSION": "EXT", "COVE": "CV", "HEIGHTS": "HTS", "POINT": "PT", "CROSSING": "XING",
           "SQUARE": "SQ", "TRACE": "TRCE", "ALLEY": "ALY"}
_SUFFIXES = frozenset(_SUFFIX.values()) | {"WAY", "LOOP", "RUN"}
_DIR = {"NORTH": "N", "SOUTH": "S", "EAST": "E", "WEST": "W", "N": "N", "S": "S", "E": "E", "W": "W",
        "NE": "NE", "NW": "NW", "SE": "SE", "SW": "SW"}
_PO_BOX = re.compile(r"\b(?:P\s*\.?\s*O\s*\.?\s*(?:BOX|DRAWER)|POST OFFICE BOX|PMB)\b|^\s*BOX\s+\d", re.I)
_UNIT = re.compile(r"\s(?:#|APT|UNIT|STE|SUITE|LOT|BLDG|TRLR)\b.*$")
_ZIP = re.compile(r"\b(\d{5})(?:-?\d{4})?\b")


def _tokens(text: str) -> list[str]:
    s = re.sub(r"[.,;]", " ", str(text or "").upper())
    s = re.sub(r"(?<=\d)(?=[A-Z]\b)", " ", s)          # '208W POPLAR' -> '208 W POPLAR'
    return s.split()


def _parse(text: str, *, cut_city: bool) -> Optional[tuple[str, list[str], Optional[str], list[str]]]:
    """(house number, street-name words, suffix, the words after the street) or None.
    Directionals are dropped unless they ARE the name ('E ST', 'WEST CIR', 'NORTH ST': a
    directional word directly before a suffix). Single letters (unit marks) are dropped.
    `cut_city`: for a property address, words after the suffix are a city and are dropped."""
    t = _tokens(_UNIT.sub("", " " + str(text or "").upper().split(",")[0] if cut_city else " " + str(text or "").upper()))
    if not t or not re.fullmatch(r"\d+", t[0]) or int(t[0]) == 0:
        return None
    num, rest = str(int(t[0])), [_SUFFIX.get(w, w) for w in t[1:]]
    name: list[str] = []
    suffix = None
    i = 0
    while i < len(rest):
        w = rest[i]
        nxt = rest[i + 1] if i + 1 < len(rest) else None
        if w in _SUFFIXES and name and nxt not in _SUFFIXES:      # 'SPRING COVE RD': RD is the suffix
            suffix = w
            i += 1
            break
        if w in _DIR and not (nxt in _SUFFIXES and not name):
            i += 1
            continue
        if len(w) == 1 and w.isalpha():
            i += 1
            continue
        if not cut_city and _ZIP.fullmatch(w) and name:
            break
        name.append(_DIR.get(w, w) if (w in _DIR and nxt in _SUFFIXES) else w)
        i += 1
    tail = [w for w in rest[i:] if w not in _DIR and not (len(w) == 1 and w.isalpha())]
    return (num, name, suffix, tail) if name else None


def _zip_and_city_differ(mailing, city, zip_code) -> tuple[Optional[bool], Optional[bool]]:
    """(zip differs, city differs): True / False, or None when a side has none to compare."""
    mzips = set(_ZIP.findall(str(mailing)))
    pz = _ZIP.search(str(zip_code or ""))
    pcity = re.sub(r"[^A-Z ]", "", str(city or "").upper()).strip()
    mtext = re.sub(r"[^A-Z ]", " ", str(mailing).upper())
    zd = (pz.group(1) not in mzips) if (pz and mzips) else None
    cd = (re.search(r"\b%s\b" % re.escape(pcity), mtext) is None) if pcity else None
    return zd, cd


def absentee_decision(prop_addr, mailing, city=None, zip_code=None) -> Optional[bool]:
    """True / False / None as in the module docstring. `city` and `zip_code` are the
    PROPERTY's, when the row has them."""
    if not prop_addr or not mailing:
        return None
    if _PO_BOX.search(str(mailing)):
        # A box says nothing about where the owner lives, unless it sits in another city AND
        # another zip than the property (both known): then the owner collects mail elsewhere.
        bz, bc = _zip_and_city_differ(mailing, city, zip_code)
        return True if (bz and bc) else None
    p = _parse(prop_addr, cut_city=True)
    m = _parse(mailing, cut_city=False)
    if p is None:
        # A situs with a subdivision prefix ('SPRINGSIDE  300 SPRINGSIDE CIR', Anderson) has no
        # leading number: when every word of it is in the mailing it is the same house.
        # Otherwise rule A: no real house number on the property, so unknown.
        pt, mt = _tokens(prop_addr), set(_tokens(mailing))
        if len(pt) >= 2 and any(t.isdigit() and int(t) for t in pt) and all(t in mt for t in pt):
            return False
        return None
    if m is None:
        return None
    if p[0] != m[0]:
        return True
    pname, mname = p[1], m[1]
    # the mailing has no cut after a suffix-less street, so its name runs on into the city:
    # the property's name must be the START of it
    if mname[:len(pname)] != pname:
        return True
    extra = mname[len(pname):]
    if p[2] and m[2] and p[2] != m[2] and not extra:
        return None                       # same name, conflicting suffix: cannot decide
    if p[2] and extra and not m[2]:
        return True                       # 'OAK ST' against 'OAK HILL ...'
    if p[2] and m[2] and extra:
        return True                       # 'JEFFERSON DAVIS HWY' against 'JEFFERSON DAVIS OLD HWY'
    if extra and m[2] and not p[2]:
        return None                       # '100 OAK' against '100 OAK HILL RD': cannot decide
    if not extra and not m[3]:
        return False                      # the mailing is the street line alone: nothing to compare
    tail_text = " ".join(extra + m[3])
    mzips = set(_ZIP.findall(str(mailing)))
    pzip = (_ZIP.search(str(zip_code or "")) or [None])
    pzip = pzip[0][:5] if pzip and pzip[0] else None
    pcity = re.sub(r"[^A-Z ]", "", str(city or "").upper()).strip()
    mtext = re.sub(r"[^A-Z ]", " ", str(mailing).upper())
    zip_cmp = (pzip in mzips) if (pzip and mzips) else None
    city_cmp = (re.search(r"\b%s\b" % re.escape(pcity), mtext) is not None) if pcity else None
    if zip_cmp or city_cmp:
        return False
    if zip_cmp is None and city_cmp is None:
        # the property gives neither: not absentee when what follows the street is only a
        # city, state and zip (no second address on the line)
        return False if not re.search(r"\d", _ZIP.sub("", tail_text)) else None
    if zip_cmp is False and city_cmp is False:
        return True
    return None                           # one differs, the other is missing


def is_po_box(mailing) -> bool:
    return bool(mailing) and bool(_PO_BOX.search(str(mailing)))
