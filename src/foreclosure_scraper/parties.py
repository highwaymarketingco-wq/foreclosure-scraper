"""Split a stored plaintiff / defendant string into people, and the surplus record (rules 33-35).

Both blocks are INTERNAL (publish_internal.INTERNAL_BLOCKS): a defendant list is a contact list,
not verified owners or heirs (DPA_LEAD_RULES evidence rule 4). Nothing is invented: service method
and date, debt and claim status are written as "not published" when no source gives them, and a
surname the source did not print is not copied onto the second name.
"""
from __future__ import annotations

import html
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
#: an entity with its ";" (numeric ones also without): never the legacy no-";" names, "&NOT..." is a name
_ENTITY_REF = re.compile(r"&(?:#\d+;?|#x[0-9a-f]+;?|[a-z]+\d*;|amp(?![a-z]))", re.I)
_TAGS = re.compile(r"<[^>]*>?")
#: a caption; the "v" is lower case only, "JANE V. ROE" is a middle initial
_CAPTION = re.compile(r"\s+(?:v\.?|[Vv][Ss]\.?|[Vv]ersus)\s+")
#: "interest", cut short by the roll at any letter
_INT = r"int(?:e(?:r(?:e(?:s(?:t)?)?)?)?)?\b"
#: ownership shares and tenancy words. Each ends a name, so it also separates two joined names.
_SHARE = re.compile(r"(?:\(\s*)?(?<![\w.])(?:\d+(?:\.\d+)?\s*%|\d{1,3}\s*/\s*(?:\d{1,3}(?![\d/])\s*%?|(?!\w)))"
                    r"(?:\s*\))?(?:\s*-?\s*" + _INT + r"\.?)?|\((?:\s*\d+\s*)$|\b(?:TIC|JTWROS)\b|"
                    r"\b(?:(?:u/|und(?:ivided)?\s+|marital\s+|remainder\s+)(?:int\w*|in\b)|undivided|\b" + _INT + r")", re.I)
#: everything from here on names the agent, not the party. "%" right after a digit is a share.
_CARE_OF = re.compile(r"(?:(?<![A-Za-z0-9])c\s*[\\/]+\s*[o0]|\bcare\s+of\b|\battn\b|(?<![\d\s])\s*%|(?<!\d)\s%).*$",
                      re.I)
_OTHERS = re.compile(r"\bet\s*\.?\s*al\b\.?|\bETAL\b|\bET\s+UX\b|\bET\s+VIR\b|\bETA$|(?:&\s*)?\bOTHERS\b", re.I)
_KIN = r"(?:heirs?\d*|assigns|assignees|assgns|devisees|legatees|distributees|successors?(?:\s+in\s+interest)?)"
_HEIRS = re.compile(r"(?:\b(?:all\s+)?(?:heirs\s+)?at[\s-]+law\b(?:\s+of\b)?|\ball\s+at\s+law\b)|"
                    r"\(?(?:\b(?:unknown|unk|all\s+lawful|lawful)\s+)?\b(?=heirs|assigns|assignees|assgns|devisees|legatees|successors? in)"
                    + _KIN + r"(?:(?:\s*,\s*|\s+and\s*/\s*or\s+|\s+and\s+|\s*&\s*|\s+or\s+)" + _KIN + r")*"
                    r"(?:\s+of\b)?\)?", re.I)
_SPOUSE = re.compile(r"(?:\bif\s+any\s*,?\s*)?(?:\bany\s+)?(?:\b(?:unknown|unk)\s+)?\bspouse\b(?:\s+of\b)?", re.I)
_BOILER = re.compile(r",?\s*\bif\s+any\b|\bunknown(?:\s+(?:of\b|h\w{0,3}$)|$)|\b(?:a/?k/?a|f/?k/?a|n/?k/?a|d/?b/?a)\s*$|^\s*a/?k/?a\b", re.I)
_CAPACITY = re.compile(r",?\s+(?:as\s+(?:a\s+|an\s+|the\s+)?(?:pr|personal\s+rep\w*|admin\w*|execut\w*|trustee|"
                       r"successor|guardian|heir|co-)\b|heir\s+of\b).*$", re.I)
