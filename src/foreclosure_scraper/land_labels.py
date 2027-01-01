"""Land and label facts derived from what a row already holds (burndown R14, R29, R33, R24).

Pure functions over one stored record (the dict board.db keeps). No network, no score or tier
change: labels never change rank (docs/DPA_LEAD_RULES.md 6.2 rule 5). Writers:
scripts/apply_land_labels.py. Each result says where it came from, or "unknown" with why.

  raw.value_split         land value and building value, separately (R29)
  raw.road_access         frontage / recorded easement / none found / unverified (R14, setting 19)
  raw.county_size         county population band, Census PEP 2024 (R33, setting 14)
  raw.competition_labels  "expect competition" reasons (R33, D2, settings 22 and 25)
  raw.code_problems       count of open code problems, or unknown (R33)
  raw.person_cautions     minor / capacity / life estate. INTERNAL: never published (setting 21)
  raw.deed_out            has the property been deeded out of the owner: yes / no / unknown (R24)
"""
from __future__ import annotations

import os
import json
import csv
import re
from datetime import date
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

from .identity import rod_chain_conveyance_owner

ROOT = Path(__file__).resolve().parent.parent.parent
NEW_BLOCKS = ("value_split", "road_access", "county_size", "competition_labels", "code_problems",
              "person_cautions", "deed_out")

LANDLOCKED_CAUTION = "landlocked: unverified"
#: our own proposal, not a number from the course material: a county's top 5% of delinquent-tax
#: balances is "likely already called", once the county has at least this many balances
ARREARS_TOP_SHARE = 0.05
ARREARS_MIN_ROWS = 50
SALE_COMPETITION_DAYS = 14          # setting 25, "inside about two weeks"


def _d(v) -> dict:
    return v if isinstance(v, dict) else {}


def _num(v) -> float | None:
    if v is None or isinstance(v, bool):
        return None
    try:
        f = float(str(v).replace(",", "").replace("$", "").strip())
    except (TypeError, ValueError):
        return None
    return f if f == f and f >= 0 else None


def _says_improved(blk: dict) -> bool:
    """An improved-parcel flag under any spelling of the key (IMPROVED, Improved, improved)."""
    return any(str(k).lower() == "improved" and str(v).strip().upper() in ("YES", "Y", "TRUE", "1")
               for k, v in blk.items())


def hot_warm(raw: dict) -> bool:
    return _d(raw.get("distress_stack")).get("tier") in ("HOT", "WARM")


# --- R29 ----------------------------------------------------------------------------------------
# (block path, land column, building column, basis). First pair that yields a figure wins, so
# appraised/market sources are listed before taxable (capped) ones.
_PAIRS: tuple[tuple[str, str, str, str], ...] = (
    ("gis_attrs_full", "FMV_LAND", "FMV_IMPRV", "appraised"),
    ("gaston_gis", "FMV_LAND", "FMV_IMPRV", "appraised"),
    ("gis_attrs_full", "CurrentAppraisedLandValue", "CurrentAppraisedBuildingValue", "appraised"),
    ("gis_attrs_full", "amt_landvalue", "amt_netbldgvalue", "assessor"),
    ("gis_attrs_full", "FINALFULLLANDVALUE", "FINALFULLBUILDINGVALUE", "appraised"),
    ("gis_attrs_full", "TOTAL_LAND_VALUE_ASSESSED", "TOTAL_BLDG_VALUE_ASSESSED", "assessed"),
    ("gis_attrs_full", "LandValue", "BuildingValue", "assessor"),
    ("gis_attrs_full", "LANDVALUE", "IMPROVALUE", "assessor"),
    ("gis_attrs_full", "landval", "improvval", "assessor"),
    ("land_ratio", "land_value", "improvement_value", "appraised"),
    ("heir_estate.parcel_facts", "landval", "improvval", "assessor"),
    ("qpaybill_roll.detail", "land_appraisal", "building_appraisal", "appraised"),
    ("york_delinquent_tax", "apr_land_val", "apr_bldg_val", "appraised"),
    ("guilford_tax_foreclosure", "land_value", "building_value", "assessor"),
    ("greenville_distress", "land_value", "building_value", "taxable (capped)"),
    ("berkeley_paystar_tax", "ot_land_value", "ot_building_value", "assessor"),
    ("mcdowell_probate", "land_value", "improved_value", "assessor"),
    ("lincoln_vacant", "LANDVALUE", "IMPROVALUE", "assessor"),
    ("", "land_value_assessed", "building_value_assessed", "assessed"),
    ("arcgis_distress", "LANDVAL", "BLDGVAL", "taxable (capped)"),
    ("arcgis_distress", "landval", "improvval", "assessor"),
)


def _block(raw: dict, path: str) -> dict:
    cur: Any = raw
    for part in path.split(".") if path else ():
        cur = _d(cur).get(part)
    return _d(cur)


