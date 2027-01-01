"""NC voter-file phone enrichment — the one FREE, ToS-clean personal-phone source.

NCSBE publishes the full voter file as a free bulk download; the `full_phone_number` column
is ~69% populated (live-verified Buncombe 2026-06-29). For NC owner-OCCUPANTS we match the
foreclosure owner (name AND property address) to an ACTIVE voter record -> phone.

CONSERVATIVE BY DESIGN (2026-12-30): a living person; full surname and first name; the voter
lives at the property's house number and street in the same county (ZIP or city agreeing where
both state one) or at the owner's mailing address; the tax mail is not out of state; no
conflicting middle name or suffix, no younger namesake; exactly one such voter; the number is not
blocked. Before this, name plus street matched anywhere in the state. Absentee owners won't match;
they're the direct-mail lane.

COMPLIANCE: every number is tagged source=ncsbe_voter + needs_dnc_scrub=True and is NEVER
call-ready until scrubbed against the National DNC Registry (re-scrub >=31 days), dialed
8am-9pm local, and screened for TCPA wireless rules. This is enrichment only; the outreach
stack gates any dialing. Footprint county files cached under data/ncvoter/.

IDENTITY FRESHNESS (added 2026-10-03): a match here is made against owner_name AT THE TIME
THIS RUNS -- if a LATER enrichment step (e.g. owner_freshness.py's GIS refresh) changes
owner_name afterward, nothing used to notice. Live-checked against the board: 14.5% of
14,630 matches no longer re-derive from the SAME cached voter-file snapshot against the
CURRENT owner_name (e.g. Buncombe parcel 9648-62-3059-C0401 still carries voter "BAKER,
BETTY"'s phone while owner_name has moved on to "MAXWELL, RONALD"). Every match now stamps
`matched_name` ("LAST,FIRST") and is run through enrichment_sc_phone's identity gate --
the SAME gate enrichment_sc_voter_xref.py already uses for its own cross-state lane --
which re-verifies both a new match and any EARLIER run's match against the CURRENT
owner_name on every call. The phone is NEVER cleared (it may still reach that person for a
different property; only a human or a downstream campaign decides whether that is useful) --
a mismatch only sets `do_not_dial` + `identity_check="contradicted"`, exactly the existing
"keep the number, gate its dialability" policy already shipped for the xref lane. See
enrichment_sc_phone.DIRECT_SOURCES for the gate-side half of this.
"""
from __future__ import annotations

import csv
import re
from collections import defaultdict
from pathlib import Path

from .mailing_shape import mailing_of
from .name_normalize import classify_entity_type
from .situs_match import street_key

_DATA = Path(__file__).resolve().parent.parent.parent / "data" / "ncvoter"

# Common nicknames -> canonical first name. Used so "Bob Smith" in the deed
# matches "Robert Smith" in the voter file.
_NICKNAMES = {
    "BOB": "ROBERT", "BOBBY": "ROBERT", "ROB": "ROBERT",
    "BILL": "WILLIAM", "BILLY": "WILLIAM", "WILL": "WILLIAM",
    "JIM": "JAMES", "JIMMY": "JAMES", "JAMIE": "JAMES",
    "TOM": "THOMAS", "TOMMY": "THOMAS",
    "DICK": "RICHARD", "RICK": "RICHARD", "RICKY": "RICHARD",
    "MIKE": "MICHAEL", "MICK": "MICHAEL",
    "DAVE": "DAVID", "DAVEY": "DAVID",
    "CHRIS": "CHRISTOPHER",
    "MATT": "MATTHEW",
    "JOE": "JOSEPH", "JOEY": "JOSEPH",
    "JON": "JONATHAN", "JOHN": "JOHN",
    "PETE": "PETER",
    "STEVE": "STEVEN", "STEPHEN": "STEPHEN",
    "ANDY": "ANDREW", "DREW": "ANDREW",
    "ANTHONY": "ANTHONY", "TONY": "ANTHONY",
    "ED": "EDWARD", "EDDIE": "EDWARD", "TED": "EDWARD",
    "PAT": "PATRICK", "PATSY": "PATRICK",
    "RAY": "RAYMOND",
    "SAM": "SAMUEL", "SAMMY": "SAMUEL",
    "ALEX": "ALEXANDER",
    "BEN": "BENJAMIN",
    "BRAD": "BRADLEY",
    "CHARLIE": "CHARLES", "CHUCK": "CHARLES",
    "FRED": "FREDERICK", "FREDDIE": "FREDERICK",
    "GREG": "GREGORY",
    "HANK": "HENRY",
    "KEN": "KENNETH", "KENNY": "KENNETH",
    "LARRY": "LAWRENCE",
    "LOU": "LOUIS",
    "PHIL": "PHILIP", "PHILLIP": "PHILLIP",
    "RON": "RONALD", "RONNIE": "RONALD",
    "SHELLY": "MICHELLE",
    "SUE": "SUSAN", "SUSIE": "SUSAN",
    "KATE": "KATHERINE", "KATIE": "KATHERINE", "KATHY": "KATHERINE",
    "LIZ": "ELIZABETH", "BETTY": "ELIZABETH", "BETH": "ELIZABETH",
    "MAGGIE": "MARGARET", "PEGGY": "MARGARET",
    "CATHERINE": "CATHERINE", "CATHY": "CATHERINE",
}


