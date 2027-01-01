"""Rebuild the owner mailing lines two NC county layers publish damaged.

  Anson  'STREET" "CITY" "ZIP4 CITY ST ZIP4' (broken quoting, on every parcel)
  Lee    the street type before the name: '467 RD TRIPLE LAKES SANFORD NC 27332'

`repair` returns the line unchanged when it is not damaged, the rebuilt line when it is, and None
when it cannot be rebuilt into a deliverable address (no street number or box, or, for Lee, a city
that cannot be told apart from the street name). A Lee line to another state that cannot be rebuilt
is kept as it is (the owner is still out of state), and so is every Lee line when the city list
cannot be read. Lee's cities are read from PO box rows, where the
city follows the box number: Lee's own cache first, then a few large caches for owners who live
elsewhere.
"""
from __future__ import annotations

import re
import sqlite3
from functools import lru_cache
from typing import Optional

_TYPES = ("RD|DR|ST|LN|AVE|AV|CT|CIR|PKWY|WAY|TR|TRL|BLVD|PL|HWY|LA|PT|RUN|LOOP|PATH|SQ|RDG|TER|CR|CV|"
          "XING|ALY")
_TYPE_SET = frozenset(_TYPES.split("|"))
_DIRS = frozenset({"N", "S", "E", "W", "NE", "NW", "SE", "SW", "NORTH", "SOUTH", "EAST", "WEST", "EXT"})
#: number, optional direction, a street type, the rest, state, optional ZIP. "HWY 87" is not damage.
_TYPE_FIRST = re.compile(r"^(\d\S*)\s+((?:[NSEW]\s+)?)(" + _TYPES + r")\s+(?!\d+(?:\s|$))(.+?)\s+"
                         r"([A-Z]{2})((?:\s+\d{5}(?:-\d{4})?)?)$")
_BOX_ROW = re.compile(r"^PO BOX \S+ ([A-Z .'-]+?) ([A-Z]{2}) (\d{5})(?:-\d{4})?$")
_DELIVERABLE = re.compile(r"\d|\bBOX\b", re.I)


def _county(county) -> str:
    return re.sub(r"\s+county$", "", str(county or "").strip(), flags=re.I).title()


def _unquote(s: str) -> Optional[str]:
    parts = [p.strip(' "') for p in s.split('" "')]
    if len(parts) != 3:
        return None
    line, city, tail = parts
    m = re.match(r"^(?:(\d{5}(?:-\d{4})?)\s+)?.*?\b([A-Za-z]{2})(?:\s+\d{5}(?:-\d{4})?)?$", tail)
    if not (m and city and _DELIVERABLE.search(line)):
        return None
    return " ".join(x for x in (line, city, m.group(2), m.group(1)) if x)


#: large caches whose PO box rows name towns all over the country, consulted after Lee's own
_MORE_CITY_CACHES = ("wake", "mecklenburg", "guilford", "horry")


@lru_cache(maxsize=8)
def _cities_in(path: str, mtime: int) -> dict:
    """{(state, zip) and (state, ""): city names} from the PO box rows of one parcel cache."""
    out: dict = {}
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        for (m,) in con.execute("SELECT owner_mailing FROM parcels WHERE owner_mailing LIKE 'PO BOX %'"):
            hit = _BOX_ROW.match(m)
            if hit:
                city, st, zp = hit.groups()
                out.setdefault((st, zp), set()).add(city)
                out.setdefault((st, ""), set()).add(city)
    finally:
        con.close()
    return out


def _read_cities(stem: str) -> dict:
    from . import parcel_cache as pc
    p = pc.CACHE_DIR / f"{stem}.sqlite"
    try:
        return _cities_in(str(p), p.stat().st_mtime_ns)
    except (OSError, sqlite3.Error):
        return {}


class Cities:
    """Lee's own towns, then the others'. Falsy when Lee's cache gives none."""

    def __init__(self) -> None:
        self.own = _read_cities("lee_nc")
        self.more = [_read_cities(s) for s in _MORE_CITY_CACHES] if self.own else []

    def __bool__(self) -> bool:
        return bool(self.own)

    def sets(self, st: str, zp: str):
        near = self.own.get((st, zp))
        far = set().union(*(m.get((st, zp), ()) for m in self.more))
        yield near
        yield far
        # a North Carolina ZIP no box row names (27332, Sanford): Lee's own towns are safe there
        if st == "NC" and not near and not far:
            yield self.own.get((st, ""))


def lee_cities() -> Cities:
    return Cities()


def _sets(cities, st: str, zp: str):
    """Towns that may end the line. With a ZIP only that ZIP's towns count: a state-wide list
    would read "WEST HENRIETTA" as the town "HENRIETTA"."""
    if isinstance(cities, dict):
        return (cities.get((st, zp)),)
    return cities.sets(st, zp) if zp else (cities.own.get((st, "")),)


def _reorder(s: str, cities) -> Optional[str]:
    m = _TYPE_FIRST.match(s)
    if not m:
        return s
    num, pre, kind, rest, st, zp = m.groups()
    words = rest.split()
    # the usual order with a street name that starts like a type ("ST ANDREWS CHURCH RD")
    if any(w in _TYPE_SET for w in words):
        return s
    for known in _sets(cities, st, zp.strip()[:5]):
        for i in range(1, len(words)):          # longest city first, never the whole rest
            city = " ".join(words[i:])
            if known and city in known:
                name, tail = words[:i], []
                while len(name) > 1 and name[-1] in _DIRS:
                    tail.insert(0, name.pop())
                return " ".join([num, *pre.split(), *name, kind, *tail, city, st]) + zp
    return None


def repair(mailing, county, state, cities=None) -> Optional[str]:
    """See the module text. Anything but an Anson or Lee NC string comes back as it went in."""
    if not isinstance(mailing, str) or str(state or "").upper() != "NC":
        return mailing
    county = _county(county)
    s = " ".join(mailing.split())
    if county == "Anson":
        return _unquote(s) if '"' in s and '" "' in s else mailing
    if county == "Lee":
        m = _TYPE_FIRST.match(s)
        if not m:
            return mailing
        if cities is None:
            cities = lee_cities()
        if not cities:                  # no list to split by: change nothing
            return mailing
        fixed = _reorder(s, cities)
        if fixed is None and m.group(5) != "NC":
            return mailing
        return mailing if fixed == s else fixed
    return mailing
