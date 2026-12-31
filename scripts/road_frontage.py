"""Road frontage for NC land rows from open state geometry (burndown R14). Never writes the board.

Parcel polygons (NC OneMap parcels, by parcel number, 50 per request) against road centerlines
(NC OneMap, one request per ~2 km tile, reused). Serial and paced; three failures in a row end the
run and the source rests. Answers append to data/road_frontage.jsonl (resumable); then re-run
scripts/apply_land_labels.py, which folds them into raw.road_access and the landlocked caution.

  scripts/road_frontage.py --count          # targets only, no request
  scripts/road_frontage.py --limit 200      # first 200 targets
  scripts/road_frontage.py --every-hot-warm # every NC HOT/WARM parcel, not only land
"""
from __future__ import annotations

import argparse
import json
import math
import sqlite3
import sys
import time
from collections import defaultdict
from datetime import date
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
from foreclosure_scraper import enrichment_land_buildability as B  # noqa: E402
from foreclosure_scraper import land_labels as L  # noqa: E402

TILE = 0.02          # degrees, about 2 km
BATCH = 50
PACE_S = 1.5
MAX_FAILS = 3


class Resting(RuntimeError):
    """The source stopped answering. Nothing is retried elsewhere."""


class Source:
    def __init__(self, client, pace=PACE_S):
        self.client, self.pace, self.fails, self.requests = client, pace, 0, 0

    def query(self, url: str, data: dict) -> dict | None:
        time.sleep(self.pace)
        self.requests += 1
        try:
            r = self.client.post(url, data={**data, "f": "json"}, timeout=60)
            if r.status_code in (401, 403, 429):
                raise Resting(f"refused: HTTP {r.status_code}")
            body = r.json() if r.status_code == 200 else None
        except (httpx.HTTPError, ValueError):
            body = None
        if body is None or "error" in body:
            self.fails += 1
            if self.fails >= MAX_FAILS:
                raise Resting(f"{self.fails} failures in a row")
            return None
        self.fails = 0
        return body


def targets(db: Path, done: set, every: bool = False) -> dict[str, list[str]]:
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=60)
    out: dict[str, set] = defaultdict(set)
    for (doc,) in con.execute("select doc from listings where state='NC'"):
        rec = json.loads(doc)
        raw = rec.get("raw") or {}
        pid, county = rec.get("parcel_id"), rec.get("county")
        if not pid or not county or (county, pid) in done or "'" in pid + county:
            continue
        land = rec.get("property_kind") == "land" or bool(raw.get("vacant_lot"))
        flagged = bool((raw.get("landlocked") or {}).get("candidate"))
        if flagged or ((every or land) and L.hot_warm(raw)):
            out[county].add(pid)
    return {k: sorted(v) for k, v in sorted(out.items())}


def parcels(src: Source, county: str, pids: list[str]) -> dict[str, list]:
    """parcel id -> rings. A number the layer does not hold is simply absent."""
    quoted = ",".join(f"'{p}'" for p in pids)
    body = src.query(B.NC1MAP_PARCELS_URL, {
        "where": f"cntyname='{county}' AND parno IN ({quoted})", "outFields": "parno",
        "returnGeometry": "true", "outSR": 4326, "geometryPrecision": 6})
    out: dict[str, list] = defaultdict(list)
    for f in (body or {}).get("features") or []:
        pid = str((f.get("attributes") or {}).get("parno"))
        out[pid].extend((f.get("geometry") or {}).get("rings") or [])
    return {k: v for k, v in out.items() if v}


def tiles_for(rings: list) -> list[tuple[int, int]]:
    xs = [p[0] for r in rings for p in r]
    ys = [p[1] for r in rings for p in r]
    b = B._ROAD_SEARCH_BUFFER_DEG
    return [(i, j)
            for i in range(math.floor((min(xs) - b) / TILE), math.floor((max(xs) + b) / TILE) + 1)
            for j in range(math.floor((min(ys) - b) / TILE), math.floor((max(ys) + b) / TILE) + 1)]