def _soundex(s: str) -> str:
    """Standard 4-char Soundex code. Groups similar-sounding consonants so
    'Smith' and 'Smyth' both code to S530."""
    s = re.sub(r"[^A-Z]", "", (s or "").upper())
    if not s:
        return "0000"
    codes = {ord(c): n for c, n in zip("BFPVCGJKQSXZDTLNMR", "1111222222334456")}
    # Keep first letter
    result = s[0]
    prev = codes.get(ord(s[0]), "0")
    for ch in s[1:]:
        code = codes.get(ord(ch), "0")
        if code != "0" and code != prev:
            result += code
        prev = code
    # Pad/truncate to 4 chars
    result = (result + "000")[:4]
    return result


def _canon_first(name: str) -> str:
    """Map nicknames to canonical first name, return uppercased first 3 chars."""
    n = re.sub(r"[^A-Z]", "", (name or "").upper())
    n = _NICKNAMES.get(n, n)
    return n[:3] if n else ""


def _street_key(addr: str | None):
    """('16 CRIS LN') -> ('16', 'CRIS LN'): house number (with its letter) + the WHOLE street,
    keeping route numbers, directions and 'EXT'. It was the first 6 letters of the first word,
    so '12 Oak Hill Rd' took the phone of a voter at '12 Oak Ridge Rd' (2026-12-28)."""
    return street_key(addr)


def _valid_nanp(phone: str) -> bool:
    """A 10-digit voter-file phone that is a real-looking NANP number, not NCSBE's own
    placeholder convention for "no phone on file" (seen live 2026-10-17, column_accuracy's
    column-call-ready-phone-nanp: "(828) 000-0000" / "(999) 999-9999" / an area code or exchange
    starting 0/1, e.g. "(820) 103-8043", "(336) 089-1906" -- 5 call-ready rows carrying one of
    these straight through as the owner's number). Same shape rule column_accuracy.placeholder_
    class's "phone" branch already applies downstream; checked here too so a junk voter-file
    entry is never indexed in the first place, not just caught after publish."""
    return len(phone) == 10 and phone[0] not in "01" and phone[3] not in "01" and len(set(phone)) > 1


def _build_index():
    """Returns (addr_index, name_county_unique, fuzzy_addr, fuzzy_namecty).

    addr_index keys (last,first,house,street)->phone.
    name_county_unique keys (COUNTY,last,first)->phone ONLY when exactly one active voter with
    that name+county has a phone (unambiguous = safe to assign to an absentee owner).
    fuzzy_addr keys (soundex(last),canon_first,house,street)->phone (soundex+nickname fuzzy).
    fuzzy_namecty keys (COUNTY,soundex(last),canon_first)->phone (unambiguous within county)."""
    idx: dict = {}
    nc_phones: dict = {}   # (county,last,first) -> set(phones)
    fz_addr: dict = {}     # (soundex(last),canon_first,house,street) -> set(phones)
    fz_nc: dict = {}      # (county,soundex(last),canon_first) -> set(phones)
    for f in sorted(_DATA.glob("ncvoter*.txt")):
        try:
            fh = open(f, encoding="latin-1")
            r = csv.reader(fh, delimiter="\t")
            next(r)  # header
            for row in r:
                if len(row) < 24 or row[8].strip() != "A":   # active voters only
                    continue
                phone = re.sub(r"\D", "", row[23] or "")
                if not _valid_nanp(phone):
                    continue
                county = row[1].strip().upper()
                last, first = row[4].strip().upper(), row[5].strip().upper()
                if not (last and first):
                    continue
                sk = _street_key(row[12])
                if sk:
                    idx.setdefault((last, first, sk[0], sk[1]), phone)
                nc_phones.setdefault((county, last, first), set()).add(phone)
                # Fuzzy indices: Soundex(last) + canonical first 3 chars
                sx = _soundex(last)
                cf = _canon_first(first)
                if cf and sk:
                    fz_addr.setdefault((sx, cf, sk[0], sk[1]), set()).add(phone)
                fz_nc.setdefault((county, sx, cf), set()).add(phone)
        except Exception:  # noqa: BLE001
            continue
    name_county = {k: next(iter(v)) for k, v in nc_phones.items() if len(v) == 1}
    fz_addr_unique = {k: next(iter(v)) for k, v in fz_addr.items() if len(v) == 1}
    fz_nc_unique = {k: next(iter(v)) for k, v in fz_nc.items() if len(v) == 1}
    return idx, name_county, fz_addr_unique, fz_nc_unique


