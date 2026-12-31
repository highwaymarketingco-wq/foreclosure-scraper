#!/usr/bin/env python3
"""FEMA flood zone for HOT/WARM rows that have a map point and none yet (burndown R45).

    python scripts/hw_flood_zone.py plan --board B --cache C --out F [--points P]   board read only
    python scripts/hw_flood_zone.py apply --plan F [--apply]                        dry run by default
    python scripts/hw_flood_zone.py undo --undo F [--apply]                          dry run by default
    python scripts/hw_flood_zone.py answers --answers A --points P --out F           board read only

`answers` turns zones another machine already fetched ({"key", "flood_zone" with lat and lon}) into
a plan for `apply`, for rows of every tier. The same holds apply: an answer is used only when it was
read at the point this script would have asked for the row.

`plan` asks the FEMA National Flood Hazard Layer (free, public) once per distinct point, three at a
time, and keeps every answer in --cache so a second run asks only for what is new. --points adds the
parcel centroids of fetch_parcel_points.py for rows that have no point yet; such an entry is applied
only once the row holds that point. A shared, approximate or county-seat point is never asked. A
point outside every mapped polygon is stored as "none mapped", with no in/out claim.
"""
from __future__ import annotations

import argparse
import contextlib
import json
import re
import sqlite3
import sys
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

import httpx

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))
sys.path.insert(0, str(REPO / "scripts"))

from _dq_common import norm_county  # noqa: E402
from enrich_landed import shared_points  # noqa: E402
from foreclosure_scraper import board_db, geo_fit, parcel_cache as pc  # noqa: E402
from foreclosure_scraper.enrichment_flood import FEMA_NFHL_LAYER  # noqa: E402
from foreclosure_scraper.enrichment_flood_zone import flood_zone_from_flood  # noqa: E402
from foreclosure_scraper.enrichment_geocode import imprecise_point_flag, is_county_seat_point  # noqa: E402
from foreclosure_scraper.rested_hosts import is_rested  # noqa: E402
from apply_census_geocode import street_tokens  # noqa: E402

UA = {"User-Agent": "public-records-research"}
WORKERS = 3
PACE_S = 0.4
CENTROID_BASIS = "parcel centroid: the row's own map point is shared, approximate or over 2 km away"
INTERPOLATED_BASIS = "Census street-interpolated point, median 57 m off the parcel: approximate"
NONE_MAPPED = {"in_sfha": None, "zone": "none mapped", "flood_risk": "unknown",
               "zone_description": "No FEMA flood map polygon at this point", "source": "fema_nfhl"}


PROVENANCE_RAW = ("parcel_from_geo", "resolved_from_name", "name_resolution",
                  "lis_pendens_resolution", "parcel_resolution", "parcel_from_address")


def key_of(lat, lon) -> tuple[float, float]:
    return (round(float(lat), 4), round(float(lon), 4))


class Refused(RuntimeError):
    pass


def ask(client, lat: float, lon: float) -> dict | None:
    """The FEMA attributes at a point, {} when no polygon covers it, None when not answered."""
    time.sleep(PACE_S)
    try:
        r = client.get(FEMA_NFHL_LAYER, params={
            "geometry": f"{lon},{lat}", "geometryType": "esriGeometryPoint", "inSR": "4326",
            "spatialRel": "esriSpatialRelIntersects", "outFields": "FLD_ZONE,ZONE_SUBTY,SFHA_TF,STATIC_BFE",
            "returnGeometry": "false", "f": "json"}, timeout=30.0)
        if r.status_code in (401, 403, 429):
            raise Refused(f"FEMA refused: HTTP {r.status_code}")
        if r.status_code != 200:
            return None
        data = r.json()
    except (httpx.HTTPError, ValueError):
        return None
    if "features" not in data:
        return None
    feats = [f.get("attributes") or {} for f in data["features"]]
    if not feats:
        return {}
    # the high-risk polygon wins where two overlap
    return next((a for a in feats if str(a.get("SFHA_TF") or "").upper() == "T"), feats[0])