HOUSE_KINDS = {"single_family", "mobile", "multi_family", "condo", "townhouse"}
#: a split further than this from the county's own total is not a split of that total
TOTAL_TOLERANCE = 0.25


def has_building(rec: dict, cache: dict | None = None) -> bool:
    """The row is typed as a house, or some county record gives it a year built."""
    raw = _d(rec.get("raw"))
    years = [rec.get("year_built"), _d(cache).get("year_built")]
    years += [_d(raw.get(k)).get("year_built") for k in ("gis", "cama", "assessor_card")]
    return rec.get("property_kind") in HOUSE_KINDS or any((_num(y) or 0) > 1700 for y in years)


#: where each source block states its own total
_OWN_TOTALS = ("TotalMarketValue", "AppraisedValue", "TaxValue", "TOTALVALUE", "TotalMarket",
               "COST_TOTAL_VALUE", "FMV_TOTAL", "total_value", "parval", "parcel_value",
               "appraised_value", "TAXMKTVAL", "FAIRMKTVAL")


def own_totals(rec: dict, source: str | None) -> list:
    """The totals stated by the very record a split was read from."""
    if not source or source in ("parcel_cache", "county_record_on_row"):
        return []
    blk = _block(_d(rec.get("raw")), source)
    return [t for t in (_num(blk.get(k)) for k in _OWN_TOTALS) if t]


def layer_totals(path) -> dict:
    """{(state, county, normalized parcel id): parcel-layer total} from data/parcel_points.jsonl."""
    out = {}
    if path and os.path.isfile(path):
        with open(path) as fh:
            for line in fh:
                e = json.loads(line)
                t = _num(((e.get("answer") or {}).get("attrs") or {}).get("parval"))
                if t:
                    out[(e["state"], e["county"], e["id"])] = t
    return out


def sound_split(split: dict | None, rec: dict, cache: dict | None = None,
                totals: tuple = ()) -> dict | None:
    """The split as it may be stored, or None. A building value of 0 on a property with a building is
    unknown, not 0. A split more than 25% away from any county total (the parcel layer's, else the
    row's market value) is left unset."""
    if not split:
        return None
    out = dict(split)
    if out.get("building_value") == 0 and has_building(rec, cache):
        # on a land row, land that is the whole total leaves nothing for a building: a real 0
        whole = (*(_num(x) for x in (*totals, _d(cache).get("market_value"), rec.get("market_value"))),
                 *own_totals(rec, out.get("source")))
        if rec.get("property_kind") != "land" or not (out.get("land_value") and any(t and abs(out["land_value"] - t) <= 0.02 * t for t in whole)):
            out["building_value"] = None
    land, bldg = out.get("land_value"), out.get("building_value")
    if not land and not bldg:
        return None
    county = [t for t in (_num(x) for x in (*totals, _d(cache).get("market_value"))) if t]
    if str(out.get("basis") or "").startswith("taxable"):
        # A capped taxable value (SC) is meant to sit below market value: it has to agree with the
        # county's taxable total, or with market value; with no taxable total it may only not exceed it.
        both = (land or 0) + (bldg or 0)
        taxable = _num(_d(cache).get("tax_value"))
        if taxable == _num(_d(cache).get("market_value")):
            taxable = None          # the layer has no separate taxable total
        if any(abs(both - t) <= TOTAL_TOLERANCE * t for t in (taxable, *county) if t):
            return out
        top = max(county or [_num(rec.get("market_value")) or 0])
        return None if taxable or (top and both > (1 + TOTAL_TOLERANCE) * top) else out
    for total in county or [t for t in (_num(rec.get("market_value")),) if t]:
        if land is not None and bldg is not None:
            if abs(land + bldg - total) > TOTAL_TOLERANCE * total:
                return None
        elif (land if land is not None else bldg) > (1 + TOTAL_TOLERANCE) * total:
            return None
    return out


#: counties whose split is not filled: Buncombe's two county value sets disagree (land often 0)
HELD_SPLIT_COUNTIES = {("NC", "buncombe")}


def split_held(rec: dict) -> bool:
    return (str(rec.get("state") or "").upper(), str(rec.get("county") or "").strip().lower()) \
        in HELD_SPLIT_COUNTIES


#: a South Carolina tax bill on this much land or more may state agricultural use value
FARM_USE_ACRES = 2.0


def farm_use_possible(rec: dict, blk: dict) -> bool:
    """The bill's land figure may be agricultural use value, not land value: SC prints both in the
    same column and marks neither, so a parcel large enough to be farmed, or of unknown size, is
    not read from a bill."""
    acres = _num(blk.get("acres")) or _num(rec.get("acreage"))
    return acres is None or acres >= FARM_USE_ACRES


