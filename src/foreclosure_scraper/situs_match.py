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


_HALF = re.compile(r"\b\d+\s*/\s*\d+\b")


def _drop_city(address: str, city: str) -> str:
    """`address` without the known city written right after its street suffix or direction and
    before any comma ('10 OAK ST SHELBY, NC' -> '10 OAK ST, NC'). Never the street's own name."""
    head, sep, rest = address.partition(",")
    words, tail = head.split(), city.upper().split()
    n = len(tail)
    if n and len(words) > n + 2 and [w.upper().strip(".") for w in words[-n:]] == tail:
        before = words[-n - 1].upper().strip(".")
        if _SUFFIX.get(before, before) in _SUFFIXES or before in _DIRECTIONS or before == "BV":
            return " ".join(words[:-n]) + sep + rest
    return address


def exact_house_street(a, b, *, city=None) -> bool:
    """True only when both addresses carry a house number and name the same house on the same
    street (2026-12-28). This is the test every matcher that COPIES data from a record must use:
    a substring or keyword test reads '1 Elm St' inside '11 Elm St'.

    Built on verification.core.address_relation: house number equal, whole street name equal,
    suffix and direction equal or missing on one side, city/state/zip tail and unit dropped.
    A street named for a direction or a type ('6700 South Blvd') has no name words there; it
    matches only when the remaining words are identical on both sides. Anything that cannot be
    compared is False."""
    from .verification.core import address_key, address_relation

    a, b = (str(x or "").replace("'", "") for x in (a, b))
    # "1 ELM ST SHELBY, NC": the state after the comma says the words past the suffix are a city
    a, b = (re.sub(r"^([^,]*),(\s*(?:NC|SC)\b)", r"\1 \2", x, flags=re.I) for x in (a, b))
    if city:
        a, b = (_drop_city(x, str(city).replace("'", "")) for x in (a, b))
    heads = [x.split(",")[0] for x in (a, b)]
    if bool(_HALF.search(heads[0])) != bool(_HALF.search(heads[1])):
        return False
    relation = address_relation(a, b)
    if relation != "unknown":
        return relation == "match"
    na, sa, ta = address_key(a)
    nb, sb, tb = address_key(b)
    return bool(na and na == nb and not sa and not sb and ta and ta == tb)


# ---- route-aware street comparison and key (2026-12-28) --------------------------------

_DIRECTION = {"NORTH": "N", "SOUTH": "S", "EAST": "E", "WEST": "W", "NORTHEAST": "NE",
              "NORTHWEST": "NW", "SOUTHEAST": "SE", "SOUTHWEST": "SW",
              "N": "N", "S": "S", "E": "E", "W": "W", "NE": "NE", "NW": "NW", "SE": "SE", "SW": "SW"}
#: spellings of one word; suffixes plus the name words counties abbreviate
_WORD = {**_SUFFIX, "TERR": "TER", "CR": "CIR", "BV": "BLVD", "EXTN": "EXT", "EXTD": "EXT",
         "MOUNTAIN": "MTN", "MOUNT": "MT", "CREEK": "CRK", "RIDGE": "RDG", "HOLLOW": "HOLW",
         "BRANCH": "BR", "VIEW": "VW", "SPRINGS": "SPGS", "SPRING": "SPG", "VALLEY": "VLY",
         "MEMORIAL": "MEM", "JUNIOR": "JR", "CRESCENT": "CRES", "BEND": "BND", "ROUTE": "RT"}
_ALL_SUFFIXES = _SUFFIXES | {"CRES", "PATH", "BND", "PIKE", "EXT", "HWY"}
_ROUTE_WORDS = frozenset({"HWY", "NC", "SC", "US", "SR", "RT", "STATE"})
_UNIT_WORDS = frozenset({"APT", "UNIT", "STE", "SUITE", "LOT", "BLDG", "TRLR"})


