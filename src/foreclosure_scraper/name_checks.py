"""Second checks for name-only matches (rule 57, owner decision 2026-12-27).

A signal that only a name ties to a property stops counting only after every available second
check has been tried and none passes:

  address      an address the SOURCE record itself publishes (the person's, or the property's) is the
               parcel's site address or the owner's mailing address
  parcel_deed  the source record's own parcel number is this parcel; or a SECOND person the same
               record names (co-debtor, spouse, personal representative, survivor, co-defendant)
               is also on the parcel's owner line or deed chain; or the county's own parcel record
               states the fact
  dob          no owner date of birth is held on any row or parcel record: never available

Pure: held data only, no network. `check()` returns the raw['name_check'] block; the scorer
(distress_score._collect) drops the signals listed in its `not_confirmed`. The block holds check
names and signal names only, never a person's name or address.
"""
from __future__ import annotations

import re
from datetime import date
from typing import Any, Optional
from urllib.parse import unquote_plus

from .name_normalize import is_entity, person_orderings, strong_person_match
from .signal_freshness import owner_names_a_death

VERSION = 1

#: sources whose records name people and no property: any parcel on such a row came from a name
PARTY_ONLY = ("nc_ecourts", "sc_public_index", "newberry_probate", "greenwood_probate",
              "charleston_rod", "nc_cchs_us4_rod", "courtlistener_bankruptcy", "ncnotices",
              "gannett_obituaries")

#: parcel layers whose own record supplies the parcel but whose held blocks do not repeat its id,
#: as (source, raw block, the block's own "source" mark). The name resolver skips any row that
#: already has a parcel or street address, so it never chose these.
PARCEL_LAYERS = (("counties_sc.spartanburg_vacant", "vacant", "spartanburg_city_registry"),)

_NAME_CONF = ("unique_match", "exact", "strong")
_DEATH = ("estate_lead", "probate", "probate_notice", "probate_deed")
_HOUSE = re.compile(r"^\s*(\d*[1-9]\d*)[A-Za-z]?\s+(.+)$")
_SPLIT = re.compile(r"\s*(?:;|&|\band\b|\bvs?\.?\s|\n)\s*", re.I)
_SUFFIX_WORDS = frozenset("RD ROAD ST STREET AVE AVENUE DR DRIVE LN LANE CT COURT CIR CIRCLE HWY "
                          "HIGHWAY BLVD PL PLACE WAY TRL TRAIL PKWY TER TERRACE LOOP RUN".split())
_DIRS = frozenset("N S E W NE NW SE SW NORTH SOUTH EAST WEST".split())


def _d(v) -> dict:
    return v if isinstance(v, dict) else {}


def name_attached(row: dict) -> bool:
    """True when a person's name had a hand in this row's property: a resolver or lis_pendens
    stamp (whatever source keyed the parcel), or a party-only source, which publishes none."""
    raw = _d(row.get("raw"))
    if _d(raw.get("resolved_from_name")).get("confidence") in _NAME_CONF:
        return True
    if _d(raw.get("lis_pendens_resolution")).get("matched_owner"):
        return True
    if name_resolution_chose_parcel(row):
        return True
    if raw.get("parcel_from_address"):
        return False
    return _party_only(row)


def name_resolution_chose_parcel(row: dict) -> bool:
    """True when scripts/resolve_names_from_parcel_cache.py picked this row's property by owner
    name. The resolver only runs on a row with no street address, and only fills an empty
    parcel id, so a parcel id the source's own record prints is the source's, not the name's."""
    raw = _d(row.get("raw"))
    nr = _d(raw.get("name_resolution"))
    if not nr.get("matched_owner"):
        return False
    pid, chosen = _id(row.get("parcel_id")), _id(nr.get("parcel_id"))
    if not (pid == chosen if pid else str(row.get("street_address") or "").strip()):
        return False
    if pid:
        roll = _d(raw.get("qpaybill_roll"))
        if _id(roll.get("identification_no")) == pid and not roll.get("is_account_id_not_parcel"):
            return False
        if "_parcels" in str(row.get("source") or "") or source_number_is_this_parcel(row) \
                or parcel_from_source(row):
            return False
    return True


