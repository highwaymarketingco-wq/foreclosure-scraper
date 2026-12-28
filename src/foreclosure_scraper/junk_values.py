"""One gate for placeholder values that county layers and rolls write as if they were facts.

  street_address  house number 0 ('00000 OLD MILL RD') or a road name with no house number. Moved
                  only when the row has a parcel id: without one the road name is the row's only
                  locator (and its identity), so it stays.
  acreage         under MIN_ACRES (0, or a square foot or two written as acres).
  market_value    MAX_JUNK_VALUE or less, UNLESS the row's own county tax record carries the same
                  figure as its real-property value. Burke NC's $500 group is real: RealValue 500
                  is what its county tax line is levied on.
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


def value_verified(value: float, raw: Any) -> bool:
    """The row's own county tax record states this figure as the property's real value."""
    if value <= 0 or not isinstance(raw, dict):
        return False
    for key in ("avalon_wildfire", "rutherford_wildfire"):
        block = raw.get(key)
        if isinstance(block, dict) and _num(block.get("assessed_real_value")) == value:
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
    return out


def scrub_record(rec: dict) -> dict:
    """Blank the junk fields of a full record dict in place, keeping them in raw[MARK]."""
    found = field_junk(rec)
    if found:
        raw = rec.get("raw") if isinstance(rec.get("raw"), dict) else {}
        rec["raw"] = {**raw, MARK: {**(raw.get(MARK) or {}), **found}}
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
    from .models import ListingType, record_url

    raw = li.raw if isinstance(li.raw, dict) else {}
    rec = {"source": li.source, "listing_type": getattr(li.listing_type, "value", li.listing_type),
           "judgment_amount": li.judgment_amount, "raw": raw, "parcel_id": li.parcel_id,
           "street_address": li.street_address, "acreage": li.acreage, "market_value": li.market_value}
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
        return False
    for f in ("street_address", "acreage", "market_value"):
        if f in found:
            setattr(li, f, None)
    li.raw = {**new_raw, MARK: {**(new_raw.get(MARK) or {}), **found}}
    return True
