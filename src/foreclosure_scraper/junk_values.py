"""One gate for placeholder values that county layers and rolls write as if they were facts.

  street_address  house number 0 ('00000 OLD MILL RD') or a road name with no house number. Moved
                  only when the row has a parcel id: without one the road name is the row's only
                  locator (and its identity), so it stays.
  acreage         under MIN_ACRES (0, or a square foot or two written as acres).
  market_value    MAX_JUNK_VALUE or less, UNLESS the row's own county tax / appraisal record
                  (COUNTY_VALUE_FIELDS) carries the same figure as its property value. Nominal
                  county values are real: Burke NC's RealValue 500 is what its tax line is levied
                  on, and strips and common areas are appraised at a few hundred dollars. When it
                  is junk, a tax_value / assessed_value holding the same figure goes with it.
  wildfire rows   a tax_lien with no amount, year or county record and a hash / bill-key "parcel".

A removed value is kept in raw['junk_removed']. Pure; no I/O.
"""
from __future__ import annotations

import re
from typing import Any, Optional

MIN_ACRES = 0.005
MAX_JUNK_VALUE = 1000
MARK = "junk_removed"

_ZERO_HOUSE = re.compile(r"^\s*#?\s*0+(?![\d.\w])")
_HOUSE = re.compile(r"^\s*#?\s*0*[1-9]\d*(?!\d|(?:ST|ND|RD|TH)\b)", re.I)
_ROUTE_NO = re.compile(r"\b(?:HWY|HIGHWAY|RT|RTE|ROUTE|SR|US|NC|SC|INTERSTATE|I)[\s.-]*\d+[A-Z]?\b", re.I)
_ORDINAL = re.compile(r"\b\d+(?:ST|ND|RD|TH)\b", re.I)
_ROAD_WORD = re.compile(
    r"\b(?:RD|ROAD|ST|STREET|DR|DRIVE|LN|LANE|AVE?|AVENUE|CT|COURT|CIR|CIRCLE|HWY|HIGHWAY|BLVD|BOULEVARD|"
    r"WAY|PL|PLACE|TRL|TRAIL|TER|TERR|TERRACE|EXT|PKWY|PARKWAY|LOOP|RUN|PATH|PT|CV|COVE|XING|CROSSING|"
    r"ALY|ALLEY|PIKE|RDG|RIDGE|HOLW|HOLLOW)\b\.?", re.I)
_HASH_ID = re.compile(r"^(?:[0-9a-f]{32}|BillPK-\d+)$", re.I)


def street_junk(value: Any) -> Optional[str]:
    """'zero_house_number', 'road_name_only' or None."""
    s = str(value or "").strip()
    if not s:
        return None
    if _ZERO_HOUSE.match(s):
        return "zero_house_number"
    if _HOUSE.match(s):
        return None
    rest = _ORDINAL.sub(" ", _ROUTE_NO.sub(" HWY ", s))
    if re.search(r"\d", rest) or not _ROAD_WORD.search(s):
        return None
    return "road_name_only"


def _num(v: Any) -> Optional[float]:
    if v is None or isinstance(v, bool):
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def acreage_junk(value: Any) -> bool:
    f = _num(value)
    return f is not None and f < MIN_ACRES


#: raw block -> fields (dotted = nested) in which a county roll, tax bill or parcel record states
#: the property's value. Not here: figures the pipeline derives from market_value (calc, equity,
#: fullmer, land_ratio, amount_owed), land-only values, and SC assessed values (4% / 6% of value).
COUNTY_VALUE_FIELDS: dict[str, tuple[str, ...]] = {
    "avalon_wildfire": ("assessed_real_value",),
    "rutherford_wildfire": ("assessed_real_value",),
    "arcgis_distress": ("FAIRMKTVAL", "TAXMKTVAL", "TOTALVALUE", "TaxValue_Total"),   # Greenville full / capped
    "lincoln_vacant": ("TOTALVALUE",),
    "gaston_gis": ("FMV_TOTAL",),
    "transylvania_vacant": ("assessed_value",),                     # NC: assessed at 100%
    "nc_ptscloud_delinquent_tax": ("assessed_value",),
    "mecklenburg_tax_foreclosure": ("total_value",),
    "cama": ("appraised_value",),
    "assessor_card": ("appraisal",),
    "berkeley_paystar_tax": ("appraised_value",),
    "charleston_delinquent_tax": ("appraisal",),
    "lexington_assessment": ("fmv",),
    "greenwood_corebtpay_delinquent_tax": ("bill.tax_value",),
    "qpaybill_roll": ("detail.appraised_value",),
    "bt_appraisal_card": ("appraised_value",),
    "gis_attrs": ("market_value",),
    "gis_attrs_full": ("parval", "amt_totalvalue", "TAXMARKETVALUE", "FMV_TOTAL", "TOTVAL", "TOTAL_PROP_VALUE", "Total"),
    "heir_estate": ("parcel_facts.parval", "value"),
    "york_delinquent_tax": ("assessed_value",),
    "lrcpwa": ("assessed_value",),
}
#: $1 or less is a placeholder even when a county field holds it
MIN_VERIFIED_VALUE = 1


def _get(block: Any, path: str) -> Any:
    for k in path.split("."):
        block = block.get(k) if isinstance(block, dict) else None
    return block