def _name_candidates(owner: str):
    """Yield (last, first) candidates from a free-form owner_name (handles deed 'LAST FIRST'
    and 'First Last' and 'LAST, FIRST')."""
    o = re.sub(r"[^A-Za-z, ]", " ", owner or "").upper()
    o = re.sub(r"\s+", " ", o).strip()
    if not o:
        return
    if "," in o:
        a, b = o.split(",", 1)
        b = b.strip().split(" ")
        if a.strip() and b and b[0]:
            yield (a.strip(), b[0])
        return
    toks = o.split(" ")
    if len(toks) >= 2:
        yield (toks[0], toks[1])     # LAST FIRST (deed/grantor style)
        yield (toks[-1], toks[0])    # FIRST [MIDDLE] LAST


SUFFIXES = frozenset({"JR", "SR", "II", "III", "IV", "V"})
YOUNGER = SUFFIXES - {"SR"}
_ZIP = re.compile(r"\b(\d{5})(?:-\d{4})?\s*$")
#: do_not_dial_reason prefixes that mean "matched to the wrong person", per row
VOTER_RULE_REASON = "voter_rule_"
IDENTITY_REASONS = (VOTER_RULE_REASON, "sc_xref_identity_")


def zip5(text) -> str:
    m = _ZIP.search(str(text or "").strip())
    return m.group(1) if m else ""


def words(text) -> str:
    return " " + " ".join(re.findall(r"[A-Z0-9]+", str(text or "").upper())) + " "


def why_not_searched(li) -> str:
    from .enrichment_sc_phone import decedent_row   # lazy: circular at import time
    kind = classify_entity_type(li.owner_name)
    if kind == "unknown":
        return "no owner name"
    if kind == "estate" or decedent_row(li):
        return "owner deceased or estate"
    if kind != "individual":
        return "owner is not a person"
    return ""


#: last word of a mailing line that stops at the street: it names no city
_STREET_ENDS = frozenset(
    "RD ROAD ST STREET DR DRIVE LN LANE CT COURT CIR CIRCLE AVE AV AVENUE BLVD HWY HIGHWAY PL PLACE WAY "
    "TRL TRAIL LOOP PKWY TER TERRACE RUN RDG RIDGE CV COVE PT POINT EXT N S E W NE NW SE SW".split())


_US_STATES = frozenset(
    "AL AK AZ AR CA CO CT DE DC FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ NM NY NC "
    "ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY PR VI GU".split())


def _mail_state(om: dict) -> str:
    """The mailing block's state. `mail_state` was cut from the end of the line and is often the
    street ending ("RD", "CT" for Court), so it counts only when it can be nothing but a state, or
    the line carries a ZIP."""
    if str(om.get("state") or "").strip():
        return str(om["state"]).strip().upper()
    s = str(om.get("mail_state") or "").strip().upper()
    if s in _US_STATES and (s not in _STREET_ENDS or zip5(om.get("mailing"))):
        return s
    return ""


def names_a_city(om: dict, text: str) -> bool:
    if str(om.get("city") or "").strip():
        return True
    toks = re.findall(r"[A-Z0-9]+", text.upper())
    while toks and toks[-1] in ("NC", "USA"):
        toks.pop()
    return bool(toks) and not (toks[-1] in _STREET_ENDS or toks[-1].isdigit() or len(toks[-1]) == 1)