def blocks(a: dict) -> dict:
    """The raw patch for one FEMA answer."""
    zone = str(a.get("FLD_ZONE") or "").strip()
    if not zone:
        return {"flood_zone": dict(NONE_MAPPED)}
    sfha = str(a.get("SFHA_TF") or "").upper() == "T"
    flood = {"zone": zone, "subtype": a.get("ZONE_SUBTY"), "sfha_tf": sfha, "in_sfha": sfha,
             "static_bfe": a.get("STATIC_BFE") if (a.get("STATIC_BFE") or -9999) > -9999 else None}
    fz = flood_zone_from_flood(flood)
    return {"flood": flood, "flood_zone": fz} if fz else {"flood": flood}


def far_from_parcel(lat, lon, parcel, limit_deg: float = 0.02) -> bool:
    """The row's point is over about 2 km from its own parcel's centroid: no zone is read from it."""
    return bool(parcel) and max(abs(lat - parcel[0]), abs(lon - parcel[1])) > limit_deg


def read_points(path: str | None) -> dict:
    out = {}
    if path and Path(path).is_file():
        for line in open(path):
            e = json.loads(line)
            if e.get("answer"):
                out[(e["state"], e["county"], e["id"])] = (e["answer"]["lat"], e["answer"]["lon"])
    return out


def read_records(path: str | None) -> dict:
    """The parcel record's attributes per key (NC only carries owner and situs)."""
    out = {}
    if path and Path(path).is_file():
        for line in open(path):
            e = json.loads(line)
            if (e.get("answer") or {}).get("attrs"):
                out[(e["state"], e["county"], e["id"])] = e["answer"]["attrs"]
    return out


def own_parcel(attrs: dict | None, owner, street, raw: dict) -> bool:
    """The parcel record is this row's property (same owner or numbered street) and the row's
    parcel number was not inferred from a name or a point."""
    from address_fill_dry_run import parcel_id_provenance_block
    from fetch_parcel_points import corroborated
    if not attrs or parcel_id_provenance_block(raw):
        return False
    return corroborated({"attributes": attrs}, str(owner or ""), str(street or ""))


