"""Bertie County NC's own real, public, downloadable Tax Mapping shapefile export
("MontyData.zip") -> raw['rollback_exposure'] from its own DEFRVAL field.

WHY THIS EXISTS. rollback_exposure for Bertie was "sourced-not-built": the county's live
tax-bill site (bertie.webtaxpay.com) sits behind a Cloudflare "Verification required" check
(see declined_registry.json's own Ashe/Bertie/Cherokee/Halifax/Union CAPTCHA cluster entry),
and the county's live ArcGIS Online catalog (services3.arcgis.com/tiupcc8dC1j2CPV5,
Bertie_Parcel_Viewer's own "parcels" layer) carries ONLY geometry/parcel-ID/acreage fields,
no CAMA value of any kind (confirmed again this round reading Parcel_Polygon.dbf below;
matches the existing declined_registry.json condemned/vacancy/vacant entries for the SAME
31-layer catalog). But the county's own public Tax Mapping page
(http://www.co.bertie.nc.us/departments/tm/tm.html -> "Shape File Downloads" ->
http://www.co.bertie.nc.us/departments/tm/shapedownload.html) links a plain, unauthenticated
zip of shapefiles with NO CAPTCHA/login/WAF of any kind (confirmed live 2026-12-03, HTTP 200,
~1.9MB):

    http://www.co.bertie.nc.us/departments/tm/gisdownloads/MontyData.zip

Unzips to a single MONTYDATA.dbf (no .shp -- this is a pure attribute table, not geometry),
27 fields confirmed by reading the real binary dBASE header (not just the ArcGIS metadata
sidecar, which agrees): GEOPIN, GEOPINF10, GEOPINL2, OWNER, ADDR1, ADDR2, OWNCITY, OWNST,
OWNZIP, PARADDR, LANDVAL, BLDGVAL, DEFRVAL, TAXVAL, PARCLASS, PARZONE, PROPDESC, SUBDMAME,
DEEDBKPG, TOWNSHIP, PRINCIPDUE, NUMBLDG, PBPG, ASCS, STAMPS, ASDACRES, CALACRES.

DEFRVAL is the present-use-value deferred dollar amount, directly from the county's own CAMA
system -- NOT a derived subtraction. Live-verified 2026-12-03 across the FULL file (19,099
parcels, zero exceptions): LANDVAL + BLDGVAL - DEFRVAL == TAXVAL to the dollar on every single
row. 3,031 parcels (15.9%) carry a nonzero DEFRVAL, summing to $187,834,945 of deferred value
county-wide -- e.g. GEOPIN 6950648063: LANDVAL $139,207 + BLDGVAL $74,515 - DEFRVAL $75,323 =
TAXVAL $138,399, exact. This is a materially better source than NC OneMap's statewide parcel
layer, whose own `presentval` field is a bare Y/N flag with no dollar amount (see this
project's own notes on the Wayne/Watauga/Dare/Greene/Marion rollback_exposure 5-cell check) --
Bertie's MONTYDATA gives the real number directly, no flag-only dead end.

PARCEL JOIN. MONTYDATA has no .shp (no geometry), so the join is MONTYDATA.GEOPIN (or its
cleaner GEOPINF10 twin -- identical in every sample row, used as a fallback) against the
board's own Bertie parcel_id. Cross-checked live 2026-12-03 against the COMPANION
Parcel_Polygon.zip (same Tax Mapping page, the geometry file): MONTYDATA.GEOPINF10 matches
Parcel_Polygon's own current GEOPIN column on 97.6% of MONTYDATA's parcels (18,095 of 18,545
unique PINs) and its "27" reval-vintage GEOPIN27 column on only 0.9% -- so MONTYDATA tracks
the CURRENT PIN vintage, not the future reval one. This project's own local parcel_cache
(data/parcel_cache/bertie.sqlite) independently confirms the board's real Bertie parcel_id
shape: the SAME real parcel (owner "DALY, MARGARET BELL") is cached under both the bare
10-digit PIN ("6863878402") and that PIN zero-padded to 15 chars ("686387840200000") -- the
identical bare-10-digit-vs-15-char-zero-padded split parcel_cache.py's own `_id_variants()`
already generalizes for every NC county on this board. Parcel_Polygon's own GEOPIN for that
same owner/parcel reads "6863878402" too, letter for letter. So: compact both sides to digits,
take the board parcel_id's first 10 digits (dropping this board's own 5-zero padding, if any),
and match against MONTYDATA's GEOPIN/GEOPINF10 compacted the same way.

BULK, not per-row: the whole file is downloaded ONCE per run (~1.9MB, no login, no CAPTCHA/WAF)
and parsed with a minimal stdlib-only dBASE (.dbf) reader (`struct`; this project's venv has
neither `pyshp` nor `geopandas` -- confirmed this round, same "no new dependency for one
county's attribute table" call Currituck's own module docstring made for openpyxl), filtered
to real deferrals, then joined locally against every Bertie NC board row with a parcel_id.

WHAT THIS DOES NOT COVER. MONTYDATA carries PRINCIPDUE (a current amount-due snapshot) but no
multi-year arrears/aging history, so multi_year_delinquent_tax/two_year_delinquent/
tax_aging_surfaced have no source here -- a separate research question. atty_tax_verified_
confirmed is verdict-driven (needs its own live Bertie tax-bill verifier, not a bulk producer)
and is also not touched here. Parcel_Polygon.zip (the companion geometry file) was also
inspected this round and confirmed to carry NO PUV/deferred-value field of any kind (11 fields
total: GEOPIN, GEOPIN27, TAXMAP, TAXMAP27, FTRCODE, STATUS, DEEDACRE, CALCACRE, SUBIDKEY,
Shape_Leng, Shape_Area) -- it is used here only as a same-day cross-check of which GEOPIN
vintage MONTYDATA follows, not as a data source.

Gate off entirely with FORECLOSURE_BERTIE_ROLLBACK=0.
"""
from __future__ import annotations