def _parse(address, city=None) -> Optional[dict]:
    """The street line of `address` as number, house letter, half, directions and the other
    words in order (spellings normalised). None when it has no house number. A city is cut
    only when a comma, a state or a zip shows where the street ends, or `city` names it."""
    s = str(address or "").upper().replace("'", "")
    if city:
        s = _drop_city(s, str(city).replace("'", ""))
    head, _, rest = s.partition(",")
    if re.fullmatch(r"\s*\d+[A-Z]?\s*", head) and rest:
        head = f"{head} {rest.split(',')[0]}"
    half = bool(_HALF.search(head))
    head = _HALF.sub(" ", head)
    head = re.sub(r"#.*$", "", head)
    head = re.sub(r"^\s*(\d+)\s*-\s*([A-Z])\b", r"\1\2", head)
    span = re.match(r"^\s*(\d+)\s*-\s*(\d+)\b", head)
    if span:
        head = head[:span.start()] + span.group(1) + head[span.end():]
    words = re.findall(r"[A-Z0-9]+", head)
    if not words:
        return None
    m = re.fullmatch(r"(\d+)([A-Z]?)", words[0])
    if not m or not m.group(1).lstrip("0"):
        return None
    number, letter, words = m.group(1).lstrip("0"), m.group(2), words[1:]
    for i, w in enumerate(words):
        if i > 0 and w in _UNIT_WORDS:
            words = words[:i]
            break
    tail = False
    for i in range(2, len(words)):      # "... RD NE LELAND 28451 COUNTY": the zip ends the street
        # "NC 28170 7118" is a state and a ZIP+4: no road number has five digits. Only the
        # two states' own codes, so "SR 28..." style numbers keep their old reading.
        if re.fullmatch(r"2[789]\d{3}", words[i]) and (
                words[i - 1] not in _ROUTE_WORDS or words[i - 1] in ("NC", "SC")):
            words, tail = words[:i], True
            break
    if words and re.fullmatch(r"\d{5}(\d{4})?", words[-1]) and len(words) > 2:
        words.pop()
        tail = True
        if re.fullmatch(r"\d{5}", words[-1]):
            words.pop()
    if len(words) > 2 and (words[-1] in ("NC", "SC") or (tail and re.fullmatch(r"[A-Z]{2}", words[-1])
                                                        and words[-1] not in _ALL_SUFFIXES)):
        words.pop()
        tail = True
    typed = words
    words = [_WORD.get(w, w) for w in words]
    if len(words) > 1 and words[0] == "ST" and words[1] not in _ALL_SUFFIXES:
        words[0] = "SAINT"
    if tail:
        ends = [i for i, w in enumerate(words) if i > 0 and w in _ALL_SUFFIXES]
        if ends:
            k = ends[-1] + 1
            while k < len(words) and (words[k] in _DIRECTION or words[k].isdigit() or len(words[k]) == 1):
                k += 1
            words = words[:k]
    if not words:
        return None
    return {"number": number, "letter": letter, "half": half, "span": span.group(2) if span else None,
            "all": words, "dirs": frozenset(_DIRECTION[w] for w in words if w in _DIRECTION),
            "words": [w for w in words if w not in _DIRECTION],
            "typed": [t for t, w in zip(typed, words) if w not in _DIRECTION and w != "EXT"]}


def _route(p: dict) -> Optional[tuple]:
    """(route numbers, system US / SR or '', other words) when the street is a numbered road."""
    numbers = tuple(w for w in p["words"] if w.isdigit())
    if not numbers or not _ROUTE_WORDS & set(p["words"]):
        return None
    system = next((w for w in ("US", "SR") if w in p["words"]), "")
    rest = tuple(w for w in p["words"] if w not in _ROUTE_WORDS and not w.isdigit() and w != "RD")
    return numbers, system, rest


def street_key(address) -> Optional[tuple]:
    """(house number with its letter, street) for exact-match joins. The street keeps route
    numbers, directions and 'EXT'; route order and spellings are normalised. None without a
    house number."""
    p = _parse(address)
    if not p:
        return None
    number = p["number"] + p["letter"] + (" 1/2" if p["half"] else "")
    route = _route(p)
    if route:
        numbers, system, rest = route
        words = ([system] if system else []) + ["HWY", *numbers, *rest]
    else:
        words = p["words"]
    return (number, " ".join([*words, *sorted(p["dirs"])]))


def _one_edit(a: str, b: str) -> bool:
    """At most one letter added, dropped, changed or swapped with its neighbour."""
    if len(a) > len(b):
        a, b = b, a
    if len(b) - len(a) > 1:
        return False
    i = 0
    while i < len(a) and a[i] == b[i]:
        i += 1
    if len(a) != len(b):
        return a[i:] == b[i + 1:]
    return a[i + 1:] == b[i + 1:] or (a[i:i + 2] == b[i:i + 2][::-1] and a[i + 2:] == b[i + 2:])