def targets(board: str, points: dict, fit, records: dict | None = None,
            census_points: bool = False, keys: set | None = None,
            census: set = frozenset()) -> tuple[list, Counter]:
    """Rows to fill with the point to read each at. HOT/WARM, or with `keys` any row holding one."""
    con = sqlite3.connect(f"file:{board}?mode=ro", uri=True, timeout=60)
    cols = ",".join(f"json_extract(doc,'$.{k}')" for k in
                    ("latitude", "longitude", "raw.geo_imprecise", "raw.geocoded_by_name",
                     "raw.flood_zone", "raw.flood", "owner_name", "street_address",
                     *("raw." + k for k in PROVENANCE_RAW)))
    query = f"select id,dedupe_key,state,county,parcel_id,{cols} from listings"
    if keys is None:
        rows = con.execute(query + " where json_extract(doc,'$.raw.distress_stack.tier') "
                           "in ('HOT','WARM')").fetchall()
        on_map = [(r[5], r[6]) for r in rows]
    else:       # a point is shared when the whole board crowds it, not only the rows answered
        on_map, rows = [], []
        for r in con.execute(query):
            on_map.append((r[5], r[6]))
            if r[1] in keys:
                rows.append(r)
    shared = shared_points([p for p in on_map if p[0] is not None and p[1] is not None])
    out, why = [], Counter()
    records = records or {}

    def at_parcel(k, lid, key, state, county, owner, street, prov) -> bool:
        """Queue the row to be read at its own parcel's centroid."""
        got = points.get(k)
        blocks_ = {n: json.loads(v) if str(v)[:1] in "{[" else v
                   for n, v in zip(PROVENANCE_RAW, prov) if v is not None}
        if not got or not own_parcel(records.get(k), owner, street, blocks_) \
                or fit.in_county(state, norm_county(county), *got) is not True:
            return False
        out.append({"id": lid, "key": key, "point": None, "at": list(got)})
        why["read at the row's own parcel centroid"] += 1
        return True

    def confirmed_by_parcel(k, lat, lon, county, owner, street, prov) -> bool:
        """The row's own parcel centroid lies within about 100 m of the point."""
        got = points.get(k)
        blocks_ = {n: json.loads(v) if str(v)[:1] in "{[" else v
                   for n, v in zip(PROVENANCE_RAW, prov) if v is not None}
        return bool(got) and own_parcel(records.get(k), owner, street, blocks_) \
            and not far_from_parcel(lat, lon, got, 0.001)

    for lid, key, state, county, pid, lat, lon, gi, gbn, fz, flood, owner, street, *prov in rows:
        if fz:
            why["already has a flood zone"] += 1
            continue
        if flood:
            mirrored = flood_zone_from_flood(json.loads(flood))
            if mirrored:
                out.append({"id": lid, "key": key, "point": None, "raw": {"flood_zone": mirrored}})
                why["copied from the flood block held"] += 1
                continue
        raw = {}
        for k, v in (("geo_imprecise", gi), ("geocoded_by_name", gbn)):
            if v is not None:
                try:
                    raw[k] = json.loads(v)
                except (TypeError, ValueError):
                    raw[k] = v
        k = (str(state).upper(), norm_county(county), pc._norm_id(pid))
        where = (lid, key, state, county, owner, street, prov)
        if lat is None or lon is None:
            got = points.get(k)
            if not got:
                why["no map point"] += 1
                continue
            lat, lon = got
        elif far_from_parcel(lat, lon, points.get(k)):
            if not at_parcel(k, *where):
                why["map point is far from the row's parcel"] += 1
            continue
        elif (imprecise_point_flag(raw) or is_county_seat_point(lat, lon)
              or (round(lat, 5), round(lon, 5)) in shared):
            if at_parcel(k, *where):
                continue
            own = (census_points and raw.get("geo_imprecise") == "census_interpolated"
                   and (round(lat, 5), round(lon, 5)) not in shared)
            if not own or fit.in_county(state, norm_county(county), lat, lon) is not True:
                why["map point is shared or approximate"] += 1
                continue
            out.append({"id": lid, "key": key, "point": [lat, lon], "basis": INTERPOLATED_BASIS})
            continue
        if fit.in_county(state, norm_county(county), lat, lon) is not True:
            why["map point is not inside the row's county"] += 1
            continue
        if street_estimate(lat, lon, census) and not confirmed_by_parcel(k, lat, lon, *where[3:]):
            if at_parcel(k, *where):
                continue
            if not census_points:
                why["map point is a street estimate no parcel confirms"] += 1
                continue
            out.append({"id": lid, "key": key, "point": [lat, lon], "basis": INTERPOLATED_BASIS})
            continue
        out.append({"id": lid, "key": key, "point": [lat, lon]})
    return out, why


def plan(a) -> int:
    rows, why = targets(a.board, read_points(a.points), geo_fit.load(Path(a.data)),
                        read_records(a.points), a.census_points, census=census_answers(a.data))
    cache: dict = {}
    cpath = Path(a.cache)
    if cpath.is_file():
        for line in open(cpath):
            e = json.loads(line)
            cache[tuple(e["q"])] = e["a"]
    want = sorted({key_of(*p) for r in rows if (p := r.get("at") or r["point"])} - set(cache))
    print(f"{len(rows):,} rows to fill, {len(want):,} new points to ask", flush=True)
    host = "hazards.fema.gov"
    if want and not a.offline and not is_rested(host):
        cpath.parent.mkdir(parents=True, exist_ok=True)
        misses = 0
        with httpx.Client(headers=UA) as client, open(cpath, "a") as f, \
                ThreadPoolExecutor(WORKERS) as pool:
            for off in range(0, len(want), 150):
                part = want[off:off + 150]
                try:
                    got = list(pool.map(lambda q: ask(client, *q), part))
                except Refused as exc:
                    print(f"{exc}; stopping", flush=True)
                    break
                for q, ans in zip(part, got):
                    if ans is not None:
                        cache[q] = ans
                        f.write(json.dumps({"q": q, "a": ans}) + "\n")
                f.flush()
                misses = misses + 1 if sum(x is None for x in got) > len(part) // 2 else 0
                if misses >= 3:
                    print("FEMA stopped answering; run again later", flush=True)
                    break
                print(f"{off + len(part):,}/{len(want):,}", flush=True)
    out = Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    zones = Counter()
    with open(out, "w") as f:
        for r in rows:
            p = r.get("at") or r["point"]
            if p:
                q = key_of(*p)
                if q not in cache:
                    why["point not answered yet"] += 1
                    continue
                r["raw"] = blocks(cache[q])
                basis = CENTROID_BASIS if r.get("at") else r.get("basis")
                if basis:
                    for name in ("flood_zone", "flood"):
                        if r["raw"].get(name):
                            r["raw"][name]["point_basis"] = basis
            zones[(r["raw"].get("flood_zone") or r["raw"].get("flood"))["zone"]] += 1
            f.write(json.dumps(r) + "\n")
    print(json.dumps({"rows_in_plan": sum(zones.values()), "zones": dict(zones.most_common()),
                      "notes": dict(why)}, indent=1))
    return 0