def value_split(rec: dict, cache: dict | None = None, totals: tuple = ()) -> dict | None:
    """{"land_value", "building_value", "basis", "source"} or None. A missing half stays None.
    `cache` is a parcel-cache row carrying land_value and/or improvement_value."""
    raw = _d(rec.get("raw"))
    best = None
    for path, lk, bk, basis in _PAIRS:
        blk = _block(raw, path)
        if not blk:
            continue
        if path == "qpaybill_roll.detail" and farm_use_possible(rec, blk):
            continue
        land, bldg = _num(blk.get(lk)), _num(blk.get(bk))
        # a building figure of 0 on a parcel the same source calls improved is a blank, not a zero
        if bldg == 0 and _says_improved(blk):
            bldg = None
        if not land and not bldg:
            continue
        out = {"land_value": land, "building_value": bldg, "basis": basis,
               "source": path or "county_record_on_row"}
        if land is not None and bldg is not None:
            return sound_split(out, rec, cache, totals)
        best = best or out
    if cache:
        land = _num(cache.get("land_value"))
        bldg = _num(cache.get("bldg_value"))
        if bldg is None:
            bldg = _num(cache.get("improvement_value"))
        total = _num(cache.get("market_value"))
        if bldg == 0 and land and total and land < 0.95 * total:
            bldg = None                 # a zero the total contradicts is a blank
        if land or bldg:
            out = {"land_value": land, "building_value": bldg, "basis": "county parcel layer",
                   "source": "parcel_cache"}
            if best is None or (land is not None and bldg is not None):
                return sound_split(out, rec, cache, totals)
    return sound_split(best, rec, cache, totals)


# --- R14 ----------------------------------------------------------------------------------------
def road_access(rec: dict, frontage: dict | None = None) -> dict | None:
    """The access field. `frontage` is one result of scripts/road_frontage.py:
    {"distance_m", "threshold_m", "road", "checked_at"}. Rows outside HOT/WARM with no check and
    no landlocked flag get nothing. No recorded-easement search exists, and the basis says so."""
    raw = _d(rec.get("raw"))
    flag = _d(raw.get("landlocked"))
    if frontage:
        dist, limit = frontage.get("distance_m"), frontage.get("threshold_m", 30.0)
        found = dist is not None and dist <= limit
        return {"access": "frontage" if found else "none found",
                "basis": f"mapped road centerline within {limit:g} m of the county parcel polygon; "
                         "recorded easements not searched",
                "source": "NC OneMap parcels and roads", "distance_m": dist,
                "road": frontage.get("road"), "checked_at": frontage.get("checked_at")}
    if flag.get("candidate"):
        return {"access": "none found",
                "basis": "no mapped road near the parcel polygon; recorded easements not searched",
                "source": flag.get("source") or "NC OneMap parcels and roads",
                "checked_at": flag.get("checked_at")}
    if not hot_warm(raw):
        return None
    return {"access": "unverified",
            "basis": "no road-frontage check run" + (" (no SC parcel/road check built)"
                                                     if rec.get("state") == "SC" else "")}


def landlocked_caution(rec: dict, access: dict | None) -> dict | None:
    """The stored landlocked block as a caution only, or None when there is nothing to change."""
    flag = _d(_d(rec.get("raw")).get("landlocked"))
    candidate = flag.get("candidate") or _d(access).get("access") == "none found"
    if not candidate or flag.get("caution") == LANDLOCKED_CAUTION:
        return None
    return {**flag, "candidate": True, "caution": LANDLOCKED_CAUTION,
            "ranking": "label only; never changes rank"}


# --- R33 ----------------------------------------------------------------------------------------
def load_county_bands(path: Path | None = None) -> dict[tuple[str, str], tuple[str, int]]:
    p = path or ROOT / "data" / "census" / "nc_sc_county_population_2024.csv"
    with open(p, newline="") as fh:
        return {(r["state"], r["county"].lower()): (r["population_band"],
                                                    int(r["population_2024_est"]))
                for r in csv.DictReader(fh)}


def county_size(rec: dict, bands: dict) -> dict | None:
    hit = bands.get((rec.get("state") or "", (rec.get("county") or "").strip().lower()))
    if not hit:
        return None
    return {"tier": hit[0], "population": hit[1], "source": "Census PEP 2024"}


_ESTATE_NAMING = (
    ("estate of", re.compile(r"\bESTATE OF\b|\(ESTATE\)|\bEST OF\b|\bESTATE$")),
    ("heirs of", re.compile(r"\bHEIRS\b")),
    ("et al", re.compile(r"\bET[\s.]?AL\b")),
    ("et ux", re.compile(r"\bET[\s.]?UX\b")),
)


#: "LIFE ESTATE" (a tenure) and "REAL ESTATE" (a business) name no decedent's estate
_NOT_AN_ESTATE = re.compile(r"\b(?:LIFE|REAL)[\s-]+EST(?:ATES?)?\b")