def value_verified(value: float, raw: Any) -> bool:
    """The row's own county tax / appraisal record states this figure as the property's value."""
    if value <= MIN_VERIFIED_VALUE or not isinstance(raw, dict):
        return False
    for key, paths in COUNTY_VALUE_FIELDS.items():
        if any(_num(_get(raw.get(key), p)) == value for p in paths):
            return True
    gv = raw.get("greenville_distress")          # county's land + building split of one total
    if isinstance(gv, dict):
        land, bld = _num(gv.get("land_value")), _num(gv.get("building_value"))
        if land is not None and bld is not None and land + bld == value:
            return True
    return False


def market_junk(value: Any, raw: Any) -> bool:
    f = _num(value)
    return f is not None and f <= MAX_JUNK_VALUE and not value_verified(f, raw)


def field_junk(rec: dict, raw: Any = None, parcel_id: Any = None) -> dict:
    """{field: junk value} for a record dict (published shape or a patch)."""
    raw = rec.get("raw") if raw is None else raw
    parcel = rec.get("parcel_id") if parcel_id is None else parcel_id
    out = {}
    if parcel and street_junk(rec.get("street_address")):
        out["street_address"] = rec["street_address"]
    if acreage_junk(rec.get("acreage")):
        out["acreage"] = rec["acreage"]
    if market_junk(rec.get("market_value"), raw):
        out["market_value"] = rec["market_value"]
        for f in ("tax_value", "assessed_value"):          # the same placeholder, copied
            if _num(rec.get(f)) == _num(rec["market_value"]):
                out[f] = rec[f]
    return out


def drop_junk_equity(raw: dict, found: dict) -> None:
    """raw['equity'] computed from a removed market value goes too; a regrade rebuilds it."""
    eq = raw.get("equity")
    if "market_value" in found and isinstance(eq, dict) and eq.get("value") == found["market_value"]:
        del raw["equity"]


def scrub_record(rec: dict) -> dict:
    """Blank the junk fields of a full record dict in place, keeping them in raw[MARK]."""
    found = field_junk(rec)
    if found:
        raw = rec.get("raw") if isinstance(rec.get("raw"), dict) else {}
        rec["raw"] = {**raw, MARK: {**(raw.get(MARK) or {}), **found}}
        drop_junk_equity(rec["raw"], found)
        for f in found:
            rec[f] = None
    return found


def filter_patch(update: dict, rec: dict) -> dict:
    """A patch without its junk values (the row keeps what it had; a None stays a clear)."""
    raw = dict(rec.get("raw") or {})
    if isinstance(update.get("raw"), dict):
        raw.update(update["raw"])
    bad = field_junk(update, raw=raw, parcel_id=update.get("parcel_id") or rec.get("parcel_id"))
    return {k: v for k, v in update.items() if k not in bad} if bad else update


def is_hash_parcel(source: Any, parcel_id: Any) -> bool:
    return "wildfire" in str(source or "") and bool(_HASH_ID.match(str(parcel_id or "").strip()))


def is_unproven_wildfire_lien(rec: dict) -> bool:
    """A wildfire row typed tax_lien with no amount and no county record behind it."""
    raw = rec.get("raw") if isinstance(rec.get("raw"), dict) else {}
    return ("wildfire" in str(rec.get("source") or "")
            and str(rec.get("listing_type") or "") == "tax_lien"
            and not rec.get("judgment_amount")
            and not any(isinstance(raw.get(k), dict) for k in
                        ("avalon_wildfire", "rutherford_wildfire", "tax_owed"))
            and not raw.get("amount_owed"))


def lien_mark(today_iso: str) -> dict:
    """The tax-label mark that keeps scripts/tax_label_sync.py from restoring tax_lien."""
    return {"was_type": "tax_bill_not_due", "reason": "no amount or levy year on record", "as_of": today_iso}


def scrub_listing(li: Any) -> bool:
    """Intake gate for a NEW Listing, before its dedupe signatures are computed. True when changed."""
    from datetime import date

    from . import tax_ingest_guard as guard
    from .county_name import board_county
    from .models import ListingType, record_url

    county = board_county(li.county, li.state, li.source)     # one name per county, or None
    renamed = county != li.county
    if renamed:
        li.county = county

    raw = li.raw if isinstance(li.raw, dict) else {}
    rec = {"source": li.source, "listing_type": getattr(li.listing_type, "value", li.listing_type),
           "judgment_amount": li.judgment_amount, "raw": raw, "parcel_id": li.parcel_id,
           "street_address": li.street_address, "acreage": li.acreage, "market_value": li.market_value,
           "tax_value": li.tax_value, "assessed_value": li.assessed_value}
    found = field_junk(rec)
    new_raw = dict(raw)
    if is_unproven_wildfire_lien(rec):
        li.listing_type = ListingType.TAX_BILL_NOT_DUE
        new_raw[guard.MARK] = lien_mark(date.today().isoformat())
        found["listing_type"] = "tax_lien"
    if is_hash_parcel(li.source, li.parcel_id):
        found["parcel_id"] = li.parcel_id
        li.source_url = record_url(li.source_url, li.parcel_id)
        li.parcel_id = None
    if not found:
        return renamed
    drop_junk_equity(new_raw, found)
    for f in ("street_address", "acreage", "market_value", "tax_value", "assessed_value"):
        if f in found:
            setattr(li, f, None)
    li.raw = {**new_raw, MARK: {**(new_raw.get(MARK) or {}), **found}}
    return True