def answer_blocks(fz: dict) -> dict:
    """The raw patch for one fetched answer, in the shape `plan` writes: raw["flood"] with the FEMA
    subtype (the dashboard badge reads it) and the flood_zone the run's tail mirrors from it. A
    point outside every polygon makes no in/out claim."""
    if not fz.get("zone"):
        return {"flood_zone": {**NONE_MAPPED, "checked": fz.get("checked")}}
    return blocks({"FLD_ZONE": fz["zone"], "ZONE_SUBTY": fz.get("zone_description") or None,
                   "SFHA_TF": "T" if fz.get("in_sfha") else "F"})


def census_answers(data: str) -> set:
    """Every point the Census batch geocoder returned (data/geocode_*/results.jsonl)."""
    out = set()
    for path in Path(data).glob("geocode_*/results.jsonl"):
        for line in open(path):
            e = json.loads(line)
            if e.get("lat") is not None and e.get("lon") is not None:
                out.add((round(float(e["lat"]), 6), round(float(e["lon"]), 6)))
    return out


def decimals(x) -> int:
    text = repr(float(x))
    return len(text.split(".")[1]) if "." in text else 0


def street_estimate(lat, lon, census: set) -> bool:
    """The point is, or is written like, a Census street-interpolated answer (10 to 12 decimals;
    40,808 of 40,812 answers held have 11 or 12). Most such rows carry no flag."""
    return (round(float(lat), 6), round(float(lon), 6)) in census \
        or 10 <= max(decimals(lat), decimals(lon)) <= 12


def street_name(street) -> tuple:
    """Every word of the street line after its house number, suffix and direction spelled alike."""
    words = list(street_tokens(street))
    while words and re.fullmatch(r"\d+[A-Z]?([-/]\d+[A-Z]?)?|0+", words[0]):
        words.pop(0)
    return tuple(words)


def rough_points(board: str, ids: dict) -> dict:
    """Ids whose point is visibly rough, with why: rounded to whole arc-minutes (up to 900 m off),
    or a national listing or court row with no house number to have been placed from."""
    out: dict = {}
    con = sqlite3.connect(f"file:{board}?mode=ro", uri=True, timeout=60)
    for lid, source, street in con.execute(
            "select id,source,json_extract(doc,'$.street_address') from listings"):
        if lid not in ids:
            continue
        if all(abs(v * 60 - round(v * 60)) <= 0.0031 for v in ids[lid]):   # written to 4 decimals
            out[lid] = "map point is rounded to a whole arc-minute"
        elif str(source or "").startswith("national.") and not re.match(r"\s*\d", str(street or "")):
            out[lid] = "listing has no house number to place its point from"
    return out


def mixed_street_points(board: str, ids: dict) -> set:
    """Ids (of `ids`: id -> point) whose point, to about 11 m, carries different street names on any
    board rows."""
    wanted = {key_of(*p) for p in ids.values()}
    names: dict = {}
    con = sqlite3.connect(f"file:{board}?mode=ro", uri=True, timeout=60)
    for lat, lon, street in con.execute(
            "select json_extract(doc,'$.latitude'),json_extract(doc,'$.longitude'),"
            "json_extract(doc,'$.street_address') from listings"):
        if lat is None or lon is None or key_of(lat, lon) not in wanted:
            continue
        name = street_name(street)
        if name:
            names.setdefault(key_of(lat, lon), set()).add(name)
    return {i for i, p in ids.items() if len(names.get(key_of(*p), ())) > 1}


def answered_at(fz: dict, point) -> bool:
    lat, lon = fz.get("lat"), fz.get("lon")
    return lat is not None and lon is not None and key_of(lat, lon) == key_of(*point)