def mail_out_of_state(raw: dict) -> bool:
    """The owner's tax mail goes to another state: they are not the person living at the property."""
    from .call_ready import mailing_text
    om, text = mailing_of(raw), mailing_text(raw).upper()
    state = _mail_state(om)
    if state:
        return state not in ("NC", "NORTH CAROLINA")
    z = str(om.get("zip") or "")[:5] or zip5(text)
    if z:
        return z[:2] not in ("27", "28")
    m = re.search(r",\s*([A-Z]{2})\s*$", text)
    return bool(m) and m.group(1) != "NC"


def places(li) -> list:
    """[(kind, street key, county or "", zip, city text)] where the owner could be registered."""
    out = []
    raw = li.raw if isinstance(li.raw, dict) else {}
    if li.street_address and (k := street_key(li.street_address)) and not mail_out_of_state(raw):
        out.append(("property", k, str(li.county or "").strip().upper(),
                    str(li.zip_code or "")[:5] or zip5(li.street_address),
                    words(f"{li.city or ''} {li.street_address}")))
    from .call_ready import mailing_text
    text = mailing_text(raw)
    om = mailing_of(raw)
    state = _mail_state(om)
    if text and state in ("", "NC", "NORTH CAROLINA") and (k := street_key(str(om.get("street") or text))):
        z = str(om.get("zip") or "")[:5] or zip5(text)
        # a line with no ZIP and no city is read as in the row's own county
        county = "" if z or names_a_city(om, text) else str(li.county or "").strip().upper()
        out.append(("mailing", k, county, z, words(text)))
    return out


def names(owner: str) -> set:
    out = set()
    for part in re.split(r"[;&/]|\bAND\b", str(owner or "").upper()):
        out.update((a, b) for a, b in _name_candidates(part) if len(a) > 1 and len(b) > 1)
    return out


def lives_there(voter: dict, place: tuple) -> bool:
    kind, _key, county, z, city_text = place
    same_zip = bool(z and voter["zip"]) and z == voter["zip"]
    same_city = bool(voter["city"].strip()) and voter["city"] in city_text
    if kind == "property":
        if voter["county"] != county:
            return False
        # one county can hold the same street in two towns
        return same_zip or same_city or not (z and voter["zip"])
    if county:                          # a bare street line
        return voter["county"] == county
    # a mailing address names no county: the ZIP, or failing that the city, has to agree
    return same_zip if (z and voter["zip"]) else same_city


def younger_generation(owner: str, voter: dict) -> bool:
    """A JR or a III the owner name does not carry. Checked after the one-voter rule, so a father
    and son at one address stay ambiguous."""
    mine = SUFFIXES & set(re.findall(r"[A-Z]+", str(owner or "").upper()))
    return not mine and voter["suffix"] in YOUNGER


def same_person(owner: str, voter: dict) -> bool:
    """No conflicting suffix, and no middle name or initial that is not the voter's. The middle is
    read from the part of the owner name that carries the voter's first name."""
    text = str(owner or "").upper().replace("'", "")
    toks = re.findall(r"[A-Z]+", text)
    mine = SUFFIXES & set(toks)
    if mine and voter["suffix"] and voter["suffix"] not in mine:
        return False
    mids = re.findall(r"[A-Z]+", voter["middle"].replace("'", ""))
    if not mids:
        return True

    def agrees(t: str) -> bool:
        # the file may hold only an initial, or two middle names
        return (t in mids or t == "".join(mids)
                or any(len(t) == 1 and m.startswith(t) or len(m) == 1 and t.startswith(m) for m in mids))

    last, first = voter["name"].split(",", 1)
    known = SUFFIXES | set(last.split()) | set(first.split()) | {"ETAL", "ET", "AL", "LIFE"}
    for part in re.split(r"[;&/]|\bAND\b", text):
        words_ = re.findall(r"[A-Z]+", part)
        if first not in words_:
            continue
        extra = [t for t in words_ if t not in known]
        if extra and not any(agrees(t) for t in extra):
            return False
    return True


