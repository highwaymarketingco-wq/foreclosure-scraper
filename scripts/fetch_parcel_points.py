#!/usr/bin/env python3
"""Parcel centroids (and NC situs facts) by parcel id from free public parcel layers (R44, R25, R48,
R29). Never reads anything but the board's ids, never writes the board.

NC: NC OneMap statewide parcels, 50 parcel numbers per request (centroid, situs street / city / ZIP,
year built, sale date, land and building value). SC: the county's own open layer from
parcel_cache.resolve_layer_cfg, paged by object id (centroid only); a county with no open layer is
left out. Serial and paced, a refusal (401/403/429) rests that host, three failures rest it too.
Answers append to the output file, so a second run only asks for what is missing.

    python scripts/fetch_parcel_points.py --board board.db --out data/parcel_points.jsonl [--count]

location_fill.py plan --points FILE folds the answers in (fill only, dry run first).
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import time
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

import httpx

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))
sys.path.insert(0, str(REPO / "scripts"))

from _dq_common import county_in_state, norm_county  # noqa: E402
from address_fill_dry_run import parcel_id_provenance_block  # noqa: E402
from fill_address_from_parcel import has_house_number  # noqa: E402
from foreclosure_scraper import parcel_cache as pc  # noqa: E402
from foreclosure_scraper.enrichment_land_buildability import NC1MAP_PARCELS_URL  # noqa: E402
from foreclosure_scraper.rested_hosts import is_rested  # noqa: E402

UA = {"User-Agent": "public-records-research"}
PACE_S = 1.5
NC_BATCH = 50
SC_BATCH = 400
CONFLICT_DEG = 0.005  # about 500 m: one parcel number naming two places answers nothing
NC_FIELDS = "parno,altparno,ownname,siteadd,scity,szip,saledate,structyear,landval,improvval,parval"
PROVENANCE_RAW = ("parcel_from_geo", "resolved_from_name", "name_resolution",
                  "lis_pendens_resolution", "parcel_resolution", "parcel_from_address")


class Rest(RuntimeError):
    pass


class Source:
    def __init__(self, client, pace: float = PACE_S):
        self.client, self.pace, self.requests = client, pace, 0
        self.fails: dict = defaultdict(int)
        self.rested: set = set()

    def query(self, url: str, data: dict) -> dict:
        host = urlsplit(url).netloc
        if host in self.rested or is_rested(host):
            raise Rest(f"{host} rests")
        time.sleep(self.pace)
        self.requests += 1
        body = None
        try:
            r = self.client.post(url, data={**data, "f": "json"}, timeout=90)
            if r.status_code in (401, 403, 429):
                self.rested.add(host)
                raise Rest(f"{host} refused: HTTP {r.status_code}")
            if r.status_code == 200:
                body = r.json()
        except (httpx.HTTPError, ValueError):
            body = None
        err = (body or {}).get("error") if isinstance(body, dict) else None
        if err and err.get("code") in (401, 403, 498, 499):
            self.rested.add(host)
            raise Rest(f"{host} needs a token or refused")
        if not isinstance(body, dict) or err:
            self.fails[host] += 1
            if self.fails[host] >= 3:
                self.rested.add(host)
                raise Rest(f"{host}: three failures")
            return {}
        return body


def centroid(rings: list) -> tuple[float, float] | None:
    """(lat, lon) of the largest ring's area centroid."""
    best = None
    for ring in rings or []:
        if len(ring) < 3:
            continue
        x0, y0 = ring[0][0], ring[0][1]
        a = cx = cy = 0.0
        for (x1, y1, *_), (x2, y2, *_) in zip(ring, ring[1:] + ring[:1]):
            x1, y1, x2, y2 = x1 - x0, y1 - y0, x2 - x0, y2 - y0
            cross = x1 * y2 - x2 * y1
            a += cross
            cx += (x1 + x2) * cross
            cy += (y1 + y2) * cross
        if abs(a) < 1e-14:
            pt = (sum(p[1] for p in ring) / len(ring), sum(p[0] for p in ring) / len(ring))
        else:
            pt = (y0 + cy / (3 * a), x0 + cx / (3 * a))
        if best is None or abs(a) > best[0]:
            best = (abs(a), pt)
    if not best:
        return None
    lat, lon = best[1]
    if not (31.9 <= lat <= 36.7 and -84.4 <= lon <= -75.3):  # NC and SC only
        return None
    return round(lat, 6), round(lon, 6)


def answer(feats: list) -> dict | None:
    """One answer from every feature carrying a parcel number; None when they are far apart."""
    pts = [(centroid((f.get("geometry") or {}).get("rings")), f.get("attributes") or {}) for f in feats]
    pts = [p for p in pts if p[0]]
    if not pts:
        return None
    lats, lons = [p[0][0] for p in pts], [p[0][1] for p in pts]
    if max(lats) - min(lats) > CONFLICT_DEG or max(lons) - min(lons) > CONFLICT_DEG:
        return None
    attrs = {}
    for k in pts[0][1]:
        vals = {str(a.get(k)).strip() for _, a in pts if a.get(k) not in (None, "") and str(a.get(k)).strip()}
        if len(vals) == 1:
            attrs[k.lower()] = next(a[k] for _, a in pts if str(a.get(k)).strip() in vals)
    sd = attrs.get("saledate")
    if isinstance(sd, (int, float)):
        try:
            attrs["saledate"] = datetime.fromtimestamp(sd / 1000, timezone.utc).date().isoformat()
        except (ValueError, OverflowError, OSError):
            attrs.pop("saledate")
    return {"lat": pts[0][0][0], "lon": pts[0][0][1], "attrs": attrs}


