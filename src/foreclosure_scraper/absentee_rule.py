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

from .situs_match import _SUFFIX, _SUFFIXES  # one suffix table for every same-house test

_DIR = {"NORTH": "N", "SOUTH": "S", "EAST": "E", "WEST": "W", "N": "N", "S": "S", "E": "E", "W": "W",
        "NE": "NE", "NW": "NW", "SE": "SE", "SW": "SW"}
_PO_BOX = re.compile(r"\b(?:P\s*\.?\s*O\s*\.?\s*(?:BOX|DRAWER)|POST OFFICE BOX|PMB)\b|^\s*BOX\s+\d", re.I)
_UNIT = re.compile(r"\s(?:#|APT|UNIT|STE|SUITE|LOT|BLDG|TRLR)\b.*$")
_ZIP = re.compile(r"\b(\d{5})(?:-?\d{4})?\b")


def _tokens(text: str) -> list[str]:
    s = re.sub(r"[.,;]", " ", str(text or "").upper())
    s = re.sub(r"(?<=\d)(?=[A-Z]\b)", " ", s)          # '208W POPLAR' -> '208 W POPLAR'
    s = re.sub(r"(?<=\d)(?=(?!(?:ST|ND|RD|TH)\b)[A-Z]{2,})", " ", s)   # '113LOU ROSE LN', not '37TH'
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
            if w == "HWY" and nxt and nxt.isdigit():   # 'S NC HWY 109': the number is the road
                name.append(nxt)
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


_STATES = frozenset("AL AK AZ AR CA CO CT DE DC FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ NM NY NC "
                    "ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY".split())


def mail_state_of(mailing) -> Optional[str]:
    """The state a mailing line ends in ('... LAS VEGAS NV 89140-1624'), or None."""
    m = re.search(r"\b([A-Z]{2})[ ,]*(?:\d{5}(?:-?\d{4})?)?\s*$", str(mailing or "").upper())
    return m.group(1) if m and m.group(1) in _STATES else None


_PLACEHOLDER = re.compile(r"^\s*(?:EXEMPT ACCOUNT|NVA|N/?A|UNKNOWN(?: ADDRESS)?|NONE|0+|(?:X\s*)+|TBD\b.*)\s*$", re.I)


def mailing_usable(mailing) -> bool:
    """Does this mailing line name a place mail can go: a street number or a box?

    Not usable: a city, state and zip alone ('TRYON 28782'), a care-of or attention line alone
    ('C/O PROPERTY MATTERS REALTY'), a placeholder ('Exempt Account', 'NVA', 'UNKNOWN ADDRESS',
    '0', 'X X X X', 'TBD Diggs Rd ...'), other text with no number. The test: drop a trailing
    zip and a trailing ' 0'; what is left must hold a digit or the word BOX. A block's situs is
    the PROPERTY address and never rescues a mailing. Definition agreed with the audit session
    2026-12-23 so one function holds it."""
    s = str(mailing or "").strip()
    if not s or _PLACEHOLDER.match(s):
        return False
    s = re.sub(r"\s+0\s*$", "", re.sub(r"[\s,]*\d{5}(?:-?\d{4})?\s*$", "", s))
    return bool(re.search(r"\d", s) or re.search(r"\bBOX\b", s, re.I))


def usable_mailing_line(om) -> Optional[str]:
    """The mailing line of an owner_mailing block, or the line built from its separate street
    and city fields when the mailing itself is not usable and the street is; else None."""
    if not isinstance(om, dict):
        return om if (isinstance(om, str) and mailing_usable(om)) else None
    if mailing_usable(om.get("mailing")):
        return om["mailing"]
    if mailing_usable(om.get("street")):
        return " ".join(str(x) for x in (om.get("street"), om.get("city"), om.get("mail_state")) if x)
    return None


