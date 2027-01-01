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
#: a piece that ends on a care-of sign: the next ";" piece is the agent
_CARE_OF_END = re.compile(r"(?:(?<![A-Za-z0-9])c\s*[\\/]+\s*[o0]?|\bcare\s+of|\battn)[\s,.:&]*$", re.I)
#: written before the share split, which would otherwise cut "successors in interest" in half
_SUCCESSORS = re.compile(r"\bsuccessors?(?:\s+and\s*/\s*or\s+assigns)?\s+in\s+(?:title\s+(?:and|or)\s+)?interest\b", re.I)
#: boilerplate about anyone holding a claim on the parcel; it runs to the end of the piece
_CLAIMANTS = re.compile(r"\b(?:any\s+)?legal\s+(?:or|and)\s+equitable\b.*$", re.I)
_SHARE = re.compile(r"(?:\(\s*)?(?<![\w.])(?:\d+(?:\.\d+)?\s*%|\d{1,3}\s*/\s*(?:\d{1,3}(?![\d/])\s*%?|(?!\w)))"
                    r"(?:\s*\))?(?:\s*-?\s*" + _INT + r"\.?)?|\((?:\s*\d+\s*)$|\b(?:TIC|JTWROS)\b|"
                    r"\bJT\s+TEN\b(?:\s+W\s*/\s*RT?\b(?:\s+OF\b(?:\s+SURV\w*)?)?)?|"
                    r"\b(?:(?:u/|und(?:ivided)?\s+|marital\s+|remainder\s+)(?:int\w*|in\b)|undivided|\b" + _INT + r")", re.I)
#: everything from here on names the agent, not the party. "%" right after a digit is a share.
_CARE_OF = re.compile(r"(?:(?<![A-Za-z0-9])c\s*[\\/]+\s*(?:[o0]|$)|\bcare\s+of\b|\battn\b|(?<![\d\s])\s*%|(?<!\d)\s%).*$",
                      re.I)
_OTHERS = re.compile(r"\bet\s*\.?\s*als?\b\.?|\bETALS?\b|\bET\s*UX\b|\bET\s*VIR\b|\bETA$|(?:&\s*)?\bOTHERS\b|"
                     r"&\s*OTHER\b", re.I)
_KIN = r"(?:heirs?\d*|heris|assigns|assignees|assgns|devisees|deivsees|legatees|distributees|successors?(?:\s+in\s+interest)?)"
_HEIRS = re.compile(r"(?:\b(?:all\s+)?(?:heirs\s+)?at[\s-]+law\b(?:\s+of\b)?|\ball\s+at\s+law\b)|"
                    r"\(?(?:\b(?:unknown|unk|all\s+lawful|lawful)\s+)?\b(?=heirs|heris|assigns|assignees|assgns|devisees|deivsees|"
                    r"legatees|successors? in)"
                    + _KIN + r"(?:(?:\s*,\s*|\s+and\s*/\s*or\s+|\s+and\s+|\s*&\s*|\s+or\s+)" + _KIN + r")*"
                    r"(?:\s+of\b)?\)?", re.I)
_SPOUSE = re.compile(r"(?:\bif\s+any\s*,?\s*)?(?:\bany\s+)?(?:\b(?:unknown|unk)\s+)?\bspouse\b"
                     r"(?:\s*,?\s*\bif\s+any\b\s*,?)?(?:\s+(?:of|og)\b(?:\s+any\b)?)?", re.I)
_BOILER = re.compile(r",?\s*\bif\s+any\b|\bunknown(?:\s+(?:of\b|h\w{0,3}$)|$)|\b(?:a/?k/?a|f/?k/?a|n/?k/?a|d/?b/?a)\s*$|^\s*a/?k/?a\b", re.I)
#: "executor of the estate of X": the rest of the piece is about X, not part of this name
_OFFICE_OF = re.compile(r"[,\s]+(?:personal\s+rep\w*|per\s+rep|administrat\w+|admr|execut\w+|exrx?|guardian|trustee)"
                        r"(?:\s+(?:cta|dbn))?\s+(?:of|for)\s+\S.*$", re.I)
#: a piece that is only a capacity clause ("... and as guardian of X")
_AS_CLAUSE = re.compile(r"^\s*as\s+(?:of|for|a|an|the|pr|poa|personal|admin\w*|execut\w*|trustee|guardian|natural|"
                        r"successor|heir|next|co-)\b.*$", re.I)
