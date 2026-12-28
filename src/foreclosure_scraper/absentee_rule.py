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
from .suffix_state_cities import CITIES

_DIR = {"NORTH": "N", "SOUTH": "S", "EAST": "E", "WEST": "W", "N": "N", "S": "S", "E": "E", "W": "W",
        "NE": "NE", "NW": "NW", "SE": "SE", "SW": "SW"}
_PO_BOX = re.compile(r"\b(?:P\s*\.?\s*O\s*\.?\s*(?:BOX|DRAWER)|POST OFFICE BOX|PMB)\b|^\s*BOX\s+\d", re.I)
_UNIT = re.compile(r"\s(?:#|APT|UNIT|STE|SUITE|LOT|BLDG|TRLR)\b.*$")
_ZIP = re.compile(r"\b(\d{5})(?:-?\d{4})?\b")
# Spellings that differ between a tax roll's situs and its mailing line for the same street.
# Local to this test (it only clears a flag); situs_match confirms joins and stays strict.
_ALIAS = {"LP": "LOOP", "HL": "HILL", "RDG": "RIDGE", "MT": "MOUNT", "HBR": "HARBOR", "HARBOUR": "HARBOR",
          "GLN": "GLEN", "HGTS": "HTS", "TRC": "TRACE", "VW": "VIEW", "HOLW": "HOLLOW",
          # misspelled suffixes seen on tax-roll mailing lines
          "TERR": "TER", "TERACE": "TER", "TRAL": "TRL", "TRIL": "TRL", "TRIAL": "TRL",
          "CIRLCE": "CIR", "CIRLCLE": "CIR", "RDD": "RD", "BLVDD": "BLVD", "LNNN": "LN",
          "RDE": "RD", "RDX": "RD", "CTE": "CT", "DRIVEN": "DR", "WAYN": "WAY"}
# A 7-digit account or parcel number some rolls glue to the end of the situs ('609 HAMPTON ST3023304').
_ACCOUNT_TAIL = re.compile(r"(?<=[A-Za-z])\s*\d{7}\s*$")
_TRUNCATED_LEN = range(13, 17)      # qpaybill and similar rolls cut the situs at about 15 characters


def _tokens(text: str) -> list[str]:
    s = re.sub(r"[.,;]", " ", str(text or "").upper().replace("'", ""))
    s = re.sub(r"(?<=[A-Z])-(?=[A-Z])", " ", s)          # 'HANES-FISHEL', 'TWENTY-SIXTH'
    s = re.sub(r"(?<=\d)-(?=[A-Z]\b)", " ", s)          # '209-A BALLARD' is number 209, unit A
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
    num, rest = str(int(t[0])), _canon(t[1:])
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


def _canon(words: list[str]) -> list[str]:
    out = []
    for i, w in enumerate(words):
        # 'MITCHELL CR' is a circle; 'CR 1234' is a county road
        if w == "CR" and i and not (i + 1 < len(words) and re.fullmatch(r"\d{1,4}", words[i + 1])):
            w = "CIR"
        w = _ALIAS.get(w, w)
        if out and w == "LOOP" and out[-1] == "LOOP":      # 'GRANDVIEW LOOP LP'
            continue
        out.append(_SUFFIX.get(w, w))
    return out


def _house_index(mt: list[str], num: str) -> Optional[int]:
    """Where the property's house number stands in the mailing tokens: alone, first of a
    hyphenated pair ('104-1'), or one of a list of like numbers ('1358-1360')."""
    for k, t in enumerate(mt):
        if t.isdigit():
            if str(int(t)) == num:
                return k
        elif re.fullmatch(r"\d+(?:-\d+)+", t):
            parts = t.split("-")
            if str(int(parts[0])) == num or (len({len(x) for x in parts}) == 1 and num in parts):
                return k
    return None


