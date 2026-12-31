"""Does a point lie in the row's county, and in which ZIP area (Census TIGERweb polygons).

`fetch` asks the free Census TIGERweb service once for the 146 NC and SC county polygons and the
ZIP Code Tabulation Areas of the two states and keeps them in data/census/. Everything else is
offline point-in-polygon. A county or polygon file that is missing answers None, never "fits".

    python -m foreclosure_scraper.geo_fit --data data
"""
from __future__ import annotations

import gzip
import json
import sys
import time
from pathlib import Path

TIGER = "https://tigerweb.geo.census.gov/arcgis/rest/services/TIGERweb"
COUNTY_URL = f"{TIGER}/State_County/MapServer/1/query"
ZCTA_URL = f"{TIGER}/PUMA_TAD_TAZ_UGA_ZCTA/MapServer/1/query"
COUNTY_FILE, ZCTA_FILE = "tiger_counties_nc_sc.json.gz", "tiger_zcta_nc_sc.json.gz"
FIPS = {"37": "NC", "45": "SC"}


def _box(rings) -> tuple:
    xs = [p[0] for r in rings for p in r]
    ys = [p[1] for r in rings for p in r]
    return (min(xs), min(ys), max(xs), max(ys))


def _inside(lat: float, lon: float, rings) -> bool:
    """Even-odd rule over every ring, so holes and multi-part shapes come out right."""
    odd = False
    for ring in rings:
        for (x1, y1, *_), (x2, y2, *_) in zip(ring, ring[1:] + ring[:1]):
            if (y1 > lat) != (y2 > lat) and lon < (x2 - x1) * (lat - y1) / (y2 - y1) + x1:
                odd = not odd
    return odd


class Shapes:
    def __init__(self, named: dict):
        self.named = {k: (_box(r), r) for k, r in named.items() if r}

    def holds(self, key, lat: float, lon: float) -> bool | None:
        got = self.named.get(key)
        if not got:
            return None
        (x0, y0, x1, y1), rings = got
        return x0 <= lon <= x1 and y0 <= lat <= y1 and _inside(lat, lon, rings)

    def at(self, lat: float, lon: float):
        return next((k for k in self.named if self.holds(k, lat, lon)), None)


def _norm(name: str) -> str:
    return "".join(c for c in str(name or "").lower().removesuffix(" county") if c.isalnum())


class Fit:
    def __init__(self, counties: dict, zctas: dict):
        self.counties = Shapes({(st, _norm(c)): r for (st, c), r in counties.items()})
        self.zctas = Shapes(zctas)

    def in_county(self, state: str, county: str, lat, lon) -> bool | None:
        if lat is None or lon is None:
            return None
        return self.counties.holds((str(state).upper(), _norm(county)), float(lat), float(lon))

    def zip_at(self, lat, lon) -> str | None:
        return None if lat is None or lon is None else self.zctas.at(float(lat), float(lon))


def load(data: Path) -> Fit:
    census = Path(data) / "census"
    with gzip.open(census / COUNTY_FILE, "rt") as f:
        counties = {(e["state"], e["county"]): e["rings"] for e in json.load(f)}
    with gzip.open(census / ZCTA_FILE, "rt") as f:
        zctas = {e["zip"]: e["rings"] for e in json.load(f)}
    return Fit(counties, zctas)


def _pages(client, url: str, params: dict) -> list:
    got: list = []
    while True:
        time.sleep(1.0)
        r = client.post(url, data={**params, "f": "json", "returnGeometry": "true", "outSR": 4326,
                                   "geometryPrecision": 5, "resultOffset": len(got),
                                   "resultRecordCount": 100}, timeout=180)
        r.raise_for_status()  # a refusal ends the fetch
        body = r.json()
        if "features" not in body:
            raise RuntimeError(f"TIGERweb: {str(body)[:200]}")
        got += body["features"]
        if not body["features"] or not body.get("exceededTransferLimit"):
            return got


def fetch(data: Path) -> None:
    import httpx
    census = Path(data) / "census"
    with httpx.Client(headers={"User-Agent": "public-records-research"}) as client:
        counties = [{"state": FIPS[f["attributes"]["STATE"]], "county": f["attributes"]["BASENAME"],
                     "rings": f["geometry"]["rings"]}
                    for f in _pages(client, COUNTY_URL, {"where": "STATE IN ('37','45')",
                                                         "outFields": "STATE,BASENAME",
                                                         "maxAllowableOffset": 0.0003})]
        if len(counties) != 146:
            raise RuntimeError(f"expected 146 counties, got {len(counties)}")
        zctas = [{"zip": f["attributes"]["ZCTA5"], "rings": f["geometry"]["rings"]}
                 for f in _pages(client, ZCTA_URL, {
                     "where": "ZCTA5 LIKE '27%' OR ZCTA5 LIKE '28%' OR ZCTA5 LIKE '29%'",
                     "outFields": "ZCTA5", "maxAllowableOffset": 0.0003})]
    for name, rows in ((COUNTY_FILE, counties), (ZCTA_FILE, zctas)):
        with gzip.open(census / name, "wt") as f:
            json.dump(rows, f)
    print(f"{len(counties)} counties, {len(zctas)} ZIP areas")


if __name__ == "__main__":
    fetch(Path(sys.argv[sys.argv.index("--data") + 1] if "--data" in sys.argv else "data"))