import os
import re
import struct
import zipfile
from io import BytesIO
from typing import Any, Iterable, Optional

import httpx
import structlog

from .models import Listing

log = structlog.get_logger()

SLUG = "enrichment_bertie_rollback_exposure"
STATE, COUNTY = "NC", "Bertie"
MONTYDATA_URL = "http://www.co.bertie.nc.us/departments/tm/gisdownloads/MontyData.zip"
#: NC G.S. 105-277.4(c) -- see enrichment_rollback_deferral.py's own module docstring.
ROLLBACK_YEARS_NC = 4

ENABLED = os.environ.get("FORECLOSURE_BERTIE_ROLLBACK") != "0"
_FETCH_TIMEOUT = float(os.getenv("BERTIE_ROLLBACK_TIMEOUT", "60.0"))

_UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
       "(KHTML, like Gecko) Chrome/129.0.0.0 Safari/537.36")
_NON_DIGIT = re.compile(r"[^0-9]")


def _compact_pin(value: Any) -> str:
    """Digits-only form of a GEOPIN, or of a board parcel_id before truncation."""
    return _NON_DIGIT.sub("", str(value or ""))


def _board_pin10(parcel_id: Any) -> str:
    """The board's own Bertie parcel_id is the real 10-digit PIN, sometimes zero-padded to 15
    chars by this board's own convention (live-confirmed via data/parcel_cache/bertie.sqlite,
    which caches the SAME real parcel under both "6863878402" and "686387840200000" -- see the
    module docstring's PARCEL JOIN section). Strip to digits first, then take the first 10."""
    digits = _compact_pin(parcel_id)
    return digits[:10] if len(digits) >= 10 else ""


# --- minimal stdlib-only dBASE (.dbf) reader ----------------------------------------------
# Standard dBASE III+ layout: 32-byte file header, then N 32-byte field descriptors
# terminated by 0x0D, then fixed-length ASCII/UTF-8 records (1-byte deletion flag + data).
# Just enough to read field names and column values -- no third-party shapefile dependency.

def _read_dbf_fields(dbf_bytes: bytes) -> tuple[list[tuple[str, int, int]], int, bytes]:
    """-> ([(field_name, start_offset, length), ...], record_size, records_blob)."""
    header_size = struct.unpack("<H", dbf_bytes[8:10])[0]
    record_size = struct.unpack("<H", dbf_bytes[10:12])[0]
    fields: list[tuple[str, int, int]] = []
    pos = 1  # byte 0 of every record is the deletion flag
    offset = 32
    while offset < header_size - 1:
        desc = dbf_bytes[offset: offset + 32]
        if not desc or desc[0:1] == b"\x0d":
            break
        name = desc[0:11].split(b"\x00")[0].decode("ascii", errors="replace")
        length = desc[16]
        fields.append((name, pos, length))
        pos += length
        offset += 32
    return fields, record_size, dbf_bytes[header_size:]


def _dbf_rows(dbf_bytes: bytes, wanted: tuple[str, ...]) -> Iterable[dict[str, str]]:
    fields, record_size, records = _read_dbf_fields(dbf_bytes)
    cols = {name: (start, length) for (name, start, length) in fields if name in wanted}
    offset = 0
    n = len(records)
    while offset + record_size <= n:
        rec = records[offset: offset + record_size]
        offset += record_size
        if rec[0:1] == b"*":  # deleted record
            continue
        yield {name: rec[start: start + length].decode("utf-8", errors="replace").strip()
               for name, (start, length) in cols.items()}