def _after_spaced_name(prop_addr, suffix: Optional[str], after_number: list[str]) -> Optional[list[str]]:
    """The mailing words after the property's street name when the two spell the same letters
    with different spacing ('F M' / 'FM', 'OAKTRACE' / 'OAK TRACE'). Compared on the words as
    written: _canon rewrites 'TRACE' to 'TRCE', which a joined 'OAKTRACE' never is."""
    line = _UNIT.sub("", " " + _ACCOUNT_TAIL.sub("", str(prop_addr)).upper().split(",")[0])
    name = _tokens(line)[1:]
    if suffix:
        end = next((i for i in range(len(name) - 1, 0, -1) if _canon(name[:i + 1])[-1] == suffix), None)
        if end is None:
            return None
        name = name[:end]
    # all words first ('W D' / 'WD'), then without directionals ('N OAKTRACE' / 'OAK TRACE')
    for drop in (frozenset(), _DIR):
        want = "".join(w for w in name if w not in drop)
        words = [w for w in after_number if w not in drop]
        j = next((n for n in range(1, len(words) + 1) if "".join(words[:n]) == want), None)
        if want and j is not None:
            # canon from the last name word, so a following 'CR' is still read as a circle
            return [w for w in _canon(words[j - 1:])[1:] if w not in _DIR and not (len(w) == 1 and w.isalpha())]
    return None


def _same_street_longer(p, prop_addr, after_number: list[str]) -> Optional[tuple]:
    """The mailing's parse when it holds the WHOLE property street and then more: a second
    suffix ('CHURCH ST' / 'CHURCH ST EXT', 'RIVER CROSSING' / 'RIVER CROSSING RD', 'LIBERTY ST' /
    'LIBERTY ST ST MATTHEWS') or the same letters spaced differently ('PINETREE' / 'PINE TREE')."""
    num, pname, suffix, _ = p
    rest = _after_spaced_name(prop_addr, suffix, after_number)
    if rest is None:
        words = [w for w in _canon(after_number) if w not in _DIR and not (len(w) == 1 and w.isalpha())]
        want = "".join(pname)
        j = next((n for n in range(1, len(words) + 1) if "".join(words[:n]) == want), None)
        if j is None:
            return None
        rest = words[j:]
    if suffix:
        if not rest or rest[0] != suffix:
            return None
        rest = rest[1:]
        if rest and rest[0] in _SUFFIXES:
            if len(rest) > 1 and rest[1] in _SUFFIXES:
                return None
            rest = rest[1:]
        return (num, pname, suffix, rest)
    if rest and rest[0] in _SUFFIXES:
        return (num, pname, rest[0], rest[1:])
    return (num, pname, None, rest) if not rest else None


def _cut_off_situs(prop_addr, num: str, from_number: list[str]) -> Optional[tuple]:
    """The mailing's parse when the situs is a roll's cut-off copy of it: about 15 characters,
    every word equal but the last, and the last the start of the mailing's word
    ('477 MAULDIN MIL' / '477 MAULDIN MILL RD SENECA SC')."""
    s = " ".join(_ACCOUNT_TAIL.sub("", str(prop_addr)).split())
    if len(s) not in _TRUNCATED_LEN:
        return None
    a = [w for w in _tokens(s)[1:] if w not in _DIR]
    b = [w for w in from_number[1:] if w not in _DIR]
    n = len(a)
    if n < 2 or len(b) < n or _canon(a[:-1]) != _canon(b[:n - 1]):
        return None
    # a whole suffix is not a cut word: 'MILLER ST' is not the start of 'MILLER STATION RD'
    if a[-1] in _SUFFIXES or a[-1] in _SUFFIX or a[-1] in _ALIAS:
        return None
    if len(a[-1]) < 2 or not b[n - 1].startswith(a[-1]) or _canon(a)[-1:] == _canon(b[:n])[-1:]:
        return None          # 'ST' / 'STREET' is one word spelled two ways, not a cut
    name = _canon(b[:n])
    return (num, name, None, b[n:])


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