def estate_marks(rec: dict) -> list[str]:
    lines = [_NOT_AN_ESTATE.sub(" ", n).strip() for n in owner_lines(rec).split(" | ")]
    return [label for label, rx in _ESTATE_NAMING if any(rx.search(n) for n in lines)]


def owner_lines(rec: dict) -> str:
    gis = _d(_d(rec.get("raw")).get("gis"))
    return " | ".join(str(v).upper() for v in (rec.get("owner_name"), gis.get("owner")) if v)


def tax_balance(raw: dict) -> float | None:
    owed = _d(raw.get("amount_owed"))
    if not owed.get("is_actual_debt") or owed.get("source") != "tax_owed":
        return None
    return _num(owed.get("value"))


def arrears_cutoffs(balances: dict[tuple, list[float]]) -> dict[tuple, float]:
    """Per county, the smallest balance inside the top share. Counties with too few get none."""
    out = {}
    for key, vals in balances.items():
        if len(vals) >= ARREARS_MIN_ROWS:
            ranked = sorted(vals, reverse=True)
            out[key] = ranked[max(1, int(len(ranked) * ARREARS_TOP_SHARE)) - 1]
    return out


def competition_labels(rec: dict, cutoffs: dict, today: date) -> dict | None:
    raw = _d(rec.get("raw"))
    reasons = []
    marks = estate_marks(rec)
    if marks:
        reasons.append("estate naming on the roll (" + ", ".join(marks) + ")")
    if _d(raw.get("competition")).get("level") == "high":
        reasons.append("widely published sale list")
    cut = cutoffs.get((rec.get("state"), rec.get("county")))
    bal = tax_balance(raw)
    if cut is not None and bal is not None and bal >= cut:
        reasons.append("top of the county arrears list, likely already called (top 5%, our cut)")
    try:
        days = (date.fromisoformat(str(rec.get("sale_date"))[:10]) - today).days
    except ValueError:
        days = None
    if days is not None and 0 <= days <= SALE_COMPETITION_DAYS:
        reasons.append(f"sale inside {SALE_COMPETITION_DAYS} days")
    if not reasons:
        return None
    return {"label": "expect competition", "reasons": reasons, "as_of": today.isoformat(),
            "ranking": "label only"}


_CLOSED_WORDS = re.compile(r"closed|complied|compliance|resolved|abated|complete|void|dismiss", re.I)


def code_problems(rec: dict) -> dict | None:
    """{"open": n or None, ...}. None for `open` means nothing could say. Rows with no code data
    get a block only when HOT/WARM (so "unknown" is written where it is read)."""
    raw = _d(rec.get("raw"))
    checks = [e for e in raw.get("verification") or [] if isinstance(e, dict)
              and str(e.get("signal", "")).startswith("code_enforcement")
              and e.get("verdict") in ("confirmed", "refuted", "stale")]
    last = max(checks, key=lambda e: str(e.get("checked_at") or ""), default=None)
    counts: list[int] = []
    sources: list[str] = []
    unknown: list[str] = []
    ce = _d(raw.get("code_enforcement"))
    if ce:
        n = _num(ce.get("open_violations"))
        src = str(ce.get("source") or "code_enforcement")
        if ce.get("status_known") is False or (n is None and ce.get("has_open") is None):
            unknown.append(src)
        else:
            counts.append(int(n) if n is not None else int(bool(ce.get("has_open"))))
            sources.append(src)
    cl = _d(raw.get("charlotte_code_enforcement"))
    if cl:
        counts.append(int(str(cl.get("case_status")).strip().lower() == "open"))
        sources.append("charlotte_code_enforcement")
    ad = _d(raw.get("arcgis_distress"))
    layer = str(ad.get("layer") or "")
    if "code" in layer:
        status = str(ad.get("CaseStatus") or ad.get("Status") or ad.get("STATUS") or "")
        if status:
            counts.append(0 if _CLOSED_WORDS.search(status) else 1)
            sources.append(layer)
        elif "open" in layer:
            counts.append(1)
            sources.append(layer)
        else:
            unknown.append(layer)
    if last is not None and last["verdict"] != "confirmed":
        return {"open": 0, "basis": f"county check {last['verdict']}",
                "as_of": str(last.get("checked_at"))[:10], "sources": [last.get("source")]}
    # the same case can sit in two blocks, so take the largest count, never the sum
    if counts:
        out = {"open": max(counts), "sources": sorted(set(sources))}
        stamp = ce.get("stamped_at")
        if stamp:
            out["as_of"] = str(stamp)[:10]
        return out
    if last is not None:
        return {"open": 1, "basis": "county check confirmed",
                "as_of": str(last.get("checked_at"))[:10], "sources": [last.get("source")]}
    if unknown:
        return {"open": None, "reason": "listed by a code source that publishes no status",
                "sources": sorted(set(unknown))}
    if hot_warm(raw):
        return {"open": None, "reason": "no code-enforcement record held for this property"}
    return None