def answers_plan(a) -> int:
    held: dict = {}
    for line in open(a.answers):
        e = json.loads(line)
        held[e["key"]] = e["flood_zone"]
    rows, why = targets(a.board, read_points(a.points), geo_fit.load(Path(a.data)),
                        read_records(a.points), a.census_points, keys=set(held),
                        census=census_answers(a.data))
    on_point = {r["id"]: r["point"] for r in rows if r.get("point")}
    mixed = mixed_street_points(a.board, on_point)
    rough = rough_points(a.board, on_point)
    out = Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    zones = Counter()
    with open(out, "w") as f:
        for r in rows:
            p = r.get("at") or r["point"]
            if p:
                fz = held[r["key"]]
                if fz.get("source") != "fema_nfhl" or not answered_at(fz, p):
                    why["answer was read at another point"] += 1
                    continue
                basis = CENTROID_BASIS if r.get("at") else r.get("basis")
                if not r.get("at") and r["id"] in rough:
                    why[rough[r["id"]]] += 1
                    continue
                if not r.get("at") and r["id"] in mixed:
                    why["map point carries different street names"] += 1
                    continue
                r["raw"] = answer_blocks(fz)
                if basis:
                    for block in r["raw"].values():
                        block["point_basis"] = basis
            zones[(r["raw"].get("flood_zone") or r["raw"].get("flood"))["zone"]] += 1
            f.write(json.dumps(r) + "\n")
    print(json.dumps({"answers": len(held), "rows_in_plan": sum(zones.values()),
                      "zones": dict(zones.most_common()), "notes": dict(why)}, indent=1))
    return 0


def still_applies(entry: dict, rec: dict, fit=None) -> str | None:
    """Why a planned entry may not be written onto the row as it stands now."""
    raw = rec.get("raw") or {}
    if raw.get("flood_zone"):
        return "row has a flood zone now"
    if "flood" in entry.get("raw", {}) and raw.get("flood") and (entry["point"] or entry.get("at")):
        return "row has a flood block now"
    if entry["point"]:
        lat, lon = rec.get("latitude"), rec.get("longitude")
        if lat is None or lon is None:
            return "row has no point yet (apply the location fill first)"
        if key_of(lat, lon) != key_of(*entry["point"]):
            return "row's point changed"
        approximate_planned = any((b or {}).get("point_basis") == INTERPOLATED_BASIS
                                  for b in entry.get("raw", {}).values() if isinstance(b, dict))
        if (imprecise_point_flag(raw) and not approximate_planned) or is_county_seat_point(lat, lon):
            return "row's point is now marked approximate"
        if fit is not None and fit.in_county(rec.get("state"), norm_county(rec.get("county")), lat, lon) is not True:
            return "row's point is not inside its county"
    return None


def apply(a) -> int:
    db = board_db.db_path()
    if not db or not Path(db).exists():
        print("REFUSED: set BOARD_DB to the board database")
        return 2
    root = Path(db).resolve().parent
    from foreclosure_scraper.web_artifact import board_lock, patch_rows_by_id
    if a.apply and not board_db.routes(str(root / "docs")):
        print("REFUSED: docs/ beside BOARD_DB is not routed to it")
        return 2
    lock = board_lock(root, owner="hw_flood", exclusive=True) if a.apply else contextlib.nullcontext()
    undo = root / "data" / "undo" / f"hw_flood_{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}.jsonl"
    counts: Counter = Counter()
    ro = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=60)
    with open(a.plan) as f:
        items = [json.loads(x) for x in f]
    fit = geo_fit.load(Path(a.data))
    with lock:
        if a.apply:
            undo.parent.mkdir(parents=True, exist_ok=True)
        for off in range(0, len(items), 5000):
            patches, lines = {}, []
            for e in items[off:off + 5000]:
                got = ro.execute("select dedupe_key,doc from listings where id=?", (e["id"],)).fetchone()
                if not got or got[0] != e["key"]:
                    counts["skipped: row gone or key changed"] += 1
                    continue
                rec = json.loads(got[1])
                why = still_applies(e, rec, fit)
                if why:
                    counts["skipped: " + why] += 1
                    continue
                old = {k: (rec.get("raw") or {}).get(k) for k in e["raw"]}
                lines.append(json.dumps({"id": e["id"], "key": e["key"], "old": old, "new": e["raw"]}) + "\n")
                patches[e["id"]] = {"_expect_key": e["key"], "raw": e["raw"]}
            counts["rows to write"] += len(patches)
            if a.apply and patches:
                with open(undo, "a") as u:
                    u.writelines(lines)
                res = patch_rows_by_id(patches, {"notes": "hw_flood_zone"}, str(root / "docs"))
                counts.update({k: int(res.get(k) or 0) for k in ("applied", "stale", "not_found")})
    print(json.dumps(dict(counts), indent=1))
    print(f"undo file: {undo}" if a.apply else "dry run: nothing written (add --apply)")
    return 0