# --- out of state (2026-12-28) ------------------------------------------------------------------
# Some producers took the last two letters of a mailing line as its state: 'RD', 'DR', 'ST', 'LN'
# and 'CT' were stored as mail_state with out_of_state True for owners who live locally.
_US_CODES = _STATES | frozenset("PR VI GU AS MP AA AE AP".split())
# State codes that also end a street line (court, lane, path, way, alley, mount, key) or a name
# (MD, PA, NE), with the zip prefixes of the state. A line ending in one needs a zip of that state.
_SUFFIX_LIKE = {"CT": ("06",), "MD": ("20", "21"), "PA": ("15", "16", "17", "18", "19"),
                "LA": ("70", "71"), "WY": ("82", "83"), "AL": ("35", "36"), "NE": ("68", "69"),
                "KY": ("40", "41", "42"), "MT": ("59",)}
# the code and zip a line ends in; a roll may drop a zip's leading zero or the zip+4 hyphen
_STATE_TAIL = re.compile(r"\b([A-Z]{2})[ ,.]*(\d{4,9}(?:-\d{4})?)?[ .]*$")
_LOCAL_ZIP_TAIL = re.compile(r"[\s,]*\b2[789]\d{3}(?:-?\d{4})?\s*$")     # an NC or SC zip


def _zip5(z) -> str:
    d = str(z or "").strip().split("-")[0]
    if len(d) in (8, 9):
        d = d[:-4]
    return d.zfill(5) if len(d) in (4, 5) and d.isdigit() else ""


def _just_the_street(line: str, streets) -> bool:
    def words(v):
        return _canon(_tokens(v))
    forms = [words(line), words(_LOCAL_ZIP_TAIL.sub("", line))]
    return any(s and words(str(s).split(",")[0]) in forms for s in streets)


# Words that end a street's name. Narrower than _SUFFIXES: HILL, PARK, FIELD or HTS are as often
# part of a name ('AUSTIN FIELD CT').
_STRONG_SUFFIX = frozenset("ST STREET RD ROAD DR DRIVE AVE AV AVENUE LN LANE BLVD BOULEVARD CT COURT CIR CIRCLE PL PLACE "
                           "TER TERR TERRACE TR TRL TRAIL WAY HWY HIGHWAY PIKE PKWY PKY PARKWAY".split())
# what may stand between the suffix and the city: a unit, a building, a directional
_UNIT_WORDS = frozenset("APT UNIT STE SUITE LOT BLDG TRLR FL FLOOR REAR FRONT NE NW SE SW".split())


def _city_ending(line: str, code: str) -> bool:
    """Does the line end '<street name> <suffix> [unit] <city of `code`> <code>', or
    'BOX <n> <city> <code>'? '307 NEW HAVEN CT' is a court named New Haven: no suffix before it."""
    words = re.sub(r"[^A-Z0-9]+", " ", line).split()
    while words and words[-1].isdigit():                      # a '00000' or a zip tail
        words.pop()
    if not words or words.pop() != code:
        return False
    for n in (1, 2, 3):
        if len(words) <= n or " ".join(words[-n:]) not in CITIES.get(code, ()):
            continue
        head = words[:-n]
        if len(head) > 1 and head[-2] == "BOX" and head[-1].isdigit():
            return True
        i = len(head) - 1
        while i >= 0 and (head[i] in _UNIT_WORDS or len(head[i]) == 1 or any(c.isdigit() for c in head[i])):
            i -= 1
        if i >= 2 and head[i] in _STRONG_SUFFIX:          # a number and a name before it
            return True
    return False