_ROLE = re.compile(r",?\s*(?<![\w'])(?:chapter\s+\d+\s+trustee|wf|wife|husb|husband|hus|mrs|mr|trustees?|ttee|trus|trs|"
                   r"tr|admr|admin|administrator|administratrix|executor|executrix|exec|guardian|gdn|custodian|"
                   r"personal representative|per rep|pr|decd|deceased|plaintiff|owner)\.?(?![\w'-])(?:\s+of$)?", re.I)
_ESTATE = re.compile(r"(^|\s)(the\s+)?estate(\s+of)?$|^(the\s+)?estate\s+of\s+", re.I)
#: an opening bracket the source never closed ("(ESTATE", "(a/k/a ..."), or an emptied one
_OPEN_PAREN = re.compile(r"\(\s*\)|\([^)]*$")
_TRAILING = re.compile(r",\s*by$|\s+for(?:\s+the)?(?:\s+life)?$|^(?:jr|sr|ii|iii|iv)\.?$", re.I)
#: one heir written into the name; "MINOR" alone is a surname
_ONE_HEIR = re.compile(r"(?:\b(?:minor|sole)\s+)?\bheir\b\s*,?", re.I)
_BRACKETED = re.compile(r"\(\s*((?:minor\s+|sole\s+)?heirs?|(?:life\s+)?estates?)\s*\)", re.I)
_ESTATE_MID = re.compile(r"\bthe\s+es(?:t)?ates?\s+of\b|\bestate\s+of\s+the$", re.I)
_TRADE = {"TIRE", "OIL", "DOOR", "DOORS", "PUB", "DELI", "VAPE", "AUTO", "SERVICE", "SERVICES", "STORE", "SHOP",
          "SALON", "GRILL", "CLEANERS", "CONSTRUCTION", "PLUMBING", "ROOFING", "RESTAURANT", "MARKET"}
_SURVIVOR = re.compile(r"\s+surviv\w*$|\s+survi$", re.I)
_LIFE = re.compile(r"\blife\s+estat\w*|(?<!\w)L\s*/\s*E(?:STATE)?\b", re.I)
_CASE_NO = re.compile(r"#\s*[\w-]+")
_LEADING = re.compile(r"^(?:(?:of|the|any|and\s*/\s*or|and|or)(?![\w'/])[\s,]*)+", re.I)
#: what is left is a piece of a sentence, an address, an occupant or a stand-in, not a person
_NOT_A_PERSON = re.compile(r"\b(?:unknown|unk|occupants?|tenants?|redacted|confidential|be|then|whom|whose|which|"
                           r"pursuant|filing|complaint|deficiency|requested|heretofore|including|their|claiming|"
                           r"children|persons|entities|defendants?|balance|if an)\b|^(?:john|jane) doe$|^(?:none|n/?a|owner|amp)$|"
                           r"\d(?!(?:st|nd|rd|th)\b)", re.I)
_TRUST_TAIL = re.compile(r"\b(?:FAMILY|LIVING|REV|REVOCABLE|IRREVOCABLE)\s+TR\b|\bTRT\b", re.I)
_SPLIT_PEOPLE = re.compile(r"\s+&\s*|\s+and\s+(?!/)|&\s*$", re.I)


def _is_org(name: str) -> bool:
    words = set(re.sub(r"[^A-Z0-9 ]", " ", name.upper().replace(".", "")).split())
    return bool(_TRUST_TAIL.search(name) or "UNITED STATES" in name.upper() or words & (_ENTITY_MARKERS | {
        "COUNTY", "CITY", "TOWN", "STATE", "DEPARTMENT", "SERVICING", "FCU", "NA", "SB", "LIVING", "FARMS",
        "APARTMENTS", "FACILITY", "CENTER", "FINANCE", "CATHEDRAL", "SECRETARY"} | _TRADE))


def _unescape(text: str) -> str:
    def one(m):
        ref = m.group(0)
        return html.unescape(ref if ref.endswith(";") else ref + ";")
    return _ENTITY_REF.sub(one, _ENTITY_REF.sub(one, text))      # twice: "&amp;#39;"