def absentee_reason(prop_addr, mailing, city=None, zip_code=None, state=None) -> tuple[Optional[bool], str]:
    """(decision, why). `city`, `zip_code` and `state` are the PROPERTY's, when the row has them."""
    if not prop_addr or not mailing:
        return None, "no mailing or no property address"
    if not mailing_usable(mailing):
        return None, "mailing has no street number and no box"
    zd, cd = _zip_and_city_differ(mailing, city, zip_code)
    p = _parse(prop_addr, cut_city=True)
    if _PO_BOX.search(str(mailing)) and p is not None:
        # '4345 PERNA LN PO BOX 211 IRON STATION NC': a street line with a box tacked on is read
        # as the street line. A mailing that is only a box stays a box.
        rest = re.sub(r"(?:P\s*\.?\s*O\s*\.?\s*(?:BOX|DRAWER)|POST OFFICE BOX|PMB)\s*#?\s*\w+", " ", str(mailing), flags=re.I)
        if any(t.isdigit() and str(int(t)) == p[0] for t in _tokens(_ZIP.sub(" ", rest))):
            mailing = rest
    if _PO_BOX.search(str(mailing)):
        # A box says nothing about where the owner lives, unless it sits in another city AND
        # another zip than the property (both known): then the owner collects mail elsewhere.
        if zd and cd:
            return True, "PO box in another city and zip"
        ms = mail_state_of(mailing)
        if state and ms and ms != str(state).upper()[:2]:
            return True, "PO box in another state"
        return None, ("PO box" if p is not None else "PO box, and the property has no real house number")
    m = None
    if p is not None:
        # The street line can follow a name ('C/O E GARRISON 1065 LOCKMAN LANE ...', 'BEDROCK LAND
        # FINANCE LLC 3200 CHERRY CREEK ...'): read the mailing from the property's own house
        # number. A mailing that never shows that number is another address.
        mt = _tokens(mailing)
        k = next((n for n, t in enumerate(mt) if t.isdigit() and str(int(t)) == p[0]), None)
        if k is None:
            return (True, "house number differs") if any(t.isdigit() for t in mt) else (None, "mailing has no number at all")
        m = _parse(" ".join(mt[k:]), cut_city=False)
    if p is None:
        # A situs with a subdivision prefix ('SPRINGSIDE  300 SPRINGSIDE CIR', Anderson) has no
        # leading number: when every word of it is in the mailing it is the same house.
        pt, mt = _tokens(prop_addr), set(_tokens(mailing))
        if len(pt) >= 2 and any(t.isdigit() and int(t) for t in pt) and all(t in mt for t in pt):
            return False, "every word of the situs is in the mailing"
        return None, "property has no real house number"
    if m is None:
        return None, "mailing street line cannot be read"
    pname, mname = p[1], m[1]
    # the mailing has no cut after a suffix-less street, so its name runs on into the city:
    # the property's name must be the START of it
    if mname[:len(pname)] != pname:
        return True, "street name differs"
    extra = mname[len(pname):]
    # Same number and same whole street name with a different suffix ('165 MILFORD CT' against
    # '165 MILFORD DR GREER') is the same house written sloppily (owner decision 2026-12-23):
    # the suffix alone never makes an owner absentee. situs_match.same_street_address stays
    # strict on the suffix, because it CONFIRMS a join; this test only clears a flag.
    if p[2] and extra and m[2]:
        return True, "street name differs"          # 'OAK ST' against 'OAK HILL RD ...'
    if p[2] and extra and not m[2]:
        # The mailing has no suffix at all ('5 MISTY POND DURHAM NC 27713' for '5 MISTY POND CT'):
        # the extra words are the city unless shown otherwise. Same house when the city or zip
        # agrees; with nothing to compare it is unknown, never absentee.
        if zd is False or cd is False:
            return False, "same street line (mailing omits the suffix), city or zip agrees"
        if zd and cd:
            return True, "same street line in another city and zip"
        return None, "mailing omits the street suffix and there is no city or zip to compare"
    if extra and m[2] and not p[2]:
        return None, "property street has no suffix and the mailing street is longer"
    if not extra and not m[3]:
        return False, "same street line, mailing gives no city or zip"
    if zd is False or cd is False:
        return False, "same street line, city or zip agrees"
    if zd is None and cd is None:
        # the property gives neither: not absentee when what follows the street is only a
        # city, state and zip (no second address on the line)
        # A unit number or a malformed zip after the street ('601 CLEVELAND ST 2E GREENVILLE SC
        # 29601', '... FORT MILL SC 298715') does not make it another address.
        return False, "same street line, then only a unit, city, state and zip"
    if zd and cd:
        return True, "same street line in another city and zip"
    # Number and street match exactly; at most ONE of city / zip is present on the property and
    # conflicts, never both (both conflicting returned absentee above). One conflicting place
    # name is a neighbouring postal name for the same house ('5068 FIELDS RD', property city
    # HOLLYWOOD, mailing '... MEGGETT SC 29449'): not absentee.
    return False, "same street line; only one of city or zip to compare, and it differs"


def absentee_decision(prop_addr, mailing, city=None, zip_code=None, state=None) -> Optional[bool]:
    """True / False / None as in the module docstring."""
    return absentee_reason(prop_addr, mailing, city, zip_code, state)[0]


def is_po_box(mailing) -> bool:
    return bool(mailing) and bool(_PO_BOX.search(str(mailing)))