def _abbreviates(a: str, b: str) -> bool:
    """One word as the other writes it: equal, one edit apart, or letters left out ("BPT")."""
    short, long_ = sorted((a, b), key=len)
    if short == long_ or (len(short) >= 4 and _one_edit(short, long_)):
        return True
    if len(short) < 2 or short[0] != long_[0] or short.isdigit():
        return False
    letters = iter(long_)
    return all(c in letters for c in short)


def street_relation(a, b, *, city=None, suffix_is_proof: bool = True) -> str:
    """'same' | 'other' | 'ambiguous', for deciding whether to REMOVE a value: only 'other' is
    proof. 'ambiguous' is a cut-off or differently written street (a missing suffix or second
    word, a one-letter spelling difference, 'EXT' or a house letter on one side)."""
    pa, pb = _parse(a, city), _parse(b, city)
    if not pa or not pb:
        # only a row naming a road alone against a numbered record; a record with no number
        # proves nothing about which house it describes
        return "other" if pb else "ambiguous"
    if pa["number"] != pb["number"]:
        ranged = pa["number"] == pb["span"] or pb["number"] == pa["span"] or any(
            re.search(rf"\b{y['number']}\s+{re.escape(y['all'][0])}\b", str(x).upper())
            for x, y in ((a, pb), (b, pa)))                  # "1:40 PM 12 OAK ST", "14 AND 12 OAK ST"
        return "ambiguous" if ranged else "other"
    if pa["half"] != pb["half"] or (pa["letter"] and pb["letter"] and pa["letter"] != pb["letter"]):
        return "other"
    one_letter = pa["letter"] != pb["letter"]
    joined = ["".join(p["all"]) for p in (pa, pb)]
    if joined[0] == joined[1]:          # "NORTH WOOD DR" is "NORTHWOOD DR"
        return "ambiguous" if one_letter else "same"
    da, db = pa["dirs"], pb["dirs"]
    if da and db and not (da <= db or db <= da):
        return "other"
    ra, rb = _route(pa), _route(pb)
    if ra and rb:
        if not set(ra[0]) & set(rb[0]):
            return "other"
        if ra[0] == rb[0] and (ra[1] == rb[1] or not ra[1] or not rb[1]) and ra[2] == rb[2] and not one_letter:
            return "same"
        return "ambiguous"
    if ra or rb:                        # one road, written by number on one side and name on the other
        return "ambiguous"

    def split(p):
        words = [w for w in p["words"] if w != "EXT"]
        suffix = words.pop() if len(words) > 1 and words[-1] in _ALL_SUFFIXES else None
        typed = p["typed"][:-1] if suffix else p["typed"]
        return "".join(words), suffix, "EXT" in p["words"], "".join(typed)

    (na, sa, xa, ta), (nb, sb, xb, tb) = split(pa), split(pb)
    if na and (na == nb or ta == tb):   # "STONE VIEW" is "STONEVIEW"
        if sa and sb and sa != sb:
            return "other" if suffix_is_proof else "ambiguous"
        return "ambiguous" if one_letter or xa != xb else "same"
    ca, cb = ("".join(p["words"]) for p in (pa, pb))
    typed_on = (not sa and na.startswith(nb)) or (not sb and nb.startswith(na))  # "MAIN SHELBY"
    if not na or not nb or typed_on or ca.startswith(cb) or cb.startswith(ca):
        return "ambiguous"              # cut off: "OAK" / "OAK HILL R" for "OAK HILL RD"
    if re.sub(r"\D", "", na) != re.sub(r"\D", "", nb):
        return "other"
    if min(len(na), len(nb)) >= 5 and _one_edit(na, nb) and (sa == sb or not sa or not sb):
        return "ambiguous"
    xs, ys = ([w for w in p["words"] if w != "EXT"] for p in (pa, pb))
    if len(xs) == len(ys) and (sa == sb or not sa or not sb or not suffix_is_proof):
        pairs = [(x, y) for x, y in zip(xs, ys) if not (x in _ALL_SUFFIXES and y in _ALL_SUFFIXES)]
        if all(_abbreviates(x, y) for x, y in pairs):
            return "ambiguous"
    if not suffix_is_proof and (not sa or not sb or sa == sb):
        few, many = sorted((set(xs) - _ALL_SUFFIXES, set(ys) - _ALL_SUFFIXES), key=len)
        if few and few <= many:         # one word left out, nothing else differs
            return "ambiguous"
    wa, wb = (set(p["words"]) - _ALL_SUFFIXES for p in (pa, pb))
    if wa == wb or (wa ^ wb) <= {"OLD", "NEW", "THE"}:
        return "ambiguous"
    return "other"