_ENTITY = re.compile(r"\b(LLC|INC|CORP|CO|COMPANY|TRUSTEES?|BANK|LP|LTD|CHURCH|ASSOC\w*)\b")
_CAUTIONS = (
    ("minor", re.compile(r"\bMINORS?\b(?!\s+(?:HEIRS? OF|&))(?=.*\b(?:GUARDIAN|CUSTOD|UTMA)\b)|"
                         r"\b(?:A|AN) MINOR\b|\bUTMA\b|\bUGMA\b")),
    ("capacity", re.compile(r"\bINCOMPETENT\b|\bINCAPACITATED\b|\bGUARDIAN(?:SHIP)?\b|"
                            r"\bCONSERVATOR(?:SHIP)?\b|\bPOWER OF ATTORNEY\b")),   # not "POA": owner associations
    ("life estate", re.compile(r"\bLIFE ESTATE\b|\bLIFE EST\b|\bLIFE TEN\w*\b|\(L/E\)|\bL/E\b")),
)


def person_cautions(rec: dict) -> dict | None:
    """INTERNAL. Words found on the owner line, never a finding about a person."""
    raw = _d(rec.get("raw"))
    found = set()
    for line in owner_lines(rec).split(" | "):
        for label, rx in _CAUTIONS:
            if label != "life estate" and _ENTITY.search(line):
                continue            # "Guardian <company>" and homeowner associations
            if rx.search(line):
                found.add(label)
    if _d(raw.get("heir_research")).get("life_estate") is True:
        found.add("life estate")
    if "life_estate" in (_d(raw.get("owner_name_signal")).get("tokens") or ()):
        found.add("life estate")
    if not found:
        return None
    return {"cautions": sorted(found), "basis": "wording on the owner line; confirm from the file",
            "ranking": "label only"}


# --- R24 ----------------------------------------------------------------------------------------
def is_estate_row(rec: dict) -> bool:
    """Estate leads are left to the heir-research run (burndown O1)."""
    raw = _d(rec.get("raw"))
    return bool(raw.get("heir_research") or raw.get("heir_estate")
                or raw.get("life_event") == "death"
                or {"estate of", "heirs of"} & set(estate_marks(rec)))


def _instrument(x: dict) -> dict:
    """Reference and date only: no party names go into the block."""
    return {k: x[k] for k in ("book", "page", "instrument_no", "recorded", "date") if x.get(k)}


#: chain bindings that tie the name search to this row's parcel (enrichment_rod_chain.bind_chain)
_BOUND = ("book_page", "sale_date")
_NAME_SKIP = frozenset({"THE", "AND", "LLC", "INC", "INCORPORATED", "CORP", "CO", "COMPANY", "LTD",
                        "LP", "LLP", "PLLC", "JR", "SR", "II", "III", "IV", "ETAL", "ET", "AL"})


def _name_words(name: Any) -> set[str]:
    return {w for w in re.sub(r"[^A-Z0-9]", " ", str(name or "").upper()).split()
            if w not in _NAME_SKIP}


def searched_name_is_owner(searched: Any, owner: Any) -> bool:
    """Every word of the searched name is on the row's owner line. A one-word search (a bare
    surname) counts only when the owner line is that one word."""
    s, o = _name_words(searched), _name_words(owner)
    return bool(s) and s <= o and (len(s) > 1 or s == o)


# A deed out shown by records already held (no register search): the county's own parcel record now
# names someone else with a recent deed date, or a county sales record shows the owner selling.
DEED_OUT_FLOOR = "2026-01-01"           # an older deed under a current list is more likely a mismatch
MIN_DEED_PRICE = 100                    # at or under this: a family, trust or own-company deed
RECORD_BASES = ("county parcel record names a different owner with a later deed date",
                "county sales record: the owner is the seller")
#: owner's rule 2026-12-31: a sold property is not a lead. The scorer acts only on "strong" proof.
MIN_SOLD_PRICE = 1000                   # under this the deed may be a family or own-company one
NOT_SCREENED = "not yet screened (scripts/apply_deed_out_records.py)"
REGISTER_BASIS = "register of deeds: conveyance confirmed for this parcel"


def _sale_proof(price: Any, raw: dict, when: str) -> dict:
    """{"proof": "strong"} or {"proof": "review", "review": why} for a held county record."""
    n = _num(price) or 0
    if n < MIN_SOLD_PRICE:
        return {"proof": "review", "review": f"price under ${MIN_SOLD_PRICE:,}"}
    earlier = {_num(t.get("price")) for t in _d(raw.get("deed_chain")).get("transfers") or []
               if isinstance(t, dict) and str(t.get("date") or "")[:10] < when[:len(str(t.get("date") or ""))]}
    if n in earlier:
        return {"proof": "review", "review": "same price as an earlier sale: may be a re-recording"}
    return {"proof": "strong"}