def tile_roads(src: Source, tile: tuple[int, int], cache: dict) -> list | None:
    """Every road in the tile, or None when it could not be read completely."""
    if tile in cache:
        return cache[tile]
    x, y = tile[0] * TILE, tile[1] * TILE
    env = {"xmin": x, "ymin": y, "xmax": x + TILE, "ymax": y + TILE,
           "spatialReference": {"wkid": 4326}}
    roads: list = []
    while True:
        body = src.query(B.NC1MAP_ROADS_URL, {
            "geometry": json.dumps(env), "geometryType": "esriGeometryEnvelope", "inSR": 4326,
            "spatialRel": "esriSpatialRelIntersects", "outFields": "st_name",
            "returnGeometry": "true", "outSR": 4326, "geometryPrecision": 6,
            "resultOffset": len(roads)})
        if body is None:
            return None
        got = body.get("features") or []
        roads += [{"paths": (f.get("geometry") or {}).get("paths") or [],
                   "st_name": (f.get("attributes") or {}).get("st_name")} for f in got]
        if not got or not body.get("exceededTransferLimit"):
            break
    cache[tile] = roads
    return roads


def nearest(rings: list, roads: list) -> tuple[float | None, str | None]:
    xs = [p[0] for r in rings for p in r]
    ys = [p[1] for r in rings for p in r]
    lon0, lat0 = sum(xs) / len(xs), sum(ys) / len(ys)
    best, name = float("inf"), None
    # skip roads whose box is nowhere near the parcel: the exact test is edge by edge
    pad = 5 * B._ROAD_SEARCH_BUFFER_DEG
    box = (min(xs) - pad, min(ys) - pad, max(xs) + pad, max(ys) + pad)
    for road in roads:
        for path in road["paths"]:
            px = [p[0] for p in path]
            py = [p[1] for p in path]
            if not path or max(px) < box[0] or min(px) > box[2] or max(py) < box[1] or min(py) > box[3]:
                continue
            d = B._min_ring_to_polylines_m(rings, [path], lon0, lat0)
            if d < best:
                best, name = d, road["st_name"]
    return (round(best, 1), name) if best != float("inf") else (None, None)


def run(todo: dict, out, src: Source) -> int:
    cache: dict = {}
    n = 0
    for county, pids in todo.items():
        for i in range(0, len(pids), BATCH):
            for pid, rings in parcels(src, county, pids[i:i + BATCH]).items():
                roads = []
                for tile in tiles_for(rings):
                    got = tile_roads(src, tile, cache)
                    if got is None:
                        roads = None
                        break
                    roads += got
                if roads is None:
                    continue                     # not checked: stays "unverified"
                dist, name = nearest(rings, roads)
                out.write(json.dumps({"county": county, "parcel_id": pid, "distance_m": dist,
                                      "road": name, "threshold_m": B._FRONTAGE_THRESHOLD_M,
                                      "checked_at": date.today().isoformat()}) + "\n")
                n += 1
            out.flush()
        cache.clear()
        print(f"{county}: {n:,} answered so far, {src.requests:,} requests", flush=True)
    return n


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--db", default=str(ROOT / "board.db"))
    ap.add_argument("--out", default=str(ROOT / "data" / "road_frontage.jsonl"))
    ap.add_argument("--limit", type=int)
    ap.add_argument("--count", action="store_true")
    ap.add_argument("--every-hot-warm", action="store_true",
                    help="improved parcels too, not only land")
    a = ap.parse_args()
    path = Path(a.out)
    done = set()
    if path.is_file():
        done = {(e["county"], e["parcel_id"]) for e in map(json.loads, open(path))}
    todo = targets(Path(a.db), done, a.every_hot_warm)
    if a.limit:
        left = a.limit
        for k in list(todo):
            todo[k] = todo[k][:max(left, 0)]
            left -= len(todo[k])
        todo = {k: v for k, v in todo.items() if v}
    print(f"{sum(map(len, todo.values())):,} parcels to check in {len(todo)} counties "
          f"({len(done):,} already answered)")
    if a.count:
        return 0
    with open(path, "a") as out, httpx.Client(headers=B._UA) as client:
        try:
            n = run(todo, out, Source(client))
        except Resting as exc:
            print(f"source resting: {exc}. Run again another day.")
            return 3
    print(f"{n:,} parcels answered")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