def _to_float(v: Any) -> Optional[float]:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


_WANTED_COLS = ("GEOPIN", "GEOPINF10", "LANDVAL", "BLDGVAL", "DEFRVAL", "TAXVAL")


def parse_deferrals(zip_bytes: bytes) -> dict[str, dict]:
    """{pin10 (digits-only): {"deferred_value", "market_value", "taxable_value"}} for every
    MONTYDATA row with a real present-use deferral (DEFRVAL > 0). Pure (no network)."""
    by_pin: dict[str, dict] = {}
    with zipfile.ZipFile(BytesIO(zip_bytes)) as z:
        dbf_name = next((n for n in z.namelist() if n.lower().endswith(".dbf")), None)
        if dbf_name is None:
            return by_pin
        dbf_bytes = z.read(dbf_name)

    for row in _dbf_rows(dbf_bytes, _WANTED_COLS):
        defrval = _to_float(row.get("DEFRVAL"))
        if not defrval or defrval <= 0:
            continue
        landval = _to_float(row.get("LANDVAL")) or 0.0
        bldgval = _to_float(row.get("BLDGVAL")) or 0.0
        taxval = _to_float(row.get("TAXVAL"))
        pin10 = _compact_pin(row.get("GEOPINF10") or row.get("GEOPIN"))
        if len(pin10) != 10:
            continue
        by_pin[pin10] = {"deferred_value": defrval, "market_value": landval + bldgval,
                          "taxable_value": taxval}
    return by_pin


async def fetch_deferrals(c: httpx.AsyncClient) -> dict[str, dict]:
    r = await c.get(MONTYDATA_URL)
    r.raise_for_status()
    return parse_deferrals(r.content)


def build_rollback_block(rec: dict) -> Optional[dict]:
    deferred = rec.get("deferred_value")
    if not deferred or deferred <= 0:
        return None
    out: dict[str, Any] = {"deferred_value": round(deferred, 2), "basis": "present_use_deferral",
                           "county": COUNTY, "state": STATE,
                           "source": "co.bertie.nc.us Tax Mapping MontyData.zip "
                                      '(MONTYDATA.dbf "DEFRVAL" field)',
                           "source_key": SLUG, "rollback_years": ROLLBACK_YEARS_NC,
                           "estimate_is_floor": True, "match_method": "parcel_id"}
    if rec.get("market_value"):
        out["land_value"] = round(rec["market_value"], 2)
    if rec.get("taxable_value") is not None:
        out["taxable_value"] = round(rec["taxable_value"], 2)
    return out


def _is_bertie_nc(li: Listing) -> bool:
    return li.state == STATE and (li.county or "").strip().lower() == COUNTY.lower()


def _already_done(raw: Any) -> bool:
    """Only a REAL dollar deferred_value counts as done -- same convention as the Currituck/
    Macon/Haywood siblings (a flag-only presentval=Y marker must not block this real join)."""
    rb = raw.get("rollback_exposure") if isinstance(raw, dict) else None
    return isinstance(rb, dict) and rb.get("deferred_value") is not None


async def enrich_bertie_rollback_exposure(listings: Iterable[Listing]) -> dict[str, Any]:
    """Fetch+parse MontyData.zip ONCE (bulk), then join locally against every Bertie NC board
    row by its parcel_id's own 10-digit PIN. Writes raw['rollback_exposure'] only when a real
    deferral exists -- never invented."""
    if not ENABLED:
        return {"skipped": "disabled (FORECLOSURE_BERTIE_ROLLBACK=0)"}
    targets = [li for li in listings
              if _is_bertie_nc(li) and _board_pin10(li.parcel_id)
              and not _already_done(li.raw if isinstance(li.raw, dict) else {})]
    stats = {"eligible": len(targets), "deferred_pins": 0, "matched": 0, "errors": 0}
    if not targets:
        return stats

    async with httpx.AsyncClient(timeout=_FETCH_TIMEOUT, headers={"User-Agent": _UA}) as c:
        try:
            by_pin = await fetch_deferrals(c)
        except Exception:  # noqa: BLE001 - a failed fetch must not crash the run
            stats["errors"] += 1
            log.warning("bertie_rollback.fetch_failed")
            return stats
    stats["deferred_pins"] = len(by_pin)

    for li in targets:
        hit = by_pin.get(_board_pin10(li.parcel_id))
        if hit is None:
            continue
        block = build_rollback_block(hit)
        if not block:
            continue
        if not isinstance(li.raw, dict):
            li.raw = {}
        li.raw["rollback_exposure"] = block
        stats["matched"] += 1

    log.info("bertie_rollback.done", **stats)
    return stats
