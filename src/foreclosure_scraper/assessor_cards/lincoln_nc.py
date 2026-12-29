"""Lincoln County NC assessor card — county ArcGIS REST (public, no login, no render).

Fills heated sqft + year built + bed/bath + recorded sale price + appraised total from
THREE tables, as of the 2026-12-15 host migration off the dead
arcgisserver.lincolncountync.gov (see enrichment_owner_mailing.py / f18aa83b). The old
design read everything from one layer, RevalLayers/MapServer/24 -- that service name is
gone on the new host (not just moved: no "RevalLayers" service exists anywhere in its
catalog), and its data is now split three ways:

  Tax/Server_OperationalSP/MapServer/6 ("Parcels"), keyed by PIN -- NAME1, PHYSICALADDR,
    TOTALVALUE (appraised), and the join key AKPAR_. DEEDBK/DEEDPG/DEEDYR also live here
    (the parcel's current snapshot) but the per-sale deed below is preferred when a sale
    is found.
  Tax/Server_Tables/MapServer/4 ("Sales"), keyed by AMPAR == the Parcels layer's AKPAR_ --
    full sale HISTORY (one row per past sale, not the old design's single latest-deed
    row); the MOST RECENT row by AMDTSL (YYYYMMDD int, sorts correctly even for a
    malformed day) is used, matching this module's own "most-recent recorded sale only"
    design. AMDNAM is that specific sale's BUYER name (confirmed live: a different name
    per row, matching each transaction) -- CardSale.grantee, not grantor (the old design's
    NAME1-as-grantor was always an approximation; grantor stays None now rather than
    guess). AMQFCD is that specific sale's qualified-code (confirmed live: "T"/None
    observed, same code space as the Parcels layer's QUALIFIEDCODE) -- more precise than
    reading the parcel's current snapshot code for a historical sale.
  Tax/Server_Tables/MapServer/2 ("IMPROVMENT_LIVE"), keyed by AGPAR_ == AKPAR_ -- AHFNAR
    (finished/heated area, live-confirmed real values e.g. 2350.56 for a real parcel),
    AHACYR (year built), AHBED_/AHBTH_ (bed/bath). A GENUINE CAPABILITY ADD, not just a
    relocation: the old RevalLayers design had none of year_built/bedrooms/bathrooms
    ("The layer has no year_built / bedrooms / bathrooms fields" -- no longer true). When
    a parcel has more than one improvement record, the one with the largest AHFNAR wins,
    same precedent as nc_lincoln_bulk.py's own improvement-per-account join.
"""
from __future__ import annotations

import re

from ..http_client import client
from ..situs_match import exact_house_street
from .base import CardResult, CardSale, money

_PARCEL_QUERY = "https://gis.lincolncountync.gov/server/rest/services/Tax/Server_OperationalSP/MapServer/6/query"
_SALES_QUERY = "https://gis.lincolncountync.gov/server/rest/services/Tax/Server_Tables/MapServer/4/query"
_IMPROV_QUERY = "https://gis.lincolncountync.gov/server/rest/services/Tax/Server_Tables/MapServer/2/query"
SOURCE_URL = "https://gis.lincolncountync.gov/server/rest/services/Tax/Server_OperationalSP/MapServer/6"
_UA = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) Chrome/126"}

COUNTY = ("NC", "Lincoln")   # auto-discovery key (see enrichment_assessor_card._adapters)


def _pin(li) -> str | None:
    """Lincoln PINs are 10 digits; pull them out of li.parcel_id."""
    digits = re.sub(r"\D", "", getattr(li, "parcel_id", "") or "")
    return digits or None


def _esc(v: str) -> str:
    return v.replace("'", "''")


def _sdate_to_iso(v) -> str | None:
    """'MM/DD/YYYY' -> 'YYYY-MM-DD'; fall back to a bare year if only that parses."""
    if not v:
        return None
    s = str(v).strip()
    m = re.match(r"^(\d{1,2})/(\d{1,2})/(\d{4})$", s)
    if m:
        mo, da, yr = m.groups()
        return f"{yr}-{int(mo):02d}-{int(da):02d}"
    m = re.search(r"(19|20)\d{2}", s)
    return m.group(0) if m else None