def _party_only(row: dict) -> bool:
    src = str(row.get("source") or "")
    return any(p in src for p in PARTY_ONLY)


_TAX_TYPES = ("tax_lien", "tax_sale")
_COURT_TYPES = ("lis_pendens", "lien_claim", "foreclosure_sale", "sheriff_sale", "auction", "hoa_sale")


def own_signal(row: dict, signal: str) -> bool:
    """The row's own (base) record states the signal; anything else was merged in from another."""
    raw = _d(row.get("raw"))
    lt = str(row.get("listing_type") or "")
    if signal == lt or (lt == "probate_notice" and signal == "probate"):
        return True
    if signal == "judgment_lien":
        return "judgment_lien" in str(row.get("source") or "")
    if signal in ("court_sale", "upset_bid"):
        return lt in _COURT_TYPES + ("tax_sale",)
    if signal in ("recorded_debt", "tax_lien_chronic"):
        if lt in _TAX_TYPES:
            return _d(raw.get("amount_owed")).get("source") in (None, "tax_owed")
        return lt in _COURT_TYPES
    return False


def parcel_fact(row: dict, signal: str, parcel: Optional[dict]) -> bool:
    """A fact a parcel-keyed record states about this parcel, whoever's name chose it: vacant,
    condemned or code flags, an exemption, a county-verified tax balance, the heir-roll owner of
    record. Never a notice, obituary, judgment, sale or lis pendens."""
    raw = _d(row.get("raw"))
    if signal in ("vacant_lot", "vacant_structure", "code_enforcement", "senior_exemption",
                  "deferral_rollback") or signal.startswith("helene_"):
        return True
    if signal in ("tax_lien", "tax_lien_chronic", "recorded_debt"):
        owed = _d(raw.get("tax_owed"))
        if signal == "recorded_debt" and _d(raw.get("amount_owed")).get("source") not in (None, "tax_owed"):
            return False
        return (owed.get("basis") == "county_site_verified"
                and _id(owed.get("parcel")) == _id(row.get("parcel_id")))
    if signal in ("estate_lead", "probate_deed"):
        return (isinstance(raw.get("heir_estate"), dict)
                or "nc_heir_estate_parcels" in str(row.get("source") or "")
                or any(owner_names_a_death(o) for o in
                       (_d(parcel).get("owner"), _d(raw.get("gis")).get("owner")) if o))
    return False


def parcel_from_source(row: dict) -> bool:
    """The source's own record carries the row's parcel id: its record link, its layer block, or
    it is a row of a parcel layer (PARCEL_LAYERS)."""
    raw = _d(row.get("raw"))
    if str(row.get("parcel_id") or "").strip() and any(
            row.get("source") == src and _d(raw.get(block)).get("source") == mark
            for src, block, mark in PARCEL_LAYERS):
        return True
    ours = _row_parcel_ids(row)
    if not ours:
        return False
    url = unquote_plus(str(row.get("source_url") or ""))
    if any(len(i) >= 6 and re.search(rf"(?:[=/'\"]){re.escape(i)}(?:$|[&/?#'\" ])", url)
           for i in _url_parcel_ids(row)):
        return True
    return bool(source_parcel_numbers(row) & ours)


def has_property(row: dict) -> bool:
    return bool(str(row.get("parcel_id") or "").strip()
                or _HOUSE.match(str(row.get("street_address") or "")))


# ---------------------------------------------------------------- addresses
def _street_words(text: str) -> tuple:
    words = [w for w in re.sub(r"[^A-Z0-9 ]", " ", str(text or "").upper()).split()]
    out = []
    for w in words:
        if w in _DIRS and not out:
            continue
        if w in _SUFFIX_WORDS and out:
            break
        out.append(w)
    return tuple(out[:3])


def address_key(text: Any) -> Optional[tuple]:
    """(house number, street name words) of an address string, or None without a house number."""
    m = _HOUSE.match(str(text or "").split(",")[0])
    if not m:
        return None
    words = _street_words(m.group(2))
    return (m.group(1), words) if words else None


