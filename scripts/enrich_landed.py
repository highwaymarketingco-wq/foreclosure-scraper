#!/usr/bin/env python3
"""Enrich the rows a pull appended (burndown R40). Run after each collect.sh.

The append (run_scoped_scrapers.py) gives new rows only tax owed, valuation and score, and the full
run is dormant. This takes the rows with raw.landed_by and first_seen >= --since and adds, FILL ONLY:

  county     canonical spelling of the county already on the row
  parcel     from the street address, held parcel caches only (resolve_parcel_from_address rules)
  cache      owner, mailing, county value, sqft, situs, land use ... from the held parcel cache
  point      parcel centroid (and NC county total, year built, use, mailing) by parcel number from
             NC OneMap or the SC county's open layer; answers kept in data/parcel_points.jsonl
  location   lat/lon (and missing city/ZIP) from the US Census batch geocoder, numbered streets only
  kind       property_kind, only when something on the row or its parcel record is evidence for it
  flood      FEMA NFHL zone at the row's own point

No court site is contacted. Network calls: the two federal services and the free parcel layers
(--offline skips them and leaves those rows to be retried). Every step records its result in
raw['landed_enrich']: what was had or filled, or "unknown: <reason>".

DRY RUN IS THE DEFAULT and writes nothing. --apply writes through patch_rows_by_id /
rekey_rows_by_id (a key another row already holds is refused, never merged), after an undo file.

    BOARD_DB=/path/board.db python scripts/enrich_landed.py                 # dry run
    BOARD_DB=/path/board.db python scripts/enrich_landed.py --save-plan data/landed_plan.jsonl
    BOARD_DB=/path/board.db python scripts/enrich_landed.py --plan data/landed_plan.jsonl --apply
    BOARD_DB=/path/board.db python scripts/enrich_landed.py --apply
    BOARD_DB=/path/board.db python scripts/enrich_landed.py --undo data/undo/<file>.jsonl [--apply]
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import csv
import io
import json
import os
import re
import sqlite3
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))
sys.path.insert(0, str(REPO / "scripts"))

from foreclosure_scraper import board_db, parcel_cache as pc  # noqa: E402
from foreclosure_scraper.board_db import DELETE_RAW_FIELD, IDENTITY_FIELDS  # noqa: E402
from foreclosure_scraper.county_name import canonical_county  # noqa: E402
from foreclosure_scraper.models import Listing, ListingType, PropertyKind  # noqa: E402

KEY = "landed_enrich"
DEFAULT_SINCE = "2026-12-29"      # the pull's first VM run starts 12/29 22:00
CENSUS_URL = "https://geocoding.geo.census.gov/geocoder/locations/addressbatch"
CENSUS_CHUNK = 1000
NCSC_BOX = (31.9, 36.7, -84.5, -75.3)      # lat min/max, lon min/max
FAIL_STOP = 20                    # consecutive failures (or one 403/429) stop a federal source
VALUE_FIELDS = ("market_value", "tax_value", "living_sqft", "property_kind", "acreage",
                "year_built", "bedrooms", "bathrooms")


# --------------------------------------------------------------------------- selection

def select_rows(ro, since: str, redo: bool = False, limit: int = 0,
                unfilled: bool = False) -> tuple[list[int], list]:
    """(ids to work on, every landed row's (lat, lon)) in one streamed pass."""
    ids: list[int] = []
    points: list = []
    cur = ro.execute("SELECT id, doc FROM listings WHERE instr(doc, '\"landed_by\"') > 0 ORDER BY id")
    for lid, doc in cur:
        d = json.loads(doc)
        raw = d.get("raw") or {}
        if not raw.get("landed_by") or str(d.get("first_seen") or "")[:10] < since:
            continue
        if d.get("latitude") is not None and d.get("longitude") is not None:
            points.append((d["latitude"], d["longitude"]))
        done = raw.get(KEY)
        # unfilled: also rows stamped before the parcel-point step existed
        if (not redo and isinstance(done, dict) and not done.get("retry")
                and not (unfilled and "point" not in done)):
            continue
        if not limit or len(ids) < limit:
            ids.append(lid)
    return ids, points


def load_chunk(ro, ids: list[int]) -> list[tuple]:
    """[(id, dedupe_key, record)] with shared blobs folded back in."""
    shared = board_db._Shared(ro)
    q = "SELECT id, dedupe_key, doc, shared_refs FROM listings WHERE id IN (%s) ORDER BY id"
    rows = ro.execute(q % ",".join("?" * len(ids)), ids).fetchall()
    return [(i, k, shared.inflate(json.loads(doc), refs)) for i, k, doc, refs in rows]


def shared_points(points: list) -> set:
    from foreclosure_scraper.enrichment_board_quality import _CENTROID_MIN_COLLISIONS
    n = Counter((round(a, 5), round(b, 5)) for a, b in points)
    return {p for p, c in n.items() if c >= _CENTROID_MIN_COLLISIONS}


def usable_point(li, shared: set) -> bool:
    from foreclosure_scraper.enrichment_geocode import imprecise_point_flag, is_county_seat_point
    if li.latitude is None or li.longitude is None:
        return False
    if imprecise_point_flag(li.raw) or is_county_seat_point(li.latitude, li.longitude):
        return False
    return (round(li.latitude, 5), round(li.longitude, 5)) not in shared


# --------------------------------------------------------------------------- offline steps

def step_county(li, st: dict) -> None:
    from _dq_common import county_in_state
    if not (li.county or "").strip():
        st["county"] = "unknown: no county on the row"
        return
    canon = canonical_county(li.county)
    if not county_in_state(canon, li.state):
        st["county"] = "unknown: county name is not a county of the row's state"
        return
    st["county"] = "had" if canon == li.county else "filled: canonical spelling"
    li.county = canon


def step_parcel(listings: list, status: list, ro, index_factory=None,
                county_ids: dict | None = None) -> None:
    import resolve_parcel_from_address as rp
    corpus = rp.collect_listings(listings)
    # the county's existing id spellings, so a parcel already on the board keys the same way
    county_ids = {} if county_ids is None else county_ids      # read once per county per run
    for state, county in {(t.state, t.county) for t in corpus.targets}:
        if (state, county) not in county_ids:
            pids = {p for (p,) in ro.execute(
                "SELECT parcel_id FROM listings WHERE state=? AND county=? "
                "AND parcel_id IS NOT NULL AND parcel_id<>''", (state, county))}
            county_ids[(state, county)] = (pids, Counter(len(pc._norm_id(p)) for p in pids))
        corpus.board_pids[(state, county)], corpus.id_hist[(state, county)] = county_ids[(state, county)]
    results, _ = rp.resolve_targets(corpus, index_factory=index_factory)
    for li, st in zip(listings, status):
        if li.parcel_id:
            st["parcel"] = "had"
            continue
        why = rp.eligibility(rp.lead_from_listing(0, li))
        st["parcel"] = "unknown: " + why.replace("skip_", "").replace("_", " ")
    for ld, res, pid, basis, agrees in results:
        li, st = listings[ld.ref], status[ld.ref]
        if res.status != "unique":
            st["parcel"] = "unknown: " + res.status.replace("_", " ")
            continue
        li.parcel_id = pid
        li.raw[rp.RAW_KEY] = {
            "source": rp.SOURCE_TAG, "verified": "address_exact_unique",
            "county": li.county, "state": li.state,
            "matched_situs": str(res.group.address or "")[:120], "cache_owner": res.group.owner,
            "owner_agrees": agrees, "id_basis": basis, "cache_ids": list(res.ids)[:4]}
        st["parcel"] = "filled: parcel cache situs"


def step_cache(listings: list, status: list) -> None:
    """Owner, mailing, values, facts, situs and land use from the held county cache."""
    from _dq_common import county_in_state
    from join_parcel_cache_to_board import _fill_situs
    from foreclosure_scraper.parcel_cache_join import join_listings

    hits: set[int] = set()

    def extra(li, hit, c):
        hits.add(id(li))
        if li.listing_type != ListingType.TAX_SALE_OVERAGE:
            _fill_situs(li, hit, c)
            if hit.get("land_use") and not (li.land_use or "").strip():
                li.land_use = str(hit["land_use"])

    join_listings([li for li in listings if county_in_state(li.county, li.state)], situs_fill=extra)
    for li, st in zip(listings, status):
        miss = ("no parcel id" if not li.parcel_id else
                "parcel not found in a held county cache" if id(li) not in hits else
                "county cache publishes none")
        om = li.raw.get("owner_mailing")
        has_mail = bool((om.get("mailing") if isinstance(om, dict) else om)
                        or (li.raw.get("gis") or {}).get("mailing"))
        st["mailing"] = "present" if has_mail else "unknown: " + miss
        st["value"] = "present" if (li.market_value or li.tax_value) else "unknown: " + miss


def point_key(state, county, pid) -> tuple:
    from _dq_common import norm_county
    return ((state or "").upper(), norm_county(county or ""), pc._norm_id(pid or ""))


def point_targets(ro, ids: list[int]) -> dict:
    """{(state, county): {normalized id: id}} for the rows with a parcel number and no point."""
    from _dq_common import county_in_state
    out: dict = {}
    for off in range(0, len(ids), 2000):
        for _lid, _key, rec in load_chunk(ro, ids[off:off + 2000]):
            st, co, n = point_key(rec.get("state"), rec.get("county"), rec.get("parcel_id"))
            if rec.get("latitude") is not None or len(n) < 5 or not n.strip("0"):
                continue
            if county_in_state(co, st):
                out.setdefault((st, co), {})[n] = str(rec["parcel_id"]).strip()
    return out


def step_point(listings: list, status: list, *, points: dict, fit) -> list[dict]:
    """Fill from the parcel record; returns each row's record attributes ({} when unused)."""
    from address_fill_dry_run import parcel_id_provenance_block
    from location_fill import other_property
    used: list[dict] = []
    for li, st in zip(listings, status):
        used.append({})
        if li.latitude is not None:
            continue
        ans = points.get(point_key(li.state, li.county, li.parcel_id)) if li.parcel_id else None
        if not ans:
            st["point"] = "unknown: no parcel record answered" if li.parcel_id else "unknown: no parcel id"
            continue
        got, source = ans
        a = got.get("attrs") or {}
        row = {"street_address": li.street_address, "owner_name": li.owner_name}
        if li.parcel_id and parcel_id_provenance_block(li.raw):
            st["point"] = "unknown: parcel id was matched by name or point"
        elif other_property(row, a):
            st["point"] = "unknown: parcel record has another owner and street"
        elif fit is None or fit.in_county(li.state, li.county, got["lat"], got["lon"]) is not True:
            st["point"] = "unknown: parcel point not confirmed inside the county"
        else:
            used[-1] = a
            li.latitude, li.longitude = got["lat"], got["lon"]
            st["point"] = "filled: " + source
            total, year = _number(a.get("parval")), _number(a.get("structyear"))
            if total and not li.market_value:
                li.market_value = total
                st["value"] = "filled: parcel layer total"
            if year and 1700 < year <= datetime.now().year and not li.year_built:
                li.year_built = int(year)
            if a.get("parusedesc") and not (li.land_use or "").strip():
                li.land_use = str(a["parusedesc"]).strip()
            mail = " ".join(str(a.get(k) or "").strip() for k in ("mailadd", "mcity", "mstate", "mzip")).split()
            if a.get("mailadd") and str(a["mailadd"]).strip() and not li.raw.get("owner_mailing"):
                li.raw["owner_mailing"] = {"mailing": " ".join(mail), "source": "NC OneMap parcels"}
                st["mailing"] = "present"
    return used


def _number(v):
    try:
        return float(v) or None
    except (TypeError, ValueError):
        return None


#: county use wording that states the structure; bare "Residential", "Dwelling" and zoning codes do not
_USE_WORDS = (
    (re.compile(r"\bSINGLE FAMILY (RES|DWELL|RESIDEN)|\bSFD DWELLING\b|\bRESID-SFR\b|01-SFR-CONST\(01-SFR\)"
                r"|\bRES/ 1-FAMILY\b|\bRESIDENTIAL - SINGLE FAMILY\b|\bRES-SINGLE FAMILY\b", re.I),
     PropertyKind.SINGLE_FAMILY),
    (re.compile(r"\bTOWN ?HOMES?\b|^TOWNHOUSE$|\bRES/TWNH\b", re.I), PropertyKind.TOWNHOUSE),
    (re.compile(r"\bMOBILE HOME$|\bMANU/HOME\b", re.I), PropertyKind.MOBILE),
    (re.compile(r"^VACANT AGRICULTURAL$|^AG LAND VAC$|\bVAC[- ]RES[-/ ]", re.I), PropertyKind.LAND),
)


def kind_from_use(land_use):
    for rx, kind in _USE_WORDS:
        if land_use and rx.search(str(land_use).strip()):
            return kind
    return None


def no_building(a: dict) -> bool:
    """The county assesses land only: no building value and the land is the whole total."""
    land, total = _number(a.get("landval")), _number(a.get("parval"))
    try:
        bldg = float(a.get("improvval"))
    except (TypeError, ValueError):
        return False
    return bool(bldg == 0 and land and total and abs(land - total) <= 0.02 * total
                and not _number(a.get("structyear")))


def step_kind(listings: list, status: list, records: list | None = None) -> None:
    """Evidence tiers only. enrich_property_kind() as a whole also infers a house from a numbered
    street, land from a missing sqft and a default when nothing is known: those are guesses."""
    from foreclosure_scraper import enrichment_property_kind as pk
    for li, st, rec in zip(listings, status, records or [{}] * len(listings)):
        if li.property_kind_value() != PropertyKind.UNKNOWN.value:
            st["kind"] = "had"
            continue
        house = (li.living_sqft or 0) >= 400 and li.bedrooms
        for basis, kind in (
                ("from_description", pk._classify_from_text(li.description or "")),
                ("from_cama_building_type", pk._classify_from_cama_building_type(li)),
                ("from_land_use", pk._classify_from_land_use(li)),
                ("from_county_use", kind_from_use(li.land_use)),
                ("from_structure", PropertyKind.SINGLE_FAMILY if house else None),
                ("from_no_building_value", PropertyKind.LAND if no_building(rec) else None)):
            if kind:
                li.property_kind = kind
                li.raw["property_kind_basis"] = basis
                st["kind"] = "filled: " + basis
                break
        else:
            st["kind"] = "unknown: nothing on the row says what it is"


# --------------------------------------------------------------------------- federal layers

def census_batch(rows: list[tuple]) -> dict | None:
    """rows: (ref, street, city, state, zip). {ref: (matched address, exact, lat, lon)}; None on failure."""
    import httpx
    buf = io.StringIO()
    csv.writer(buf).writerows(rows)
    try:
        r = httpx.post(CENSUS_URL, data={"benchmark": "Public_AR_Current"},
                       files={"addressFile": ("a.csv", buf.getvalue(), "text/csv")}, timeout=600.0)
        if r.status_code != 200:
            return None
    except Exception:  # noqa: BLE001
        return None
    out = {}
    for row in csv.reader(io.StringIO(r.text)):
        if len(row) >= 6 and row[2] == "Match" and "," in row[5]:
            lon, lat = row[5].split(",")[:2]
            out[int(row[0])] = (row[4], row[3] == "Exact", float(lat), float(lon))
    return out


def accept_match(li, matched: str, exact: bool, lat: float, lon: float) -> tuple[str, str] | None:
    """(city, zip) when the match is this address: same house number and state, inside NC/SC, and
    for a non-exact match the row's own ZIP or city agrees."""
    parts = [p.strip() for p in matched.split(",")]
    if len(parts) < 4:
        return None
    street, city, state, zip5 = parts[0], parts[-3], parts[-2], parts[-1][:5]
    num = (li.street_address or "").split()[:1]
    if not num or street.split()[:1] != num or state != (li.state or "").upper():
        return None
    if not (NCSC_BOX[0] <= lat <= NCSC_BOX[1] and NCSC_BOX[2] <= lon <= NCSC_BOX[3]):
        return None
    zip_ok = bool(li.zip_code) and li.zip_code[:5] == zip5
    city_ok = bool(li.city) and li.city.strip().upper() == city.upper()
    if li.zip_code and not zip_ok and not city_ok:
        return None
    if not exact and not (zip_ok or city_ok):
        return None
    return city, zip5


def step_location(listings: list, status: list, *, offline: bool, shared: set, geocode=census_batch,
                  breaker: Counter) -> None:
    import resolve_parcel_from_address as rp
    want = []
    for i, (li, st) in enumerate(zip(listings, status)):
        if li.latitude is not None and li.longitude is not None:
            st["location"] = "had" if usable_point(li, shared) else \
                "unknown: the point on the row is a county seat, imprecise or shared fallback"
        elif li.source.split(".")[-1] in rp.DENY_SOURCES:
            st["location"] = "unknown: source street is not the property address"
        elif rp.parse_street(li.street_address)[0] is None:
            st["location"] = "unknown: no numbered street address"
        elif not (li.city or li.zip_code):
            st["location"] = "unknown: no city or ZIP to geocode with"
        else:
            want.append(i)
    for off in range(0, len(want), CENSUS_CHUNK):
        part = want[off:off + CENSUS_CHUNK]
        res = None
        if not offline and breaker["census"] < 3:
            res = geocode([(i, listings[i].street_address, listings[i].city or "",
                            listings[i].state or "", (listings[i].zip_code or "")[:5]) for i in part])
            breaker["census"] = breaker["census"] + 1 if res is None else 0
        for i in part:
            li, st = listings[i], status[i]
            if res is None:
                st["location"] = "unknown: geocoder not run (offline)" if offline else \
                    "unknown: geocoder request failed"
                st["retry"] = True
                continue
            got = res.get(i)
            ok = got and accept_match(li, *got)
            if not ok:
                st["location"] = "unknown: Census geocoder has no matching address"
                continue
            li.latitude, li.longitude = got[2], got[3]
            li.city = li.city or ok[0].title()
            li.zip_code = li.zip_code or ok[1]
            st["location"] = "filled: US Census geocoder"


async def fema_query(client, lat: float, lon: float) -> tuple[str, dict | None]:
    """('ok', attributes) | ('none', None) | ('failed', None) | ('refused', None)."""
    from foreclosure_scraper.enrichment_flood_zone import FLOOD_ZONES_LAYER, NFHL_URL
    try:
        r = await client.get(f"{NFHL_URL}/{FLOOD_ZONES_LAYER}/query", params={
            "geometry": json.dumps({"x": lon, "y": lat, "spatialReference": {"wkid": 4326}}),
            "geometryType": "esriGeometryPoint", "inSR": "4326",
            "spatialRel": "esriSpatialRelIntersects", "outFields": "FLD_ZONE,ZONE_SUBTY,SFHA_TF",
            "returnGeometry": "false", "f": "json"})
        if r.status_code in (403, 429):
            return "refused", None
        data = r.json() if r.status_code == 200 else {}
    except Exception:  # noqa: BLE001
        return "failed", None
    if "features" not in data:
        return "failed", None
    feats = [f.get("attributes") or {} for f in data["features"]]
    if not feats:
        return "none", None
    feats.sort(key=lambda a: a.get("SFHA_TF") != "T")      # the high-risk zone first
    return "ok", feats[0]


async def fema_many(points: list, breaker: Counter, query=fema_query) -> dict:
    import httpx
    out: dict = {}
    sem = asyncio.Semaphore(8)
    async with httpx.AsyncClient(timeout=20.0) as client:
        async def one(p):
            async with sem:
                if breaker["fema"] >= FAIL_STOP:
                    out[p] = ("failed", None)
                    return
                out[p] = res = await query(client, *p)
                if res[0] == "refused":
                    breaker["fema"] = FAIL_STOP
                elif res[0] == "failed":
                    breaker["fema"] += 1
                else:
                    breaker["fema"] = 0
        await asyncio.gather(*(one(p) for p in points))
    return out


def step_flood(listings: list, status: list, *, offline: bool, shared: set, breaker: Counter,
               query=fema_query) -> None:
    from foreclosure_scraper.enrichment_flood_zone import flood_zone_from_flood
    want = []
    for i, (li, st) in enumerate(zip(listings, status)):
        if li.raw.get("flood_zone"):
            st["flood"] = "had"
        elif li.latitude is None or li.longitude is None:
            st["flood"] = "unknown: no coordinates"
        elif not usable_point(li, shared):
            st["flood"] = "unknown: the row's point is not the property's location"
        else:
            want.append(i)
    pts = sorted({(listings[i].latitude, listings[i].longitude) for i in want})
    res = {} if offline or not pts else asyncio.run(fema_many(pts, breaker, query))
    for i in want:
        li, st = listings[i], status[i]
        kind, a = res.get((li.latitude, li.longitude), ("offline", None))
        if kind == "ok":
            block = flood_zone_from_flood({"zone": a.get("FLD_ZONE"), "subtype": a.get("ZONE_SUBTY"),
                                           "sfha_tf": a.get("SFHA_TF") == "T"})
            if not block:
                st["flood"] = "unknown: FEMA returned no zone code"
                continue
            block["source"] = "fema_nfhl"
            li.raw["flood_zone"] = block
            st["flood"] = "filled: FEMA NFHL zone " + block["zone"]
        elif kind == "none":
            st["flood"] = "unknown: none mapped by FEMA at this point"
        else:
            st["flood"] = "unknown: FEMA not run (offline)" if kind == "offline" else \
                "unknown: FEMA request failed"
            st["retry"] = True


def revalue(li) -> bool:
    from foreclosure_scraper.valuation import calc as vcalc, grading as vgrade
    try:
        c = vcalc.compute(li)
        g = vgrade.grade(li, c)
        li.raw["calc"] = vcalc.to_dict(c)
        li.raw["grade"] = vgrade.to_dict(g)
    except Exception:  # noqa: BLE001
        return False
    return True


# --------------------------------------------------------------------------- plan and write

def _enc(v):
    return json.loads(board_db._ENC.encode(v))


def plan_chunk(chunk: list, ro, *, offline: bool, shared: set, breaker: Counter, stamp: str,
               claimed: set, index_factory=None, geocode=census_batch, query=fema_query,
               county_ids: dict | None = None, points: dict | None = None, fit=None) -> list[dict]:
    """One plan entry per row: the changed fields and raw keys, nothing else."""
    rows, listings = [], []
    for lid, key, rec in chunk:
        try:
            li = Listing.model_validate(rec)
        except Exception:  # noqa: BLE001
            continue
        rows.append((lid, key, rec))
        listings.append(li)
    before = [li.model_dump(mode="json") for li in listings]
    status: list[dict] = [{} for _ in listings]
    for li, st in zip(listings, status):
        step_county(li, st)
    step_parcel(listings, status, ro, index_factory, county_ids)
    step_cache(listings, status)
    records = step_point(listings, status, points=points or {}, fit=fit)
    step_location(listings, status, offline=offline, shared=shared, geocode=geocode, breaker=breaker)
    step_kind(listings, status, records)
    step_flood(listings, status, offline=offline, shared=shared, breaker=breaker, query=query)

    plans = []
    for (lid, key, rec), li, old, st in zip(rows, listings, before, status):
        new = li.model_dump(mode="json")
        changed = [f for f in new if f != "raw" and new[f] != old[f]]
        identity = {f: new[f] for f in changed if f in IDENTITY_FIELDS}
        new_key = key
        if identity:
            new_key = li.dedupe_key()
            if new_key != key and (new_key in claimed or ro.execute(
                    "SELECT 1 FROM listings WHERE dedupe_key=? AND id<>? LIMIT 1",
                    (new_key, lid)).fetchone()):
                for f in identity:      # another row already is this property: report, never merge
                    changed.remove(f)
                st["duplicate_of_key"] = new_key
                if "parcel_id" in identity:
                    st["parcel"] += " (not written: another row already has this parcel)"
                identity, new_key = {}, key
            claimed.add(new_key)
        raw_new = {k: v for k, v in new["raw"].items() if old["raw"].get(k, DELETE_RAW_FIELD) != v}
        if any(f in VALUE_FIELDS for f in changed) and revalue(li):
            dumped = li.model_dump(mode="json")["raw"]
            raw_new.update({k: dumped[k] for k in ("calc", "grade")})
        st["at"] = stamp
        st.setdefault("retry", False)
        raw_new[KEY] = st
        orig_raw = rec.get("raw") or {}
        plans.append({
            "id": lid, "key": key, "source_url": rec.get("source_url"),
            "identity": identity, "fields": {f: new[f] for f in changed if f not in IDENTITY_FIELDS},
            "raw": raw_new, "status": st,
            "before": {f: rec.get(f) for f in changed},
            "raw_before": {k: orig_raw[k] for k in raw_new if k in orig_raw},
        })
    return plans


def undo_line(p: dict) -> str:
    return json.dumps({"id": p["id"], "key": p["key"], "source_url": p["source_url"],
                       "before": p["before"], "after": {**p["identity"], **p["fields"]},
                       "raw_before": p["raw_before"], "raw_after": p["raw"]}, default=str)


def write_plans(plans: list[dict], docs: Path, ro) -> Counter:
    from foreclosure_scraper.web_artifact import patch_rows_by_id, rekey_rows_by_id
    n: Counter = Counter()
    keys = {p["id"]: p["key"] for p in plans}
    ident = {p["id"]: {"_expect_key": p["key"], **p["identity"]} for p in plans if p["identity"]}
    skip: set = set()
    if ident:
        res = rekey_rows_by_id(ident, {"notes": "enrich_landed identity"}, docs, allow_same_key=True)
        n["identity rows written"] += res["applied"]
        n["identity refused (key held by another row)"] += res["collisions"]
        skip = set(res["collision_ids"])
        for lid in ident:
            keys[lid] = ro.execute("SELECT dedupe_key FROM listings WHERE id=?", (lid,)).fetchone()[0]
    patch = {p["id"]: {"_expect_key": keys[p["id"]], **p["fields"], "raw": p["raw"]}
             for p in plans if p["id"] not in skip}      # a late collision is retried next run
    res = patch_rows_by_id(patch, {"notes": "enrich_landed"}, docs)
    n["rows written"] += res["applied"]
    n["rows stale (changed since read)"] += res["stale"]
    return n


def still_applies(p: dict, rec: dict) -> dict:
    """The planned entry, keeping only what still holds the value the plan saw."""
    raw = rec.get("raw") or {}
    fields = {f: v for f, v in p["fields"].items() if rec.get(f) == p["before"].get(f)}
    identity = {f: v for f, v in p["identity"].items() if rec.get(f) == p["before"].get(f)}
    keep = {k: v for k, v in p["raw"].items()
            if raw.get(k, DELETE_RAW_FIELD) == p["raw_before"].get(k, DELETE_RAW_FIELD)}
    return {**p, "fields": fields, "identity": identity, "raw": keep}


def apply_plan(path: Path, ro, docs: Path, undo: Path, chunk: int = 2000) -> Counter:
    n: Counter = Counter()
    plans = [json.loads(line) for line in open(path)]
    for off in range(0, len(plans), chunk):
        part = plans[off:off + chunk]
        now = {i: (k, rec) for i, k, rec in load_chunk(ro, [p["id"] for p in part])}
        ready = []
        for p in part:
            k, rec = now.get(p["id"], (None, None))
            if k != p["key"]:
                n["left: row gone or key changed"] += 1
                continue
            ready.append(still_applies(p, rec))
        with open(undo, "a") as fh:
            fh.writelines(undo_line(p) + "\n" for p in ready)
            fh.flush()
            os.fsync(fh.fileno())
        n.update(write_plans(ready, docs, ro))
    return n


def run_undo(path: Path, ro, docs: Path, apply: bool) -> Counter:
    """Put back only what still holds the value this script wrote."""
    from foreclosure_scraper.web_artifact import patch_rows_by_id, rekey_rows_by_id
    n: Counter = Counter()
    for line in open(path):
        u = json.loads(line)
        r = ro.execute("SELECT dedupe_key, doc, shared_refs FROM listings WHERE id=?",
                       (u["id"],)).fetchone()
        d = board_db._Shared(ro).inflate(json.loads(r[1]), r[2]) if r else None
        if d is None or d.get("source_url") != u["source_url"]:
            n["left: row gone or renumbered"] += 1
            continue
        raw = d.get("raw") or {}
        fields = {f: u["before"][f] for f, v in u["after"].items() if d.get(f) == _enc(v)}
        raws = {k: u["raw_before"].get(k, DELETE_RAW_FIELD) for k, v in u["raw_after"].items()
                if k in raw and raw[k] == _enc(v)}
        if not fields and not raws:
            n["left: changed since or never written"] += 1
            continue
        n["to put back"] += 1
        if not apply:
            continue
        key = r[0]
        ident = {f: v for f, v in fields.items() if f in IDENTITY_FIELDS}
        if ident:
            res = rekey_rows_by_id({u["id"]: {"_expect_key": key, **ident}},
                                   {"notes": "enrich_landed undo"}, docs, allow_same_key=True)
            if not res["applied"]:
                n["identity not put back (refused)"] += 1
            key = ro.execute("SELECT dedupe_key FROM listings WHERE id=?", (u["id"],)).fetchone()[0]
        patch_rows_by_id({u["id"]: {"_expect_key": key, "raw": raws,
                                    **{f: v for f, v in fields.items() if f not in IDENTITY_FIELDS}}},
                         {"notes": "enrich_landed undo"}, docs)
    return n


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--since", default=DEFAULT_SINCE, help="first_seen on or after (YYYY-MM-DD)")
    ap.add_argument("--offline", action="store_true", help="skip the Census and FEMA calls")
    ap.add_argument("--redo", action="store_true", help="also rows already stamped")
    ap.add_argument("--unfilled", action="store_true",
                    help="also rows stamped before the parcel-point step existed")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--chunk", type=int, default=2000)
    ap.add_argument("--cache-dir", default="", help="parcel cache directory (default: this repo's)")
    ap.add_argument("--undo", default="")
    ap.add_argument("--save-plan", default="", help="dry run: also write the plan here")
    ap.add_argument("--plan", default="", help="apply a saved plan instead of recomputing")
    args = ap.parse_args(argv)

    db = board_db.db_path()
    if not db or not Path(db).exists():
        print("REFUSED: set BOARD_DB to the board database")
        return 2
    root = Path(db).resolve().parent
    docs = root / "docs"
    if args.cache_dir:
        pc.CACHE_DIR = Path(args.cache_dir)
    elif not pc.CACHE_DIR.exists():
        pc.CACHE_DIR = root / "data" / "parcel_cache"
    ro = sqlite3.connect(f"file:{db}?mode=ro", uri=True)

    from foreclosure_scraper.web_artifact import board_lock
    lock = board_lock(root, owner="enrich_landed") if args.apply else contextlib.nullcontext()
    with lock:
        if args.apply and not board_db.routes(docs):
            print("REFUSED: docs/ beside BOARD_DB is not routed to it:", docs)
            return 2
        if args.undo:
            n = run_undo(Path(args.undo), ro, docs, args.apply)
            print("APPLY" if args.apply else "DRY RUN", "undo", dict(n))
            return 0
        if args.apply:
            from _dq_common import assert_raw_keep
            assert_raw_keep([KEY, "parcel_from_address", "flood_zone", "property_kind_basis", "owner_mailing"])
        stamp = datetime.now(timezone.utc).isoformat(timespec="microseconds")
        undo_path = root / "data" / "undo" / f"enrich_landed_undo_{stamp[:19].replace(':', '')}.jsonl"
        if args.plan:
            if not args.apply:
                print("REFUSED: --plan is for --apply")
                return 2
            undo_path.parent.mkdir(parents=True, exist_ok=True)
            print("APPLY plan", dict(apply_plan(Path(args.plan), ro, docs, undo_path)))
            print("undo file:", undo_path)
            return 0
        ids, points = select_rows(ro, args.since, args.redo, args.limit, args.unfilled)
        shared = shared_points(points)
        print(f"rows landed since {args.since} still to enrich: {len(ids):,} "
              f"(parcel caches: {pc.CACHE_DIR})")
        undo = None
        if args.apply and ids:
            undo = undo_path
            undo.parent.mkdir(parents=True, exist_ok=True)
        import fetch_parcel_points as fpp
        import location_fill as lf
        from foreclosure_scraper import geo_fit
        answers_file = root / "data" / "parcel_points.jsonl"
        if ids and not args.offline:
            sent = fpp.fetch_missing(point_targets(ro, ids), answers_file)
            print(f"parcel layer requests: {sent:,}", flush=True)
        answers = lf.read_points(answers_file)
        try:
            fit = geo_fit.load(root / "data")
        except FileNotFoundError:
            fit = None
            print("no county polygons under data/census: parcel points are not used")
        saved = open(args.save_plan, "w") if args.save_plan and not args.apply else None
        counts: dict[str, Counter] = {}
        fills: Counter = Counter()
        written: Counter = Counter()
        breaker: Counter = Counter()
        claimed: set = set()
        county_ids: dict = {}
        for off in range(0, len(ids), args.chunk):
            plans = plan_chunk(load_chunk(ro, ids[off:off + args.chunk]), ro, offline=args.offline,
                               shared=shared, breaker=breaker, stamp=stamp, claimed=claimed,
                               county_ids=county_ids, points=answers, fit=fit)
            if saved:
                saved.writelines(json.dumps(p, default=str) + "\n" for p in plans)
            for p in plans:
                for step, v in p["status"].items():
                    if step not in ("at", "retry", "duplicate_of_key"):
                        counts.setdefault(step, Counter())[v] += 1
                fills.update(list(p["identity"]) + list(p["fields"]))
            if undo:
                with open(undo, "a") as fh:
                    fh.writelines(undo_line(p) + "\n" for p in plans)
                    fh.flush()
                    os.fsync(fh.fileno())
                written.update(write_plans(plans, docs, ro))
            print(f"  {min(off + args.chunk, len(ids)):,}/{len(ids):,}", flush=True)

    if saved:
        saved.close()
        print("plan:", args.save_plan)
    print("APPLY" if args.apply else "DRY RUN (nothing written)")
    for step, c in counts.items():
        print(f"{step}:")
        for v, k in c.most_common():
            print(f"  {k:>8,}  {v}")
    print("fields filled:", dict(fills.most_common()))
    if undo:
        print("written:", dict(written))
        print("undo file:", undo)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