def build_index(voter_dir: Path, wanted: set, phones: set | None = None, holders: dict | None = None) -> dict:
    """{(last, first, house, street): [voter]} for the wanted keys only, voters without a phone
    included so two people of one name at one address are seen. With `phones`, every voter holding
    one of those numbers is also put in holders[number]."""
    idx: dict = defaultdict(list)
    for f in sorted(voter_dir.glob("ncvoter*.txt")):
        with open(f, encoding="latin-1") as fh:
            r = csv.reader(fh, delimiter="\t")
            next(r)
            for row in r:
                if len(row) < 25 or row[8].strip() != "A" or row[24].strip().upper() == "Y":
                    continue
                last, first = row[4].strip().upper(), row[5].strip().upper()
                phone = re.sub(r"\D", "", row[23] or "")
                held = phones is not None and phone in phones
                k = street_key(row[12])
                wants = bool(k) and (last, first, *k) in wanted
                if not (wants or held):
                    continue
                voter = {
                    "ncid": row[3], "county": row[1].strip().upper(), "city": words(row[13]),
                    "zip": row[15].strip()[:5], "middle": row[6].strip().upper(),
                    "suffix": row[7].strip().upper().strip("."),
                    "phone": phone if _valid_nanp(phone) else "", "name": f"{last},{first}", "street": k}
                if wants:
                    idx[(last, first, *k)].append(voter)
                if held:
                    holders.setdefault(phone, []).append(voter)
    return idx


def people_named(owner) -> int:
    parts = re.split(r"[;&/]|\bAND\b", str(owner or "").upper())
    return sum(1 for p in parts if any(len(t) > 1 for t in re.findall(r"[A-Z]+", p)))


def candidates(li, idx: dict) -> tuple[list, str]:
    """([(voter, where matched)], "") or ([], why not). One voter, or, where the owner field names
    two or more people, one voter for each differently named owner, in the field's order."""
    found: dict = {}
    for place in places(li):
        for last, first in names(li.owner_name):
            for v in idx.get((last, first, *place[1]), ()):
                if lives_there(v, place) and same_person(li.owner_name, v):
                    found.setdefault(v["ncid"], (v, place[0]))
    if not found:
        return [], "no voter of that name at the address"
    hits = list(found.values())
    if len(hits) > 1 and (people_named(li.owner_name) < 2 or len({v["name"] for v, _k in hits}) < len(hits)):
        return [], "more than one voter of that name"
    hits = [(v, k) for v, k in hits if not younger_generation(li.owner_name, v)]
    if not hits:
        return [], "the voter is a younger namesake (JR, II, III)"
    owner = str(li.owner_name or "").upper()
    hits.sort(key=lambda h: owner.find(h[0]["name"].split(",", 1)[1]))
    return hits, ""


def identify(li, idx: dict) -> tuple[dict | None, str, str]:
    """(the voter who is this owner, where matched, "") or (None, "", why not)."""
    hits, why = candidates(li, idx)
    return (*hits[0], "") if hits else (None, "", why)


def wanted_keys(rows) -> set:
    return {(last, first, *p[1]) for li in rows for p in places(li) for last, first in names(li.owner_name)}


def choose(li, idx: dict) -> tuple[dict | None, str, str]:
    """candidates(), and the voter has to list a phone."""
    hits, why = candidates(li, idx)
    for v, kind in hits:
        if v["phone"]:
            return v, kind, ""
    return None, "", "voter lists no phone" if hits else why


def phone_block(v: dict, kind: str) -> dict:
    p = v["phone"]
    return {"phone": f"({p[:3]}) {p[3:6]}-{p[6:]}", "source": "ncsbe_voter", "line_type": "unknown",
            "needs_dnc_scrub": True, "match": "name+address", "matched_on": kind, "matched_name": v["name"]}


def blocked_numbers(raw: dict) -> set:
    from .call_ready import DNC_BLOCKED   # lazy: circular at import time
    out = set()
    for e in raw.get("dnc_scrub") or [] if isinstance(raw.get("dnc_scrub"), list) else []:
        if not isinstance(e, dict):
            continue
        # the scrub echoes a row's identity flag as "do_not_dial": that is about the row's person
        if (e.get("dnc_status") == "do_not_dial" and e.get("internal_dnc") is not True
                and str(e.get("block_reason") or "").startswith(IDENTITY_REASONS)):
            continue
        if e.get("dnc_status") in DNC_BLOCKED or e.get("internal_dnc") is True:
            out.add(re.sub(r"\D", "", str(e.get("phone") or ""))[-10:])
    op = raw.get("owner_phone")
    if (isinstance(op, dict) and op.get("do_not_dial")
            and not str(op.get("do_not_dial_reason") or "").startswith(IDENTITY_REASONS)):
        out.add(re.sub(r"\D", "", str(op.get("phone") or ""))[-10:])
    return out - {""}