def _same_address(a: tuple, b: tuple) -> bool:
    if a[0] != b[0]:
        return False
    n = min(len(a[1]), len(b[1]))
    return n > 0 and a[1][:n] == b[1][:n]


def _reps(raw: dict) -> list:
    case = _d(raw.get("probate")).get("es_case_number")
    return [_d(r) for r in _d(_d(raw.get("probate_index_reps")).get("cases")).get(case) or []]


_BLOCK_ADDRESS_KEYS = ("mailing", "owner_mailing", "address", "situs", "situs_address",
                       "property_address", "street_address", "street")
_PO_BOX = re.compile(r"^\s*P\.?\s*O\.?\s*BOX\s+(\d+)\b", re.I)
_ZIP = re.compile(r"\b(\d{5})(?:-\d{4})?\s*$")


def _source_blocks(row: dict) -> list[dict]:
    """The raw blocks the source itself wrote (named after it)."""
    raw = _d(row.get("raw"))
    slug = str(row.get("source") or "").split(".")[-1]
    names = {slug, slug.replace("_foreclosures", "_foreclosure"), slug.replace("_parcels", ""),
             slug.replace("_xlsx", ""), slug.replace("_vacant", "_gis")}
    return [_d(raw.get(n)) for n in sorted(names) if _d(raw.get(n))]


def block_addresses(row: dict) -> list[str]:
    """Mailing and site addresses inside the source's own blocks."""
    out = []
    for block in _source_blocks(row):
        for k in _BLOCK_ADDRESS_KEYS:
            v = block.get(k)
            if isinstance(v, dict):
                street = next((v.get(x) for x in ("addr", "addr1", "address", "street", "mailing")
                               if v.get(x)), None)
                if street:
                    zip_ = str(v.get("zip") or "")[:5]
                    out.append(f"{street}, {zip_}" if zip_ else str(street))
            elif isinstance(v, str) and v.strip():
                out.append(v)
    return out


def _po_box(text: str) -> Optional[tuple]:
    """(box number, ZIP): a box number means nothing without its post office."""
    box, z = _PO_BOX.match(text), _ZIP.search(text)
    return (box.group(1), z.group(1)) if box and z else None


def source_addresses(row: dict, signal: str) -> list[str]:
    """Addresses the fact's own record publishes (never a county layer's). A fact looked up by
    name (block match) counts only its own record's address, not the row's."""
    raw = _d(row.get("raw"))
    probate = [_d(raw.get("probate")).get("pr_address")] + [r.get("prAddress") for r in _reps(raw)]
    obituary = [_d(raw.get("obituary")).get("home_address")]
    petition = [_d(raw.get("bankruptcy_petition")).get("street")]
    if _is_block_match(row, signal):
        out = {"divorce": [], "bankruptcy": petition, "probate": probate}.get(signal, obituary)
    else:
        out = obituary + probate if signal in _DEATH else []
        if signal == "bankruptcy":
            out = petition
        if not name_attached(row):
            out.append(row.get("street_address"))
    return [str(x) for x in out if x]


def parcel_addresses(row: dict, parcel: Optional[dict]) -> list[str]:
    """The parcel's site address and the owner's mailing address, from county records."""
    raw = _d(row.get("raw"))
    p = _d(parcel)
    out = [p.get("address"), p.get("situs"), p.get("mailing"), p.get("owner_mailing"),
           _d(raw.get("gis")).get("mailing"), _d(raw.get("gis")).get("situs")]
    om = raw.get("owner_mailing")
    if isinstance(om, dict):
        out += [om.get("mailing"), om.get("address"), om.get("street"), om.get("mailing_address")]
    elif om:
        out.append(om)
    return [str(x) for x in out if x]


def source_text(row: dict) -> str:
    """The words the source published: the description and any stored notice text."""
    raw = _d(row.get("raw"))
    out = [row.get("description")]
    for key in ("public_notice", "column", "court_bid"):
        v = raw.get(key)
        out += [x for x in (v.values() if isinstance(v, dict) else [v]) if isinstance(x, str)]
    return " ".join(str(x) for x in out if x)


