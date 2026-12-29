"""Split a stored plaintiff / defendant string into people, and the surplus record (rules 33-35).

Both blocks are INTERNAL (publish_internal.INTERNAL_BLOCKS): a defendant list is a contact list,
not verified owners or heirs (DPA_LEAD_RULES evidence rule 4). Nothing is invented: service method
and date, debt and claim status are written as "not published" when no source gives them, and a
surname the source did not print is not copied onto the second name.
"""
from __future__ import annotations

import re
from datetime import date

from .name_normalize import _ENTITY_MARKERS

NOT_PUBLISHED = "not published"
NAMED_BY_PLAINTIFF = "named by plaintiff"
AS_LISTED = "name as listed by source"
JOINED_NOTE = "possibly wrongly joined"

#: sources whose defendant column is not a party name (user logins, inmates, decedent notices, permits)
SKIP_SOURCE = re.compile(r"liensnc|jail|obituar|funeral|echovita|permits|code_(violation|enforcement)|nc_heir_notices")
#: sources that are a suit or a sale notice: their names were put there by a plaintiff
SUIT_SOURCE = re.compile(r"ecourts|public_index|lis_pendens|foreclosure|_mie|master_in_equity|substitute_trustee|"
                         r"upset_bid|law_firms|courtlistener|bankruptcy|nod_discovery|county_rosters|lis_pendens")

_JUNK = re.compile(r"successful bidder|case no\b|@|https?:|^each\b|^unknown$|^n/?a$", re.I)
_OTHERS = re.compile(r"\bet\s*\.?\s*al\b\.?|\bETAL\b|\bET\s+UX\b|\bET\s+VIR\b|\bETA$", re.I)
_HEIRS = re.compile(r"\(?\bheirs\b(\s+of)?\)?|\bunknown heirs\b", re.I)
_ESTATE = re.compile(r"(^|\s)(the\s+)?estate(\s+of)?$|^(the\s+)?estate\s+of\s+", re.I)
_SURVIVOR = re.compile(r"\s+surviv\w*$|\s+survi$", re.I)
_LIFE = re.compile(r"\blife\s+estat\w*", re.I)
_CARE_OF = re.compile(r"(^|\s)(c\s*/\s*o|%)\s", re.I)
_SPLIT_PEOPLE = re.compile(r"\s+&\s*|\s+and\s+|&\s*$", re.I)


def _is_org(name: str) -> bool:
    words = set(re.sub(r"[^A-Z0-9 ]", " ", name.upper().replace(".", "")).split())
    return bool(words & (_ENTITY_MARKERS | {"COUNTY", "CITY", "TOWN", "STATE", "DEPARTMENT", "SERVICING",
                                            "FCU", "NA", "SB", "LIVING", "FARMS"}))


def split_names(text: str | None) -> list[dict]:
    """[{name, kind, ...flags}] from one stored string. [] when the string is not a party name."""
    s = " ".join(str(text or "").split()).strip(" ,;-")
    if len(s) < 3 or _JUNK.search(s):
        return []
    s = _CARE_OF.split(s)[0].strip(" ,;")          # the care-of agent is not a party
    out: list[dict] = []
    seen: set[str] = set()
    for chunk in s.split(";"):
        chunk = chunk.strip(" ,")
        if not chunk:
            continue
        org = _is_org(chunk)
        for i, piece in enumerate([chunk] if org else _SPLIT_PEOPLE.split(chunk)):
            flags = {}
            if _OTHERS.search(piece):
                flags["others_not_named"] = True
            if _HEIRS.search(piece):
                flags["heirs_of"] = True
            if _LIFE.search(piece):
                flags["life_estate"] = True
            name = _SURVIVOR.sub("", _LIFE.sub("", _HEIRS.sub("", _OTHERS.sub("", piece))).strip(" ,&()-"))
            if not org and _ESTATE.search(name):
                flags["estate_of"] = True
                name = _ESTATE.sub("", name).strip(" ,&()-")
            if len(name) < 2 or name.upper() in seen:
                if out and flags:
                    out[-1].update(flags)
                continue
            seen.add(name.upper())
            if i and not org and "," not in name and len(name.split()) < 2:
                flags["surname_printed"] = False
            out.append({"name": name, "kind": "organization" if org else "person", **flags})
    return out


def _tokens(name: str | None) -> set[str]:
    return {t for t in re.sub(r"[^A-Z ]", " ", str(name or "").upper()).split() if len(t) > 2}


def parties_block(rec: dict, today: date | None = None) -> dict | None:
    """raw['parties'] for one board record, or None. A row with no suit behind it gets a block only
    when its string names two or more parties (a single roll name is already owner_name)."""
    source = str(rec.get("source") or "")
    if SKIP_SOURCE.search(source):
        return None
    plaintiff = split_names(rec.get("plaintiff"))
    defendant = split_names(rec.get("defendant"))
    suit = bool(plaintiff) or bool(SUIT_SOURCE.search(source))
    if not defendant and not plaintiff:
        return None
    if not suit and len(defendant) < 2:
        return None
    owner = _tokens(rec.get("owner_name"))
    for p in defendant:
        if suit:
            p["note"] = JOINED_NOTE
            p["service_method"] = p["service_date"] = NOT_PUBLISHED
        p["owner_of_record_match"] = ("no owner name held" if not owner
                                      else "shares a name" if owner & _tokens(p["name"]) else "differs")
    return {"basis": NAMED_BY_PLAINTIFF if suit else AS_LISTED, "source": source,
            "plaintiff": plaintiff, "defendant": defendant, "as_of": (today or date.today()).isoformat()}


def surplus_block(rec: dict, today: date | None = None) -> dict | None:
    """raw['surplus'] for a row where a sale left money over (F5). Internal fact only, never a fee
    workflow and never seller-facing."""
    raw = rec.get("raw") if isinstance(rec.get("raw"), dict) else {}
    over = raw.get("tax_sale_overage") if isinstance(raw.get("tax_sale_overage"), dict) else {}
    stage = raw.get("foreclosure_stage") if isinstance(raw.get("foreclosure_stage"), dict) else {}
    if not (over or rec.get("listing_type") == "tax_sale_overage" or stage.get("stage") == "surplus_after_sale"):
        return None
    county = str(rec.get("county") or "").strip() or "unknown county"
    return {
        "computed_surplus": over.get("amount") if over.get("amount") is not None else NOT_PUBLISHED,
        "sale_date": over.get("tax_sale_date") or rec.get("sale_date") or NOT_PUBLISHED,
        "debt": NOT_PUBLISHED, "sale_price": NOT_PUBLISHED,
        "held_by": f"not stated by source; list published for {county} {rec.get('state') or ''}".strip(),
        "claim_filed": NOT_PUBLISHED, "claim_deadline": "unknown",
        "source": rec.get("source"), "as_of": (today or date.today()).isoformat(),
    }