def deed_out_sold(block: Any) -> bool:
    """The block proves a sale well enough to take the property off the lead list."""
    b = _d(block)
    return b.get("status") == "yes" and (b.get("basis") == REGISTER_BASIS or b.get("proof") == "strong")


#: lists that publish the county's own parcel id (a geocoded or typed-in id proves nothing)
_PARCEL_LISTS = ("tax", "homestead", "vacant", "qpaybill", "delinquent")   # not tax-sale overage
_NOT_A_PARTY = frozenset("TRUST TRUSTEE TRUSTEES REVOCABLE IRREVOCABLE LIVING FAMILY PROPERTIES "
                         "PROPERTY HOMES ENTERPRISES HOLDINGS INVESTMENTS LIFE ESTATE HEIRS OF MRS "
                         "DR WIFE HUSBAND REV LIV TR UNKNOWN OWNER".split())


def _party_words(name: Any) -> set[str]:
    return {w for w in _name_words(name) - _NOT_A_PARTY if len(w) > 1}


def _near(a: str, b: str) -> bool:
    return len(a) >= 5 and len(b) >= 5 and SequenceMatcher(None, a, b).ratio() >= 0.8


def _same_party(a: set[str], b: set[str]) -> bool:
    """Any shared word, or one long word inside the other side run together (MC DONALD)."""
    ja, jb = "".join(sorted(a)), "".join(sorted(b))
    return bool(a & b) or any(len(w) >= 4 and w in jb for w in a) \
        or any(len(w) >= 4 and w in ja for w in b) or any(_near(x, y) for x in a for y in b)


def _parcel_list(rec: dict) -> str:
    """The row's list name when it is one that publishes the county's parcel id, else ""."""
    source = str(rec.get("source") or "").rsplit(".", 1)[-1].lower()
    if "overage" in source or not any(t in source for t in _PARCEL_LISTS):
        return ""
    return source


def _co_owners(rec: dict, claim: set[str], other: set[str]) -> bool:
    """One held name line carries both the old and the "new" owner: co-owners, not a sale."""
    raw = _d(rec.get("raw"))
    names = [_d(raw.get("owner_mailing")).get("owner")] \
        + [b.get("name") for b in _d(raw.get("owner_record")).get("by_source") or []]
    return any(w & claim and w & other for w in map(_party_words, names))


def _priced(value: Any) -> bool:
    n = _num(value)
    return n is not None and n > MIN_DEED_PRICE


def _iso(value: Any) -> str | None:
    s = str(value or "").strip()
    m = re.match(r"(\d{4})-?(\d\d)-?(\d\d)", s)
    if m:
        y, mo, d = map(int, m.groups())
    else:
        m = re.match(r"(\d\d?)/(\d\d?)/(\d{4})", s)
        if not m:
            return None
        mo, d, y = map(int, m.groups())
    try:
        return date(y, mo, d).isoformat()
    except ValueError:
        return None


def parcel_id_was_assigned(raw: dict) -> bool:
    """The row's parcel id came from matching, not from the source that named the owner."""
    return any(k.startswith("parcel_from") or k.startswith("parcel_id_")
               or k in ("parcel_resolution", "point_parcel_candidate") for k in raw)


def _claim_names(rec: dict) -> set[str]:
    out = _party_words(rec.get("owner_name"))
    for b in _d(_d(rec.get("raw")).get("owner_record")).get("by_source") or []:
        if b.get("kind") in ("listing", "tax roll"):
            out |= _party_words(b.get("name"))
    return out


def _latest_stored(raw: dict) -> str:
    return max((str(t["date"])[:10] for t in _d(raw.get("deed_chain")).get("transfers") or []
                if isinstance(t, dict) and t.get("date")), default="")


def _house_number(address: Any) -> str:
    m = re.match(r"\s*(\d+)\b", str(address or ""))
    return m.group(1).lstrip("0") if m else ""