def other_state_code(om, prop_state, *streets) -> Optional[str]:
    """The other state this owner_mailing block shows the owner mails to, or None.

    The code (mail_state, else the block's state field, else the end of the mailing line) must be
    a real US state or territory other than the property's, and the mailing line must not be just
    one of the property `streets`. A code in _SUFFIX_LIKE that the line ends in also needs a zip
    of that state, or the block's separate `state` field saying the same, or, with no zip at all,
    a street suffix followed by a city of that state (_city_ending)."""
    if not isinstance(om, dict):
        return None
    home = str(prop_state or "").strip().upper()[:2]
    line = str(usable_mailing_line(om) or om.get("mailing") or "").upper().strip()
    field = str(om.get("state") or "").strip().upper()
    code = next((c for c in (str(om.get("mail_state") or "").strip().upper(), field, mail_state_of(line))
                 if c in _US_CODES), None)
    if not home or not code or code == home or _just_the_street(line, streets):
        return None
    if code in _SUFFIX_LIKE and field != code:
        m = _STATE_TAIL.search(line)
        # a line that does not end in the code got it from a state column, not from the line
        if m and m.group(1) == code:
            zips = [z for z in map(_zip5, (m.group(2), om.get("zip"), om.get("mail_zip"))) if z.strip("0")]
            # a zip of another state outweighs the city
            if not (any(z.startswith(_SUFFIX_LIKE[code]) for z in zips) if zips else _city_ending(line, code)):
                return None
    return code


def out_of_state_owner(om, prop_state, *streets) -> bool:
    """A stored out_of_state flag, kept only when other_state_code() backs it. It only clears a
    flag: it never sets one, and the stored block is not changed."""
    return bool(isinstance(om, dict) and om.get("out_of_state")
                and other_state_code(om, prop_state, *streets))


def line_state(mailing, prop_state=None, street=None) -> Optional[str]:
    """For producers that have only the mailing line: the state it ends in, under the same rules;
    the property's own state is returned as read."""
    st = mail_state_of(mailing)
    if st is None or st == str(prop_state or "").upper()[:2]:
        return st
    return other_state_code({"mailing": mailing, "mail_state": st}, prop_state or "??", street)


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
    pz = _ZIP.search(str(zip_code or ""))
    if pz and str(state or "").upper()[:2] in ("NC", "SC") and pz.group(1)[:2] not in ("27", "28", "29"):
        city, zip_code = None, None     # a zip outside the property's state is someone's mailing zip
    zd, cd = _zip_and_city_differ(mailing, city, zip_code)
    p = _parse(_ACCOUNT_TAIL.sub("", str(prop_addr)), cut_city=True)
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
        k = _house_index(mt, p[0])
        if k is None:
            return (True, "house number differs") if any(t.isdigit() for t in mt) else (None, "mailing has no number at all")
        from_number = [p[0]] + mt[k + 1:]
        m = _parse(" ".join(from_number), cut_city=False)
        cut = _cut_off_situs(prop_addr, p[0], from_number)
        if cut is not None:
            p, m = (p[0], cut[1], None, []), cut
        elif m is None or m[1][:len(p[1])] != p[1] or (p[2] and m[1] != p[1]):
            m = _same_street_longer(p, prop_addr, from_number[1:]) or m
            if m is not None and "".join(m[1]) == "".join(p[1]):
                p = (p[0], m[1], p[2], p[3])
    if p is None:
        # A situs with a subdivision prefix ('SPRINGSIDE  300 SPRINGSIDE CIR', Anderson) has no
        # leading number: when every word of it is in the mailing it is the same house.
        pt, mt = _tokens(prop_addr), set(_tokens(mailing))
        if len(pt) >= 2 and any(t.isdigit() and int(t) for t in pt) and all(t in mt for t in pt):
            return False, "every word of the situs is in the mailing"
        return None, "property has no real house number"
    if m is None:
        return None, "mailing street line cannot be read"
    # 'RDG' written after the whole street name is a suffix that differs ('102 SALUDA RD' /
    # '102 SALUDA RDG GREENVILLE'), and a suffix alone never makes an owner absentee. 'RDG RD'
    # parses with RD as its suffix and does not come here.
    n = len(p[1])
    if p[2] and not m[2] and m[1][:n] == p[1] and m[1][n:n + 1] == ["RIDGE"] and "RDG" in _tokens(mailing):
        m = (m[0], p[1], "RDG", m[1][n + 1:] + m[3])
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