def _clean(piece: str, org: bool) -> tuple[str, dict]:
    flags: dict = {}
    piece = _BRACKETED.sub(r" \1 ", piece)
    for flag, rx in (("others_not_named", _OTHERS), ("heirs_of", _HEIRS), ("life_estate", _LIFE)):
        piece, n = rx.subn(" ", piece)
        if n:
            flags[flag] = True
    if not org:
        piece, n = _ONE_HEIR.subn(" ", piece)
        if n:
            flags["heirs_of"] = True
        piece, n = _ESTATE_MID.subn(" ", piece)
        if n:
            flags["estate_of"] = True
        piece, n = _SPOUSE.subn(" ", piece)
        if n:
            flags["spouse_not_named"] = True
        piece = _BOILER.sub(" ", _CASE_NO.sub(" ", piece))
        for flag, rx in (("capacity_listed", _CAPACITY), ("role_listed", _ROLE)):
            piece, n = rx.subn("", piece.strip(" ,"))
            if n:
                flags[flag] = True
    piece = _OPEN_PAREN.sub(" ", piece)
    name = _SURVIVOR.sub("", " ".join(piece.split()).strip(" ,&()-:/*"))
    name = re.sub(r"\s+,", ",", re.sub(r",(\s*,)+", ",", name))
    if not org:
        name = _LEADING.sub("", name.lstrip(" ,.")).strip(" ,&()-:/*")
        if _ESTATE.search(name):
            flags["estate_of"] = True
            name = _LEADING.sub("", _ESTATE.sub("", name).strip(" ,&()-"))
        if name.upper().endswith(" LIFE") and len(name.split()) > 2:
            flags["life_estate"], name = True, name[:-5]
        name = _TRAILING.sub("", _OPEN_PAREN.sub("", name).strip(" ,&-")).strip(" ,&-")
    return name, flags


def split_names(text: str | None, side: str | None = None) -> list[dict]:
    """[{name, kind, ...flags}] from one stored string. [] when the string is not a party name.
    A "A v. B" caption yields only the asked ``side`` of it, and nothing when no side is asked."""
    s = " ".join(_TAGS.sub("; ", _unescape(str(text or ""))).split()).strip(" ,;-")
    if len(s) < 3 or _JUNK.search(s):
        return []
    sides = _CAPTION.split(s)
    if len(sides) > 1:
        if side not in ("plaintiff", "defendant"):
            return []
        s = sides[0] if side == "plaintiff" else sides[-1]
    out: list[dict] = []
    seen: set[str] = set()
    for chunk in s.split(";"):
        # shares first: the "%" of "50% NAME" is not a care-of sign
        parts = _SHARE.split(chunk)
        for n, part in enumerate(parts):
            part, agent = _CARE_OF.subn("", part)
            part = part.strip(" ,")
            org = _is_org(part)
            for i, piece in enumerate([part] if org else _SPLIT_PEOPLE.split(part)):
                name, flags = _clean(piece, org)
                if n < len(parts) - 1:
                    flags["share_listed"] = True
                if len(name) < 2 or not re.search("[A-Za-z]", name) or (not org and _NOT_A_PERSON.search(name)):
                    if out and flags:
                        out[-1].update(flags)
                    continue
                if name.upper() in seen:
                    out[-1].update(flags)
                    continue
                seen.add(name.upper())
                if (i or n) and not org and "," not in name and len(name.split()) < 2:
                    flags["surname_printed"] = False
                out.append({"name": name, "kind": "organization" if org else "person", **flags})
            if agent:
                break
    return out


def _tokens(name: str | None) -> set[str]:
    return {t for t in re.sub(r"[^A-Z ]", " ", str(name or "").upper()).split() if len(t) > 2}


def parties_block(rec: dict, today: date | None = None) -> dict | None:
    """raw['parties'] for one board record, or None. A row with no suit behind it gets a block only
    when its string names two or more parties (a single roll name is already owner_name)."""
    source = str(rec.get("source") or "")
    if SKIP_SOURCE.search(source):
        return None
    plaintiff = split_names(rec.get("plaintiff"), "plaintiff")
    defendant = split_names(rec.get("defendant"), "defendant")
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