#: a number listed by voters of this many surnames is not one household's phone (2026-12-31 audit:
#: one "phone" on the board was listed by thousands of voters)
SHARED_NUMBER_SURNAMES = 5
SHARED_REASON = VOTER_RULE_REASON + "shared_number"


def shared_numbers(voter_dir: Path, phones: set) -> set:
    """Those of `phones` (10 digits) that SHARED_NUMBER_SURNAMES or more surnames list."""
    if not phones:
        return set()
    holders: dict = {}
    build_index(voter_dir, set(), phones, holders)
    return {p for p, vs in holders.items()
            if len({v["name"].split(",", 1)[0] for v in vs}) >= SHARED_NUMBER_SURNAMES}


def mark_shared_numbers(listings, voter_dir: Path) -> int:
    """do_not_dial on every voter-file phone that is a shared number. The number is kept."""
    held = {}
    for li in listings:
        op = (li.raw or {}).get("owner_phone") if isinstance(li.raw, dict) else None
        if isinstance(op, dict) and op.get("source") == "ncsbe_voter":
            d = re.sub(r"\D", "", str(op.get("phone") or ""))[-10:]
            if d:
                held.setdefault(d, []).append(op)
    n = 0
    for d in shared_numbers(voter_dir, set(held)):
        for op in held[d]:
            if not op.get("do_not_dial"):
                op["do_not_dial"], op["do_not_dial_reason"] = True, SHARED_REASON
                n += 1
    return n


def internal_dnc(path: Path | None = None) -> set:
    p = path or _DATA.parent / "internal_dnc.csv"
    if not p.exists():
        return set()
    return {d[-10:] for row in csv.reader(open(p)) for c in row if len(d := re.sub(r"\D", "", c)) >= 10}


def enrich_voter_phone(listings) -> dict:
    """Attach a voter's number to NC rows with no phone, under the rules above (identify), then
    run every stored voter phone through the identity gate."""
    listings = list(listings)
    stats = {"nc_targets": 0, "matched_addr": 0, "skipped_decedent": 0, "blocked_number": 0}
    written: list = []   # matched THIS run -- needs its first identity verdict
    earlier: list = []   # matched an EARLIER run -- re-verified every run (owner_name can be
                         # refreshed by a later enrichment step)
    targets: list = []
    blocked = internal_dnc()
    for li in listings:
        raw = li.raw if isinstance(li.raw, dict) else {}
        blocked |= blocked_numbers(raw)
        if li.state != "NC" or not li.owner_name:
            continue
        op = raw.get("owner_phone")
        if op:
            # never clobbers an existing phone, from any source
            if isinstance(op, dict) and op.get("source") == "ncsbe_voter":
                earlier.append(li)
            continue
        why = why_not_searched(li)
        if why:
            stats["skipped_decedent"] += why == "owner deceased or estate"
            continue
        targets.append(li)

    stats["nc_targets"] = len(targets)
    idx = build_index(_DATA, wanted_keys(targets)) if targets else {}
    stats["index_size"] = len(idx)
    for li in targets:
        v, kind, _why = choose(li, idx)
        if v is None:
            continue
        if v["phone"] in blocked:
            stats["blocked_number"] += 1
            continue
        if not isinstance(li.raw, dict):
            li.raw = {}
        li.raw["owner_phone"] = phone_block(v, kind)
        stats["matched_addr"] += 1
        written.append(li)

    stats["matched"] = stats["matched_addr"]

    to_gate = written + earlier
    stats["regated"] = len(earlier)
    if to_gate:
        # Lazy import: enrichment_sc_phone imports _DATA/_street_key FROM this module at
        # its own top level, so importing it back at OUR top level would be circular.
        from .enrichment_sc_phone import flag_unverified_xref_phones
        gate = flag_unverified_xref_phones(to_gate, apply=True)
        for k in ("corroborated", "unverified", "contradicted", "do_not_dial"):
            stats[k] = gate[k]
        stats["shared_number"] = mark_shared_numbers(to_gate, _DATA)
    return stats