def _int_or_none(v) -> int | None:
    try:
        n = int(float(v))
    except (TypeError, ValueError):
        return None
    return n if 1700 < n < 2100 else None


def _str_or_none(attrs: dict, field: str) -> str | None:
    v = attrs.get(field)
    return (str(v).strip() or None) if v not in (None, "") else None


def _largest_improvement(attrs_list: list[dict]) -> dict | None:
    """One parcel can carry several improvement records (accessory buildings, additions);
    the one with the largest finished area is the main structure, same precedent as
    nc_lincoln_bulk.py's own per-account improvement join."""
    best: dict | None = None
    best_area = -1.0
    for a in attrs_list:
        area = money(a.get("AHFNAR")) or 0.0
        if area > best_area:
            best_area = area
            best = a
    return best


def _latest_sale(attrs_list: list[dict]) -> dict | None:
    """AMDTSL is YYYYMMDD as a plain integer -- sorts correctly by recency even for a
    malformed day (e.g. day=00), unlike parsing the AMDDATESTR string repeatedly."""
    best: dict | None = None
    best_dtsl = -1
    for a in attrs_list:
        try:
            dtsl = int(a.get("AMDTSL"))
        except (TypeError, ValueError):
            dtsl = -1
        if dtsl > best_dtsl:
            best_dtsl = dtsl
            best = a
    return best


async def _query(c, url: str, where: str) -> list[dict]:
    params = {"where": where, "outFields": "*", "f": "json"}
    try:
        data = (await c.get(url, params=params)).json()
    except Exception:
        return []
    if not isinstance(data, dict) or data.get("error"):
        return []
    return [f.get("attributes") or {} for f in (data.get("features") or [])]


async def fetch(li) -> CardResult | None:
    try:
        async with client(timeout=30.0, headers=_UA) as c:
            parcels: list[dict] = []

            # 1) Resolve by PIN (the county's internal key).
            pin = _pin(li)
            if pin:
                parcels = await _query(c, _PARCEL_QUERY, f"PIN='{_esc(pin)}'")

            # 2) Fallback: search by physical address.
            if not parcels:
                addr = (getattr(li, "street_address", "") or "").strip()
                if addr:
                    parcels = await _query(
                        c, _PARCEL_QUERY, f"UPPER(PHYSICALADDR) LIKE UPPER('%{_esc(addr)}%')"
                    )
                    # LIKE '%1 ELM ST%' also returns 11 ELM ST: keep only the row's own address
                    parcels = [p for p in parcels
                               if exact_house_street(addr, p.get("PHYSICALADDR"))]
                    if len(parcels) != 1:
                        return None

            if not parcels:
                return None
            attrs = parcels[0]
            akpar = (str(attrs.get("AKPAR_")).strip()
                     if attrs.get("AKPAR_") not in (None, "") else None)

            res = CardResult(
                source_url=SOURCE_URL,
                market_value=money(attrs.get("TOTALVALUE")),
            )

            if akpar:
                improv = _largest_improvement(
                    await _query(c, _IMPROV_QUERY, f"AGPAR_='{_esc(akpar)}'"))
                if improv:
                    sqft = money(improv.get("AHFNAR"))
                    res.living_sqft = sqft
                    res.living_sqft_is_heated = bool(sqft)  # AHFNAR = heated/finished area
                    res.year_built = _int_or_none(improv.get("AHACYR"))
                    res.bedrooms = money(improv.get("AHBED_"))
                    res.bathrooms = money(improv.get("AHBTH_"))

                latest = _latest_sale(
                    await _query(c, _SALES_QUERY, f"AMPAR='{_esc(akpar)}'"))
                price = money(latest.get("AMSLAM")) if latest else None
                if price:
                    res.sales = [CardSale(
                        sale_date=(_sdate_to_iso(latest.get("AMDDATESTR"))
                                   or (str(latest.get("AMYEAR")) if latest.get("AMYEAR")
                                       else None)),
                        price=price,
                        book=_str_or_none(latest, "AMDBOK"),
                        page=_str_or_none(latest, "AMDPGE"),
                        reason=_str_or_none(latest, "AMQFCD"),
                        grantee=_str_or_none(latest, "AMDNAM"),
                    )]

            return res if res.has_fill() else None
    except Exception:
        return None