def county_record_deed_out(rec: dict, hit: dict | None, tier: str | None, *, today: date,
                           as_of: str = "") -> dict | None:
    """`hit`/`tier` are parcel_cache.lookup_with_tier's answer for this row."""
    raw = _d(rec.get("raw"))
    source = _parcel_list(rec)
    if not hit or tier != "exact" or not source or parcel_id_was_assigned(raw) \
            or not _priced(hit.get("sale_price")):
        return None
    claim, now = _claim_names(rec), _party_words(hit.get("owner"))
    when = _iso(hit.get("sale_date"))
    if not claim or not now or _same_party(claim, now) or not when:
        return None
    if not (DEED_OUT_FLOOR <= when <= today.isoformat()) or when < _latest_stored(raw)[:len(when)]:
        return None
    if _co_owners(rec, claim, now):
        return None
    # a live vacant-lot list captured after the sale may name the newer owner, not the older
    if "vacant" in source and when <= str(rec.get("first_seen") or "9999")[:10]:
        return None
    third = _party_words(_d(raw.get("gis")).get("owner"))
    if third and not _same_party(third, claim) and not _same_party(third, now):
        return None
    if re.search(r"LIFE ESTATE|L/E|\bL-EST\b", f"{hit.get('owner')} {rec.get('owner_name')}".upper()):
        return None
    acres, theirs = _num(rec.get("acreage")), _num(hit.get("acreage"))
    if acres and theirs and abs(acres - theirs) > 0.25 * max(acres, theirs):
        return None
    a, b = _house_number(rec.get("street_address")), _house_number(hit.get("address"))
    if a and b and a != b:
        return None
    return {"status": "yes", "checked_on": as_of or today.isoformat(), "instrument": {"date": when},
            "tie": "parcel_id", "basis": RECORD_BASES[0],
            **_sale_proof(hit.get("sale_price"), raw, when)}


def sales_record_deed_out(rec: dict, sales: Any, *, today: date) -> dict | None:
    """`sales`: county sale records of this parcel, dicts with sale_date, grantor, grantee."""
    raw = _d(rec.get("raw"))
    own = _party_words(rec.get("owner_name"))
    if not own or parcel_id_was_assigned(raw) or not _parcel_list(rec):
        return None
    for s in sorted(sales or (), key=lambda s: _iso(s.get("sale_date")) or "", reverse=True):
        when = _iso(s.get("sale_date"))
        seller, buyer = _party_words(s.get("grantor")), _party_words(s.get("grantee"))
        if not when or not (DEED_OUT_FLOOR <= when <= today.isoformat()) or not buyer:
            continue
        if len(own & seller) < min(2, len(own)) or _same_party(own, buyer) \
                or when < _latest_stored(raw)[:10] or not _priced(s.get("price")) \
                or _co_owners(rec, own, buyer):
            continue
        inst = {"date": when, **{k: s[f] for k, f in (("book", "deed_book"), ("page", "deed_page"))
                                 if s.get(f)}}
        return {"status": "yes", "checked_on": today.isoformat(), "instrument": inst,
                "tie": "parcel_id", "basis": RECORD_BASES[1], **_sale_proof(s.get("price"), raw, when)}
    return None


def _names_the_owner(owner: Any, other: Any) -> bool:
    """First and last name both (a surname or first name alone is a relative or a namesake); a
    one-word name only when the two lines are the same."""
    own, theirs = _party_words(owner), _party_words(other)
    if len(own) >= 2:
        return len(own & theirs) >= 2
    return bool(own) and _name_words(owner) == _name_words(other)


def _rated_yes_stands(rec: dict, old: dict, new: dict | None, county: tuple | None) -> bool:
    """A "yes" that was screened and rated is cleared only by something that contradicts it, never
    because a re-check no longer reaches "yes" (a lagging roll, a later sale, a partial index or a
    register search that settles nothing all do that). What contradicts it: a register conveyance
    takes its place; a register "none found" searched on or after the deed date; the county naming
    the row's owner on a deed at least as late; one held name line showing the "old" and "new"
    owner of that very deed as co-owners; and, when it was only rated "review", a later deed."""
    if old.get("status") != "yes" or old.get("basis") not in RECORD_BASES or "proof" not in old \
            or old.get("review") == NOT_SCREENED:
        return False
    new = new or {}
    proven = str(_d(old.get("instrument")).get("date") or "")
    if new.get("basis") == REGISTER_BASIS:
        return False
    if new.get("status") == "no":
        return str(new.get("searched_on") or "") < proven
    if old["proof"] != "strong" and new.get("status") == "yes" \
            and str(_d(new.get("instrument")).get("date") or "") > proven:
        return False
    hit = (county or (None,))[0] or {}
    when = _iso(hit.get("sale_date")) or ""
    if when >= proven and _names_the_owner(rec.get("owner_name"), hit.get("owner")):
        return False
    return not (old["basis"] == RECORD_BASES[0] and when == proven
                and _co_owners(rec, _party_words(rec.get("owner_name")), _party_words(hit.get("owner"))))