_INDIVIDUALLY = re.compile(r",?\s*\bindividually\b(?:\s*,)?", re.I)
_OWN_CAPACITY = re.compile(r",?\s+(?:solely\b|in\s+(?:his|her|its|their)\b.*\bcapacity\b).*$", re.I)
_CAPACITY = re.compile(r",?\s+(?:as\s+(?:a\s+|an\s+|the\s+)?(?:pr|personal\s+rep\w*|admin\w*|execut\w*|trustee|"
                       r"successor|guardian|heir|co-)\b|heir\s+of\b).*$", re.I)
_ROLE = re.compile(r",?\s*(?<![\w'])(?:co-\s*)?(?:chapter\s+\d+\s+trustee|wf|wife|husb|husband|hus|mrs|mr|trustees?|ttee|trus|trs|"
                   r"tr|admr|adm|admx|admin|administrator|administratrix|executor|executors|executrix|exec|exr|exrx|poa|agent|agt|"
                   r"guardian|gdn|custodian|"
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
#: life estate, life tenant and remainder words; "LE" alone is a surname, so only bracketed or "L/E"
_LIFE = re.compile(r"(?:\bDET\.?\s+)?\b(?:life|lf)\b[\s/-]*(?:es\w*|ets\w*|e|ten(?:ant)?s?)\b|(?<!\w)L\s*/\s*E(?:STATE)?\b|"
                   r"\b(?:remainders?(?:\s*m[ae]n)?|rmdr?)\b|\(\s*(?:LE|LT|LF)\s*\)|/\s*LT\b|'LT'|\(LT\b|"
                   r"(?<=\s)(?:life|lf)\s*$|^\s*(?:life|lf)(?=\s|$)", re.I)
_CASE_NO = re.compile(r"#\s*[\w-]+")
_LEADING = re.compile(r"^(?:(?:of|the|any|re|and\s*/\s*or|and|or)(?![\w'/])[\s,]*)+", re.I)
#: a joiner left hanging at the end, or a name that is nothing but one of these
_DANGLING = re.compile(r"(?:[\s,&]+(?:and|or|et|sp|of|of\s+the|and\s*/\s*or))+$", re.I)
_STUB = re.compile(r"^(?:and|et|e\s*t|sp|lf|le|det\.?|all|thereof|[\W_]*)$", re.I)
#: "JONES ESTATE OF PAT" is one person written around the word
_SURNAME_ESTATE_OF = re.compile(r"^([A-Za-z'-]+,?)\s+est(?:ate)?\.?\s+of\s+(?=\w)", re.I)
_LEADING_ESTATE = re.compile(r"^(?:est\.?\s+of|estate)\s+(?=\w)", re.I)
#: left in a person name, these say the source may hold two people or more than a name
_DOUBT = re.compile(r"\b(?:estate|est|of|and|or|life)\b|&|\band\s*/|(?:\S+\s+){6}\S", re.I)
#: words that make an "A & B" string one business, none of them a likely surname
_BIZ = _TRADE | {
    "AC", "ASSOCIATES", "AUTOMOTIVE", "BAIT", "BAR", "BEAUTY", "BOARDING", "BRAIDING", "BRICKWOR", "BRICKWORK",
    "BUILDING", "CARE", "CHEESE", "CONDITIONING", "CONSIGNMENTS", "CONSULTING", "LIGHTING", "SALES", "SVC", "CHEMICALS", "CLEANING", "CLEARING", "CLUB", "CONCRETE", "COOLING", "CUISINE", "CURBING",
    "DESIGN", "DESIGNS", "DEVELOPMENT", "DISTRIBUTION", "ELECTRIC", "EQUIPMENT", "FLOORING", "FURNITURE",
    "GRADING", "GRAPHICS", "GRAVEL", "GROCERY", "HARDWARE", "HAULING", "HEATING", "HOME", "HOUSING", "HVAC",
    "IMPROVEMENT", "IMPROVEMENTS", "INSURANCE", "INVESTMEN", "LANDSCAPING", "LOUNGE", "LUMBER", "MASONRY",
    "MORTGAGES", "MOTORSPORTS", "MOVING", "ORGANIZING", "PAINT", "PAINTING", "PALLIATIVE", "PASTA", "PIZZA",
    "PRODUCTS", "RECOVERY", "REMODELING", "REMOLDELING", "RENTAL", "REPAIR", "REPAR", "RESORT", "RESTORATION",
    "RIGGING", "SEAFOOD", "SECURITY", "SEPTIC", "SIGNS", "SOLUTIONS", "SONS", "SPA", "STORAGE", "STYLIST",
    "SUPPLY", "TACKLE", "TELEPHONE", "TILE", "TOBACCO", "TOWING", "TRANSPORT", "TRUCKING", "TURF", "VIDEO",
    "WEAVING", "WIRING",
    "BEDS", "BRAKES", "BUILDERS", "CAFE", "CAFES", "CATERING", "CHAIR", "COFFEE", "CONSTR", "CORDAGE", "EDUCATION",
    "KENNEL", "KINDERGARTEN", "LIQUORS", "MASSAGE", "MGMT", "MORTAGES", "MORTGAGE", "NEWBORNS", "NURSERY", "PLANT",
    "REALTY", "RESCUE", "RESIDENCE", "SCREEN", "STATION", "TAP", "TEA", "TOURS", "TRAILER", "TRUCK", "WELLNESS",
    "WINGS"}
_ASSOCIATION_POA = re.compile(r"\b(?:HILLS|LAKE|CREEK|ESTATES|VILLAGE|RIDGE|FOREST|FARM|PARK|SHORES)\b.*\bPOA\b|\bHOA\b", re.I)
#: what is left is a piece of a sentence, an address, an occupant or a stand-in, not a person
_NOT_A_PERSON = re.compile(r"\b(?:unknown|unk|occupants?|tenants?|redacted|confidential|be|then|whom|whose|which|"
                           r"pursuant|filing|complaint|deficiency|requested|heretofore|including|their|claiming|"
                           r"children|persons|entities|defendants?|balance|if an|applied first|for any reason|thereof|"
                           r"legal or equitable|in the court|court in|notice of|undersigned|real propert\w*)\b|^through\b|^(?:john|jane) doe$|"
                           r"^(?:none|n/?a|owner|amp)$|\d(?!(?:st|nd|rd|th)\b)", re.I)
#: a single word typed in lower case is a login, not a name
_LOGIN = re.compile(r"^[a-z_.]+$")
_TRUST_TAIL = re.compile(r"\b(?:FAMILY|LIVING|REV|REVOCABLE|IRREVOCABLE)\s+TR\b|\bTRT\b", re.I)
_SPLIT_PEOPLE = re.compile(r"\s+&\s*|\s+and\s+(?!/)|&\s*$", re.I)


def _is_org(name: str) -> bool:
    # "CO-ADMIN" is an office, not a company
    plain = re.sub(r"\bCO-\s*(?=ADM|TRUSTEE|EXEC|EXR|GUARD|PR\b|PERSONAL)", "", name.upper())
    words = set(re.sub(r"[^A-Z0-9 ]", " ", plain.replace(".", "")).split())
    return bool(_TRUST_TAIL.search(name) or _ASSOCIATION_POA.search(name) or "UNITED STATES" in name.upper() or words & (_ENTITY_MARKERS | {
        "COUNTY", "CITY", "TOWN", "STATE", "DEPARTMENT", "SERVICING", "FCU", "NA", "SB", "LIVING", "FARMS",
        "APARTMENTS", "FACILITY", "CENTER", "FINANCE", "CATHEDRAL", "SECRETARY"} | _TRADE))


def _trade_split(part: str) -> bool:
    """True when "&"/"and" joins the words of one business, so it must not be cut into people."""
    sides = [set(re.sub(r"[^A-Z ]", " ", x.upper()).split()) for x in _SPLIT_PEOPLE.split(part)]
    sides = [x for x in sides if x]
    return len(sides) > 1 and any(x & _BIZ or x == {"SON"} for x in sides)


def _unescape(text: str) -> str:
    def one(m):
        ref = m.group(0)
        return html.unescape(ref if ref.endswith(";") else ref + ";")
    return _ENTITY_REF.sub(one, _ENTITY_REF.sub(one, text))      # twice: "&amp;#39;"


def _mid_name(rx: re.Pattern, piece: str) -> bool:
    """A marker with two or more words on both sides: it may sit between two people."""
    words = re.compile(r"[A-Za-z]{2,}")
    return any(min(len(words.findall(piece[:m.start()])), len(words.findall(piece[m.end():]))) >= 2
               for m in rx.finditer(piece))


def _clean(piece: str, org: bool) -> tuple[str, dict]:
    flags: dict = {}
    piece = _BRACKETED.sub(r" \1 ", piece)
    if not org:
        for flag, rx in (("capacity_listed", _AS_CLAUSE), ("capacity_listed", _OWN_CAPACITY),
                         ("capacity_listed", _OFFICE_OF), ("capacity_listed", _INDIVIDUALLY),
                         ("life_estate", _LIFE)):
            if rx is _LIFE and _mid_name(rx, piece):
                flags["check_name"] = True
            piece, n = rx.subn(" ", piece.strip(" ,"))
            if n:
                flags[flag] = True
    for flag, rx in (("others_not_named", _OTHERS), ("heirs_of", _HEIRS)):
        if not org and _mid_name(rx, piece):
            flags["check_name"] = True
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
        piece = re.sub(r",\s*and\s*/\s*or\b", ",", " ".join(piece.split()), flags=re.I)
        for flag, rx in (("capacity_listed", _CAPACITY), ("role_listed", _ROLE)):
            piece, n = rx.subn("", piece.strip(" ,"))
            if n:
                flags[flag] = True
    piece = _OPEN_PAREN.sub(" ", piece)
    name = _SURVIVOR.sub("", " ".join(piece.split()).strip(" ,&()-:/*"))
    name = re.sub(r"\s+,", ",", re.sub(r",(\s*,)+", ",", name))
    if not org:
        name = _LEADING.sub("", name.lstrip(" ,.")).strip(" ,&()-:/*")
        name = re.sub(r",\s*of\s+(?=\w)", ", ", name, flags=re.I)
        if _ESTATE.search(name):
            flags["estate_of"] = True
            name = _LEADING.sub("", _ESTATE.sub("", name).strip(" ,&()-"))
        for rx, to in ((_SURNAME_ESTATE_OF, r"\1 "), (_LEADING_ESTATE, "")):
            name, n = rx.subn(to, name)
            if n:
                flags["estate_of"] = True
        name = _TRAILING.sub("", _OPEN_PAREN.sub("", name).strip(" ,&-")).strip(" ,&-")
        if re.search(r"[\s,]et$", name, re.I):
            flags["others_not_named"] = True
        name = _DANGLING.sub("", name).strip(" ,&-/")
        name = re.sub(r"^(.+?),?\s+and\s*/\s*or\s+\1$", r"\1", name, flags=re.I)
        tail = re.sub(r"[\s,]+all$", "", name, flags=re.I)
        if tail != name:
            flags["others_not_named"], name = True, tail.strip(" ,")
        if _STUB.match(name) or _LOGIN.match(name):
            name = ""
        elif _DOUBT.search(name):
            flags["check_name"] = True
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
    seen: dict[str, dict] = {}
    for chunk in s.split(";"):
        # shares first: the "%" of "50% NAME" is not a care-of sign
        parts = _SHARE.split(_CLAIMANTS.sub("", _SUCCESSORS.sub("assigns", chunk)))
        for n, part in enumerate(parts):
            part, agent = _CARE_OF.subn("", part)
            part = part.strip(" ,")
            org = _is_org(part) or _trade_split(part)
            for i, piece in enumerate([part] if org else _SPLIT_PEOPLE.split(part)):
                name, flags = _clean(piece, org)
                if n < len(parts) - 1:
                    flags["share_listed"] = True
                if len(name) < 2 or not re.search("[A-Za-z]", name) or (not org and _NOT_A_PERSON.search(name)):
                    if out and flags:
                        out[-1].update(flags)
                    continue
                if name.upper() in seen:
                    seen[name.upper()].update(flags)
                    continue
                if (i or n) and not org and "," not in name and len(name.split()) < 2:
                    flags["surname_printed"] = False
                out.append({"name": name, "kind": "organization" if org else "person", **flags})
                seen[name.upper()] = out[-1]
            if agent:
                break
        if _CARE_OF_END.search(chunk):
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
    # An estate notice is not a suit: its "defendant" is the person who died.
    suit = (bool(plaintiff) or bool(SUIT_SOURCE.search(source))) and "ecourts_estates" not in source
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