def _text_publishes_street(row: dict, parcel: Optional[dict]) -> bool:
    """The source's own words carry the parcel's street (name, with number or ZIP/city)."""
    text = " " + re.sub(r"[^A-Z0-9 ]", " ", source_text(row).upper()) + " "
    text = re.sub(r"\s+", " ", text)
    p = _d(parcel)
    for situs in (p.get("address"), p.get("situs")):
        s = str(situs or "").split(",")[0]
        key = address_key(s)
        if key:
            if f" {key[0]} {' '.join(key[1])} " in text:
                return True
            words = key[1]
        else:
            words = _street_words(s)
        where = [str(row.get(k) or "").upper().strip() for k in ("zip_code", "city")]
        if len(words) >= 2 and f" {' '.join(words)} " in text and any(
                w and f" {w} " in text for w in where):
            return True
    return False


def check_address(row: dict, signal: str, parcel: Optional[dict]) -> str:
    theirs = [k for k in map(address_key, source_addresses(row, signal)) if k]
    ours = [k for k in map(address_key, parcel_addresses(row, parcel)) if k]
    if theirs and ours and any(_same_address(a, b) for a in theirs for b in ours):
        return "pass"
    own = not _is_block_match(row, signal) and own_signal(row, signal)
    if own:
        # the source's own blocks, against county records only: raw['owner_mailing'] can be a
        # copy of the very block being tested
        mine = block_addresses(row)
        county = parcel_addresses(dict(row, raw={"gis": _d(row.get("raw")).get("gis")}), parcel)
        a_keys = [k for k in map(address_key, mine) if k]
        b_keys = [k for k in map(address_key, county) if k]
        if any(_same_address(a, b) for a in a_keys for b in b_keys) \
                or {k for k in map(_po_box, mine) if k} & {k for k in map(_po_box, county) if k}:
            return "pass"
        theirs, ours = theirs + a_keys, ours + b_keys
    if name_attached(row) and own and _text_publishes_street(row, parcel):
        return "pass"
    return "fail" if theirs and ours else "no_data"


# ---------------------------------------------------------------- second person
def _people(*strings) -> list[str]:
    out = []
    for s in strings:
        for part in _SPLIT.split(str(s or "")):
            part = part.strip(" .,")
            if part and not is_entity(part):
                out.append(part)
    return out


def source_people(row: dict, signal: str) -> list[list[str]]:
    """The people each single record names, one list per record. Two names count together only
    when the SAME record names both. A fact looked up by name uses only that fact's record. On a
    name-attached row owner_name may have been rewritten from the county layer, so it is left out
    (the name the match was made on is resolved_from_name.query_name)."""
    raw = _d(row.get("raw"))
    divorce = [_people(_d(c).get("parties")) for c in _d(raw.get("divorce")).get("cases") or []]
    bankruptcy = [_people(_d(raw.get("bankruptcy")).get("case_name"))]
    probate = [_people(_d(raw.get("probate")).get("decedent"),
                       _d(raw.get("probate")).get("personal_representative"),
                       *[r.get("prName") for r in _reps(raw)])]
    obituary = [_people(_d(raw.get("obituary")).get("decedent"),
                        *[_d(s).get("name") for k in ("obituary", "obituary_match")
                          for s in _d(raw.get(k)).get("survivors") or []])]
    if _is_block_match(row, signal):
        return {"divorce": divorce, "bankruptcy": bankruptcy, "probate": probate}.get(signal, obituary)
    rn = _d(raw.get("resolved_from_name"))
    own = [rn.get("query_name"), row.get("defendant"),
           _d(raw.get("lis_pendens_resolution")).get("matched_owner")]
    if not name_attached(row):
        own.append(row.get("owner_name"))
    debtors = [_d(d).get("name") for d in _d(raw.get("nc_ecourts")).get("debtors_raw") or []]
    court = _d(raw.get("court"))
    parties = [_d(court.get("parties")).get("defendant"), *(court.get("co_defendants") or [])]
    groups = [_people(*own, *debtors), _people(*parties)]
    if signal in _DEATH:
        groups += probate + obituary
    return groups


