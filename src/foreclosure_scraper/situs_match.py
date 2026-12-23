"""One definition of "these two property addresses are the same house" for enrichers that
confirm a joined record against a row (2026-12-23).

The first word of the street is not enough: '20 Ridge St' and '20 Ridge Top Acres Rd', or
'1 Freedom Ln' and '12 Freedom Farm Rd', are different properties. The whole street name is
compared, with suffixes normalised, directionals and unit designators dropped.
"""
from __future__ import annotations

import re
from typing import Optional

_SUFFIX = {"STREET": "ST", "ROAD": "RD", "AVENUE": "AVE", "AV": "AVE", "DRIVE": "DR", "LANE": "LN",
           "COURT": "CT", "PLACE": "PL", "CIRCLE": "CIR", "TERRACE": "TER", "TRAIL": "TRL",
           "BOULEVARD": "BLVD", "HIGHWAY": "HWY", "PARKWAY": "PKWY", "EXTENSION": "EXT",
           "COVE": "CV", "HEIGHTS": "HTS", "POINT": "PT", "TR": "TRL", "HY": "HWY", "PKY": "PKWY",
           "CROSSING": "XING", "SQUARE": "SQ", "TRACE": "TRCE", "ALLEY": "ALY"}
_SUFFIXES = frozenset(_SUFFIX.values()) | {"WAY", "LOOP", "RUN", "TRCE", "XING", "SQ", "ALY"}
_DIRECTIONS = frozenset({"N", "S", "E", "W", "NE", "NW", "SE", "SW", "NORTH", "SOUTH", "EAST", "WEST"})
_UNIT = re.compile(r"\b(?:UNIT|APT|STE|SUITE|LOT|BLDG)\b.*$")


def street_parts(address) -> Optional[tuple]:
    """(house number, street-name words, suffix or None) of the street line of `address`, or
    None when it has no leading house number. Anything after the street line (a city, a state,
    a zip written on the same line) must be cut by the caller or it reads as street words;
    a trailing 5-digit zip and 2-letter state are dropped here."""
    s = re.sub(r"[.,#]", " ", str(address or "").upper())
    s = _UNIT.sub("", s)
    m = re.match(r"\s*(\d+)[A-Z]?\s+(.*)", s)
    if not m:
        return None
    words = [_SUFFIX.get(w, w) for w in m.group(2).split() if w not in _DIRECTIONS]
    # a trailing zip, and a trailing 2-letter state -- but never a 2-letter street suffix
    # (LN, RD, DR, ST, CT, PL ...): dropping one made 'Willow Breeze Ln' equal 'Willow Breeze Dr'.
    while len(words) > 2 and (re.fullmatch(r"\d{5}(?:-?\d{4})?", words[-1])
                              or (re.fullmatch(r"[A-Z]{2}", words[-1]) and words[-1] not in _SUFFIXES)):
        words.pop()
    if not words:
        return None
    # the street line ends at its first suffix: what follows is the city
    for i, w in enumerate(words):
        if w in _SUFFIXES and i > 0:
            return (m.group(1), tuple(words[:i]), w)
    return (m.group(1), tuple(words), None)


def same_street_address(a, b) -> Optional[bool]:
    """True when both name the same house: equal house number, equal whole street name, and
    equal suffix where both give one. False when they differ. None when either has no house
    number (nothing to compare)."""
    pa, pb = street_parts(a), street_parts(b)
    if not pa or not pb:
        return None
    return pa[0] == pb[0] and pa[1] == pb[1] and (pa[2] == pb[2] or not pa[2] or not pb[2])