def deed_out(rec: dict, *, county: tuple | None = None, sales: Any = (),
             today: date | None = None, county_as_of: str = "") -> dict | None:
    """yes / no / unknown, dated. "yes" requires a conveyance confirmed as this parcel's
    (identity.rod_chain_conveyance_owner). "no" requires a register search by this row's owner
    name whose chain is bound to the parcel by book and page or sale date (rules 2B test, field 3):
    a county roll that still names the owner is not a land-records search."""
    raw = _d(rec.get("raw"))
    stored = _d(raw.get("deed_out")).get("basis") in RECORD_BASES
    if is_estate_row(rec) and not stored:      # a held mark is re-evaluated whatever the row became
        return None
    today = today or date.today()
    held = sales_record_deed_out(rec, sales, today=today)
    if not held and county:
        held = county_record_deed_out(rec, county[0], county[1], today=today, as_of=county_as_of)
    dc = [t for t in _d(raw.get("deed_chain")).get("transfers") or [] if isinstance(t, dict)]
    rc = _d(raw.get("rod_chain"))
    # a stored record mark is always looked at again, whatever the row's tier has become
    if not (dc or rc or hot_warm(raw) or held or stored):
        return None
    last = max((t for t in dc if t.get("date")), key=lambda t: str(t["date"]), default=None)
    out: dict = {}
    if last:
        out["latest_stored_transfer"] = str(last["date"])[:10]
    searched = str(rc.get("fetched_at") or "")[:10]
    confirmed = rod_chain_conveyance_owner(rec)
    if confirmed:
        return {**out, "status": "yes", "searched_on": searched,
                "instrument": _instrument(confirmed), "tie": confirmed["tie"],
                "basis": REGISTER_BASIS}
    if held and not (rc.get("status") == "ok" and not rc.get("conveyed_out_since")
                     and held["instrument"]["date"] <= searched):
        return {**out, **held}   # a register "none found" made after that date outranks it
    bound = _d(rc.get("binding")).get("status") in _BOUND
    named = searched_name_is_owner(rc.get("owner_searched"), rec.get("owner_name"))
    if rc.get("status") == "ok" and rc.get("conveyed_out_since"):
        why = "a deed out under the name is not confirmed for this parcel"
    elif rc.get("status") == "ok" and not bound:
        why = "register search not tied to this parcel"
    elif rc.get("status") == "ok" and not named:
        why = "register search was for a name that does not match the owner"
    elif rc.get("status") == "ok" and ("conveyed_out_since" not in rc or rc.get("truncated")):
        why = "register search did not fully check for a deed out"
    elif rc.get("status") == "ok":
        return {**out, "status": "no", "searched_on": searched,
                "basis": "register of deeds search by owner name, tied to this parcel: none found"}
    else:
        why = {"not_found": "register search found no record for the name",
               "partial": "register search incomplete",
               "unbound": "register result could not be tied to this owner",
               "no_owner_name": "owner name not searchable"}.get(rc.get("status"),
                                                                 "no register search by owner name yet")
    return {**out, "status": "unknown", "reason": why,
            "chain": "stored transfers only" if dc else "no transfer held"}


# --- one row -------------------------------------------------------------------------------------
def row_patch(rec: dict, *, bands: dict, cutoffs: dict, today: date, cache: dict | None = None,
              frontage: dict | None = None, totals: tuple = (),
              county: tuple | None = None, sales: Any = (), county_as_of: str = "") -> dict:
    """The raw keys this row should change. A block that no longer applies is left alone."""
    raw = _d(rec.get("raw"))
    access = road_access(rec, frontage)
    new = {
        # fill only: a stored split came from a record this pass may rank differently
        "value_split": None if raw.get("value_split") or split_held(rec)
        else value_split(rec, cache, totals),
        "road_access": access,
        "landlocked": landlocked_caution(rec, access),
        "county_size": county_size(rec, bands),
        "competition_labels": competition_labels(rec, cutoffs, today),
        "code_problems": code_problems(rec),
        "person_cautions": person_cautions(rec),
        "deed_out": deed_out(rec, county=county, sales=sales, today=today,
                             county_as_of=county_as_of),
    }
    old_out, out = _d(raw.get("deed_out")), new["deed_out"]
    if _rated_yes_stands(rec, old_out, out, county):
        new["deed_out"] = None
    elif out and out.get("basis") in RECORD_BASES:
        # only apply_deed_out_records screens a proof, so a pass never rates one by itself
        same = old_out.get("basis") == out["basis"] and old_out.get("instrument") == out.get("instrument")
        if same and "proof" in old_out:             # a rating already given stands
            out = {**out, "proof": old_out["proof"]}
            if "review" in old_out:
                out["review"] = old_out["review"]
            else:
                out.pop("review", None)
        else:
            out = {**out, "proof": "review", "review": NOT_SCREENED}
        new["deed_out"] = None if out == old_out else out
    got = new["deed_out"] or {}
    none_found_since = got.get("status") == "no" \
        and str(got.get("searched_on") or "") >= str(_d(old_out.get("instrument")).get("date") or "")
    if old_out.get("basis") in RECORD_BASES and not (county and county[0]) \
            and got.get("status") != "yes" and not none_found_since:
        new["deed_out"] = None                  # not re-checked: keep the held answer
    old_access = _d(raw.get("road_access"))
    if old_access.get("checked_at") and not (access or {}).get("checked_at"):
        new["road_access"] = None               # never replace a checked answer with "unverified"
    return {k: v for k, v in new.items() if v is not None and raw.get(k) != v}