def targets(board: Path) -> dict:
    """{(state, county): {normalized id: the id as the row spells it}} for HOT/WARM rows with a gap."""
    con = sqlite3.connect(f"file:{board}?mode=ro", uri=True, timeout=60)
    cols = ",".join(f"json_extract(doc,'$.{k}')" for k in
                    ("latitude", "zip_code", "city", "year_built", "street_address", "listing_type",
                     "raw.value_split"))
    raws = ",".join(f"json_extract(doc,'$.raw.{k}')" for k in PROVENANCE_RAW)
    out: dict = defaultdict(dict)
    q = (f"select state,county,parcel_id,{cols},{raws} from listings where "
         "json_extract(doc,'$.raw.distress_stack.tier') in ('HOT','WARM') and coalesce(parcel_id,'')<>''")
    for row in con.execute(q):
        state, county, pid = str(row[0] or "").upper(), norm_county(row[1]), str(row[2]).strip()
        lat, zp, city, year, street, ltype, split = row[3:10]
        gap = lat is None or (state == "NC" and (not zp or not city or not year or not split
                                                 or not has_house_number(street)))
        if not gap or ltype == "tax_sale_overage" or not county_in_state(county, state):
            continue
        n = pc._norm_id(pid)
        if len(n) < 5 or not n.strip("0"):
            continue
        raw = {}
        for k, v in zip(PROVENANCE_RAW, row[10:]):
            if v is None:
                continue
            try:
                raw[k] = json.loads(v) if isinstance(v, str) and v[:1] in "{[" else v
            except ValueError:
                raw[k] = v
        if parcel_id_provenance_block(raw):
            continue
        out[(state, county)][n] = pid
    return out


def run_nc(src: Source, county: str, ids: dict, write) -> None:
    items = [(n, p) for n, p in sorted(ids.items()) if "'" not in p]
    for i in range(0, len(items), NC_BATCH):
        part = dict(items[i:i + NC_BATCH])
        quoted = ",".join(f"'{p}'" for p in part.values())
        name = county.replace("'", "''")
        body = src.query(NC1MAP_PARCELS_URL, {
            "where": f"cntyname='{name}' AND parno IN ({quoted})", "outFields": NC_FIELDS,
            "returnGeometry": "true", "outSR": 4326, "geometryPrecision": 6})
        if "features" not in body or body.get("exceededTransferLimit"):
            continue  # not asked: a later run asks again
        got = defaultdict(list)
        for f in body["features"]:
            got[pc._norm_id((f.get("attributes") or {}).get("parno"))].append(f)
        for n in part:
            write("NC", county, n, answer(got.get(n, [])), "NC OneMap parcels")


def run_sc(src: Source, county: str, ids: dict, write) -> None:
    cfg = pc.resolve_layer_cfg(county, "SC")
    if not cfg:
        print(f"SC {county}: no open parcel layer", flush=True)
        return
    url, fields = cfg["url"], cfg["id_fields"]
    head = src.query(url, {"where": "1=1", "returnIdsOnly": "true"})
    oids = sorted(head.get("objectIds") or [])
    if not oids:
        print(f"SC {county}: layer gave no object ids", flush=True)
        return
    got = defaultdict(list)
    for i in range(0, len(oids), SC_BATCH):
        body = src.query(url, {"objectIds": ",".join(map(str, oids[i:i + SC_BATCH])),
                               "outFields": ",".join(fields), "returnGeometry": "true", "outSR": 4326,
                               "geometryPrecision": 6, "maxAllowableOffset": 0.0001})
        if "features" not in body or body.get("exceededTransferLimit"):
            print(f"SC {county}: page not read; county left for another run", flush=True)
            return
        for f in body["features"]:
            a = f.get("attributes") or {}
            for k in {pc._norm_id(a.get(x)) for x in fields}:
                if k in ids:
                    got[k].append(f)
    for n in ids:
        write("SC", county, n, answer(got.get(n, [])), f"{county} County parcel layer")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--board", default=str(REPO / "board.db"))
    ap.add_argument("--out", default=str(REPO / "data" / "parcel_points.jsonl"))
    ap.add_argument("--count", action="store_true")
    a = ap.parse_args()
    path = Path(a.out)
    done = set()
    if path.is_file():
        done = {(e["state"], e["county"], e["id"]) for e in map(json.loads, open(path))}
    todo = {}
    for (st, co), ids in sorted(targets(Path(a.board)).items()):
        left = {n: p for n, p in ids.items() if (st, co, n) not in done}
        if left:
            todo[(st, co)] = left
    for st in ("NC", "SC"):
        print(f"{st}: {sum(len(v) for k, v in todo.items() if k[0] == st):,} parcels in "
              f"{sum(1 for k in todo if k[0] == st)} counties")
    if a.count:
        return 0
    path.parent.mkdir(parents=True, exist_ok=True)
    today = datetime.now(timezone.utc).date().isoformat()
    with open(path, "a") as out, httpx.Client(headers=UA) as client:
        src = Source(client)

        def write(state, county, n, ans, source):
            out.write(json.dumps({"state": state, "county": county, "id": n, "answer": ans,
                                  "source": source, "at": today}) + "\n")

        for (st, co), ids in todo.items():
            try:
                (run_nc if st == "NC" else run_sc)(src, co, ids, write)
            except Rest as exc:
                print(f"{st} {co}: {exc}", flush=True)
                continue
            out.flush()
            print(f"{st} {co}: done ({src.requests:,} requests)", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
