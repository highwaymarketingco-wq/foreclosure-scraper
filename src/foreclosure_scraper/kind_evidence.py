"""Property kind and quality-flag evidence from the county record of a row's OWN parcel
(local parcel cache only; no county request). Burndown R46 / R50.

A county land-use class proves a kind only where that county's classes tell vacant from built:
some counties class every parcel "Vacant", others never class any parcel vacant (their
"single family residential" is a use class that empty lots carry too). Nothing is guessed."""
from __future__ import annotations

import re
import sqlite3
from datetime import date
from functools import lru_cache
from typing import Optional

from . import parcel_cache as pc
from .enrichment_property_kind import LAND_USE_WHITELIST, _normalize_land_use
from .models import PropertyKind as K

_AMBIGUOUS = re.compile(r"combined with land|common|right.?of.?w|ofwy|not livable|non.?dwelling|"
                        r"no perk|mobile home park|condominium/townhouse|residual|secondary|septic")
_VACANT = re.compile(r"\bvacant\b|\bvac\b|undeveloped|unimproved|wasteland")
_TRADE = re.compile(r"commercial|industrial|\bcom\b")
_MOBILE = re.compile(r"mobile.?home|manufactured|manufhm|mfg home")
_OTHER = (
    (re.compile(r"town ?house|town ?home"), K.TOWNHOUSE),
    (re.compile(r"office condo"), K.COMMERCIAL),
    (re.compile(r"condo"), K.CONDO),
    (re.compile(r"multi.?famil|duplex|triplex|apartment|\bmfr\b|\bmf<"), K.MULTI_FAMILY),
    (re.compile(r"single.?family|\bsfr\b|one family|\bsfd\b|dwelling"), K.SINGLE_FAMILY),
    (re.compile(r"commercial|retail|industrial|office|restaurant|eating|warehous|automobile|"
                r"motel|hotel|department store|supermarket"), K.COMMERCIAL),
)
#: share of a county's parcels that must (and may at most) be vacant for it to discriminate
MIN_SHARE, MAX_SHARE = 0.02, 0.90
#: a county building value at or above this means a building stands on the parcel
BUILDING_MIN = 10_000


def land_use_to_kind(text) -> Optional[K]:
    """The kind a county land-use class states, or None when it states none."""
    t = _normalize_land_use(str(text or ""))
    if not t:
        return None
    if t in LAND_USE_WHITELIST:
        return LAND_USE_WHITELIST[t]
    if _AMBIGUOUS.search(t):
        return None
    if _VACANT.search(t):
        if _TRADE.search(t):
            return K.COMMERCIAL
        return None if _MOBILE.search(t) else K.LAND
    if _MOBILE.search(t):
        return None if "subdiv" in t else K.MOBILE
    for pat, kind in _OTHER:
        if pat.search(t):
            return kind
    return None


def _num(v) -> Optional[float]:
    try:
        return float(v) if v not in (None, "") else None
    except (TypeError, ValueError):
        return None


@lru_cache(maxsize=None)
def county_stats(county: str, state: str) -> dict:
    """{"class_ok": classes tell vacant from built, "zero_ok": zero improvement value does,
    "as_of": cache file date}."""
    out = {"class_ok": False, "zero_ok": False, "bldg_ok": False, "as_of": None}
    try:
        p = pc._db_path(county, state)
    except ValueError:
        return out
    if not p.exists():
        return out
    out["as_of"] = date.fromtimestamp(p.stat().st_mtime).isoformat()
    con = sqlite3.connect(f"file:{p}?mode=ro", uri=True)
    try:
        cols = {r[1] for r in con.execute("PRAGMA table_info(parcels)")}
        if "land_use" in cols:
            total = vacant = 0
            for lu, n in con.execute("select land_use,count(*) from parcels group by 1"):
                if str(lu or "").strip():
                    total += n
                    vacant += n if land_use_to_kind(lu) == K.LAND else 0
            out["class_ok"] = bool(total) and MIN_SHARE <= vacant / total <= MAX_SHARE
        if "improvement_value" in cols:
            n, zero = con.execute(
                "select count(*), sum(cast(improvement_value as real)=0) from parcels "
                "where improvement_value is not null and improvement_value<>''").fetchone()
            out["zero_ok"] = bool(n) and MIN_SHARE <= (zero or 0) / n <= MAX_SHARE
        # a building value tells built from vacant only where some parcels have one and some do not
        held = [c for c in ("bldg_value", "improvement_value") if c in cols]
        if held:
            value = "max(" + ",".join(f"coalesce(cast({c} as real),0)" for c in held) + ",0)"
            total, big = con.execute(f"select count(*), sum({value}>={BUILDING_MIN}) from parcels").fetchone()
            out["bldg_ok"] = bool(total) and MIN_SHARE <= (big or 0) / total <= 0.98
    finally:
        con.close()
    return out