def undo_patches(ro, items: list, counts: Counter) -> dict:
    """Old values back, only for keys that still hold what the apply wrote."""
    patches = {}
    for e in items:
        got = ro.execute("select dedupe_key,doc from listings where id=?", (e["id"],)).fetchone()
        if not got or got[0] != e["key"]:
            counts["left: row gone or key changed"] += 1
            continue
        raw = json.loads(got[1]).get("raw") or {}
        back = {k: board_db.DELETE_RAW_FIELD if v is None else v
                for k, v in e["old"].items() if raw.get(k) == e["new"].get(k)}
        if len(back) < len(e["old"]):
            counts["left: value changed since the apply"] += 1
        if back:
            patches[e["id"]] = {"_expect_key": e["key"], "raw": back}
    return patches


def undo(a) -> int:
    db = board_db.db_path()
    if not db or not Path(db).exists():
        print("REFUSED: set BOARD_DB to the board database")
        return 2
    root = Path(db).resolve().parent
    from foreclosure_scraper.web_artifact import board_lock, patch_rows_by_id
    with open(a.undo) as f:
        items = [json.loads(x) for x in f]
    if not board_db.routes(str(root / "docs")):
        print("REFUSED: docs/ beside BOARD_DB is not routed to it")
        return 2
    total: Counter = Counter()
    lock = board_lock(root, owner="hw_flood_undo", exclusive=True) if a.apply else contextlib.nullcontext()
    with lock:
        ro = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=60)
        for off in range(0, len(items), 5000):
            patches = undo_patches(ro, items[off:off + 5000], total)
            total["rows to restore"] += len(patches)
            if not patches or not a.apply:
                continue
            res = patch_rows_by_id(patches, {"notes": "hw_flood_zone undo"}, str(root / "docs"))
            total.update({k: int(res.get(k) or 0) for k in ("applied", "stale", "not_found")})
    print(dict(total))
    if not a.apply:
        print("dry run: nothing written (add --apply)")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("plan")
    p.add_argument("--board", default=str(REPO / "board.db"))
    p.add_argument("--cache", default=str(REPO / "data" / "flood_zone_cache.jsonl"))
    p.add_argument("--out", default=str(REPO / "data" / "hw_flood_plan.jsonl"))
    p.add_argument("--points")
    p.add_argument("--census-points", action="store_true",
                   help="also ask at Census street-interpolated points; the zone is marked approximate")
    p.add_argument("--data", default=str(REPO / "data"))
    p.add_argument("--offline", action="store_true")
    n = sub.add_parser("answers")
    n.add_argument("--answers", required=True)
    n.add_argument("--board", default=str(REPO / "board.db"))
    n.add_argument("--out", default=str(REPO / "data" / "flood_answers_plan.jsonl"))
    n.add_argument("--points")
    n.add_argument("--census-points", action="store_true")
    n.add_argument("--data", default=str(REPO / "data"))
    q = sub.add_parser("apply")
    q.add_argument("--plan", required=True)
    q.add_argument("--data", default=str(REPO / "data"))
    q.add_argument("--apply", action="store_true")
    u = sub.add_parser("undo")
    u.add_argument("--undo", required=True)
    u.add_argument("--apply", action="store_true")
    a = ap.parse_args(argv)
    return {"plan": plan, "answers": answers_plan, "apply": apply, "undo": undo}[a.cmd](a)


if __name__ == "__main__":
    raise SystemExit(main())