def parcel_people(row: dict, parcel: Optional[dict]) -> list[str]:
    """Owner lines and deed parties of this parcel."""
    raw = _d(row.get("raw"))
    strings = [_d(parcel).get("owner"), _d(raw.get("gis")).get("owner"),
               _d(raw.get("owner_mailing")).get("owner")]
    for t in _d(raw.get("deed_chain")).get("transfers") or []:
        strings += [_d(t).get(k) for k in ("grantor", "grantee", "owner", "buyer", "seller")]
    dl = _d(raw.get("deed_latest"))
    for k in ("grantors", "grantees"):
        strings += list(dl.get(k) or [])
    return [str(s) for s in strings if s]


def _readings(name: str):
    return [p for p in person_orderings(name) if p.given and len(p.given[0]) > 1]


def _same_given(a: str, b: str) -> bool:
    """One first name, however it was typed: equal, a prefix, or one letter apart."""
    if a.startswith(b) or b.startswith(a):
        return True
    n = 0
    for x, y in zip(a, b):
        if x != y:
            break
        n += 1
    return n >= max(3, max(len(a), len(b)) - 2)


def two_people_on_record(people: list[str], records: list[str]) -> bool:
    """Two people with different first names, both named by one record, both on the parcel record.
    One of them is the person the match was made on; the other is the second identifier."""
    on: set[str] = set()
    owner_parts = [part for r in records for part in (_SPLIT.split(r) + [r]) if part.strip()]
    for name in people:
        for i, p in enumerate(_readings(name)):
            if any(strong_person_match(p, part, require_all_given=i > 0) for part in owner_parts):
                if not any(_same_given(p.given[0], g) for g in on):
                    on.add(p.given[0])
                break
    return len(on) >= 2


def check_parcel_deed(row: dict, signal: str, parcel: Optional[dict]) -> str:
    own = not _is_block_match(row, signal) and own_signal(row, signal)
    if own and (source_number_is_this_parcel(row) or source_text_names_parcel(row)
                or (not _party_only(row) and parcel_from_source(row))):
        return "pass"
    groups, records = source_people(row, signal), parcel_people(row, parcel)
    if not records or not any(len(g) > 1 for g in groups):
        own_number = own and source_parcel_numbers(row)
        return "fail" if own_number else "no_data"
    return "pass" if any(two_people_on_record(g, records) for g in groups) else "fail"


# ---------------------------------------------------------------- the source's own parcel number
_SRC_ID_KEYS = frozenset({"parcel", "parcel_raw", "pin", "parcel_id", "parcelid", "tms", "parcel_key",
                          "county_id", "reid"})
_ATTR_ID = re.compile(r"^(parcel_?id|par_?id|parno|alt_?parno|nparno|pin(num)?|pin14|reid|tms|map_?num(ber)?)$",
                      re.I)


def _id(v: Any) -> str:
    return re.sub(r"[^A-Z0-9]", "", str(v or "").upper())


def source_parcel_numbers(row: dict) -> set[str]:
    """Parcel numbers printed by the source's own record (its raw block is named after it)."""
    return {_id(v) for block in _source_blocks(row) for k, v in block.items()
            if k.lower() in _SRC_ID_KEYS and not isinstance(v, bool) and len(_id(v)) >= 4}


def source_number_is_this_parcel(row: dict) -> bool:
    """The source's own parcel number is the parcel id on the row, or one of the other numbers the
    county layer holds for that parcel. No name is involved in that comparison."""
    return bool(source_parcel_numbers(row) & _row_parcel_ids(row))


def _url_parcel_ids(row: dict) -> set[str]:
    """The row's parcel id as a record link may print it."""
    pid = str(row.get("parcel_id") or "").strip()
    cut = pid[:-4] if pid.endswith("-000") else pid
    return {pid, cut, _id(pid), _id(cut)}