def own_parcel_record(county, parcel_id, state, raw: dict | None = None) -> Optional[dict]:
    """The cache record of the row's own parcel id. None when the id itself came from a point
    query (then agreeing with it proves nothing)."""
    if not parcel_id or not county or (raw or {}).get("parcel_from_geo"):
        return None
    try:
        return pc.lookup(county, parcel_id, state)
    except Exception:  # noqa: BLE001
        return None


def built(rec: dict | None) -> bool:
    return any((_num((rec or {}).get(k)) or 0) > 0
               for k in ("living_sqft", "improvement_value", "year_built"))


def trusted_kind(land_use, stats: dict) -> Optional[K]:
    k = land_use_to_kind(land_use)
    if k in (K.LAND, K.SINGLE_FAMILY) and not stats["class_ok"]:
        return None
    return k


def zero_building(rec: dict | None, stats: dict) -> bool:
    return (stats["zero_ok"] and _num((rec or {}).get("improvement_value")) == 0
            and not built(rec))


def building_value(rec: dict | None) -> float:
    return max((_num((rec or {}).get(k)) or 0) for k in ("bldg_value", "improvement_value"))


def land_with_building(row: dict, rec: dict | None, stats: dict) -> Optional[tuple[K, str]]:
    """(kind, basis) for a row typed land whose own county record values a building on it,
    else None. A source or an address that says the lot is empty is left to stand."""
    if row.get("property_kind") != "land" or not stats.get("bldg_ok") or building_value(rec) < BUILDING_MIN:
        return None
    if "vacant" in str(row.get("source") or "") or str(row.get("street_address") or "").startswith("0 "):
        return None
    if (row.get("raw") or {}).get("vacant_lot"):
        return None                     # the county's use class says vacant: the two records disagree
    k = trusted_kind((rec or {}).get("land_use") or row.get("land_use"), stats)
    # the whole market value entered as improvement, with nothing that describes a building
    if k is None and _num((rec or {}).get("market_value")) == building_value(rec) \
            and not ((rec or {}).get("living_sqft") or (rec or {}).get("year_built")):
        return None
    if k == K.LAND:
        return K.UNKNOWN, "unknown:county_class_vacant_but_building_recorded"
    if k:
        return k, "county_land_use"
    return K.UNKNOWN, "unknown:county_shows_building_type_not_published"


def decide_unknown(row: dict, rec: dict | None, stats: dict) -> tuple[K, str]:
    """(kind, basis) for a row whose kind is unknown."""
    lu = (rec or {}).get("land_use") or row.get("land_use")
    k = trusted_kind(lu, stats)
    has_building = built(rec) or bool(row.get("bedrooms") or row.get("living_sqft"))
    if k == K.LAND and has_building:
        return K.UNKNOWN, "unknown:county_class_vacant_but_building_recorded"
    if k and k != K.LAND and zero_building(rec, stats):
        return K.UNKNOWN, "unknown:county_class_built_but_zero_improvement_value"
    if k:
        return k, "county_land_use"
    if zero_building(rec, stats) and not has_building:
        return K.LAND, "county_improvement_zero"
    if has_building:
        return K.UNKNOWN, "unknown:county_shows_building_type_not_published"
    if lu:
        return K.UNKNOWN, "unknown:county_class_not_decisive"
    if rec:
        return K.UNKNOWN, "unknown:county_record_has_no_use_field"
    return K.UNKNOWN, "unknown:no_county_record_held"


def resolve_conflict(row: dict, rec: dict | None, stats: dict) -> tuple[str, str | None, str]:
    """(kind, land_use, basis) for a row whose kind and land_use contradict each other.
    basis "" means nothing on hand settles it: the row is left as it is."""
    from .enrichment_source_consistency import land_use_kind_conflict as conflict
    kind, row_lu = row.get("property_kind"), row.get("land_use")
    own_lu = (rec or {}).get("land_use")
    if own_lu and own_lu != row_lu and not conflict(kind, own_lu):
        return kind, own_lu, "county_record_of_own_parcel"      # the row's class was another's
    lu = own_lu or row_lu
    unsettled = (kind, row_lu, "")
    k = trusted_kind(lu, stats)
    dwelling_row = bool(row.get("bedrooms") or (_num(row.get("living_sqft")) or 0) > 0)
    if kind == "land":
        stated = land_use_to_kind(lu)
        if built(rec) or dwelling_row:
            return (stated.value, lu, "county_land_use") if stated and stated != K.LAND else unsettled
        if zero_building(rec, stats):
            return unsettled                                    # county shows no building
        if "vacant" in str(row.get("source") or "") or row.get("living_sqft") is not None:
            return unsettled
        # "land" here rests only on a missing building size, which is not evidence
        if k and k != K.LAND:
            return k.value, lu, "county_land_use"
        return K.UNKNOWN.value, lu, "unknown:county_class_not_decisive"
    if not built(rec) and not dwelling_row and k == K.LAND:
        return K.LAND.value, lu, "county_land_use"
    return unsettled