def _row_parcel_ids(row: dict) -> set[str]:
    pid = str(row.get("parcel_id") or "").strip()
    if not _id(pid):
        return set()
    ours = {_id(pid), _id(pid[:-4]) if pid.endswith("-000") else _id(pid)}
    ours |= {_id(v) for k, v in _d(_d(row.get("raw")).get("gis_attrs_full")).items() if _ATTR_ID.match(k)}
    return ours - {""}


_BOOK_PAGE = re.compile(r"\bbook\s+([A-Z]?\d+[A-Z]?)\s*(?:,|at)?\s*(?:at\s+)?page\s+(\d+)", re.I)


def source_text_names_parcel(row: dict) -> bool:
    """The source's own words carry this parcel's number, or the book and page of its deed."""
    text = source_text(row)
    pid = _id(row.get("parcel_id"))
    if len(pid) >= 7 and any(_id(t) == pid for t in re.findall(r"[A-Za-z0-9][A-Za-z0-9.\-]{5,}[A-Za-z0-9]", text)):
        return True
    raw = _d(row.get("raw"))
    deeds = {(_id(d.get("book")).lstrip("0"), _id(d.get("page")).lstrip("0"))
             for d in (_d(raw.get("county_deed_ref")), _d(_d(raw.get("gis")).get("last_sale")))
             if d.get("book") and d.get("page")}
    return any((_id(b).lstrip("0"), p.lstrip("0")) in deeds for b, p in _BOOK_PAGE.findall(text))


# ---------------------------------------------------------------- the block
def _is_block_match(row: dict, signal: str) -> bool:
    """The signal is a fact looked up by name and written onto the row (not the row's own record)."""
    raw = _d(row.get("raw"))
    lt = str(row.get("listing_type") or "")
    if signal == "divorce":
        return bool(_d(raw.get("divorce")).get("case_count"))
    if signal == "bankruptcy":
        return lt != "bankruptcy" or name_attached(row)
    if signal == "probate":
        return bool(_d(raw.get("probate")).get("match_confidence"))
    if signal in _DEATH:
        return isinstance(raw.get("obituary"), dict) \
            or _d(raw.get("obituary_match")).get("status") == "attached"
    return False


def check(row: dict, signals: list[str], parcel: Optional[dict] = None,
          today: Optional[date] = None) -> Optional[dict]:
    """The name_check block for a row whose name-based signals are `signals`, or None."""
    if not signals:
        return None
    confirmed: dict[str, str] = {}
    refused: list[str] = []
    tried = {"address": "no_data", "parcel_deed": "no_data", "dob": "no_data"}
    rank = {"no_data": 0, "fail": 1, "pass": 2}
    for sig in sorted(set(signals)):
        if not has_property(row):
            refused.append(sig)
            continue
        if not name_attached(row) and not _is_block_match(row, sig):
            confirmed[sig] = "source_record_names_property"
            continue
        if parcel_fact(row, sig, parcel):
            confirmed[sig] = "parcel_record"
            continue
        results = {"address": check_address(row, sig, parcel),
                   "parcel_deed": check_parcel_deed(row, sig, parcel)}
        for k, v in results.items():
            if rank[v] > rank[tried[k]]:
                tried[k] = v
        passed = [k for k in ("parcel_deed", "address") if results[k] == "pass"]
        if passed:
            confirmed[sig] = passed[0]
        else:
            refused.append(sig)
    out = {"v": VERSION, "as_of": (today or date.today()).isoformat(),
           "parcel_id": str(row.get("parcel_id") or ""), "tried": tried}
    if confirmed:
        out["confirmed"] = confirmed
    if refused:
        out["not_confirmed"] = refused
        if not has_property(row):
            out["why"] = "no parcel or street address to match against"
    return out


def refused_signals(row_raw: dict, parcel_id: Any) -> frozenset:
    """Signals the stored block refused, only while the row still sits on the parcel it was
    checked against."""
    b = row_raw.get("name_check") if isinstance(row_raw, dict) else None
    if not isinstance(b, dict) or str(b.get("parcel_id") or "") != str(parcel_id or ""):
        return frozenset()
    return frozenset(b.get("not_confirmed") or ())
