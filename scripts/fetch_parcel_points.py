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
from address_fill_dry_run import owners_agree, parcel_id_provenance_block  # noqa: E402
from fill_address_from_parcel import has_house_number  # noqa: E402
from foreclosure_scraper import parcel_cache as pc  # noqa: E402
from foreclosure_scraper.enrichment_land_buildability import NC1MAP_PARCELS_URL  # noqa: E402
from foreclosure_scraper.rested_hosts import is_rested  # noqa: E402
from foreclosure_scraper.situs_match import same_street_address  # noqa: E402

UA = {"User-Agent": "public-records-research"}
PACE_S = 1.5
NC_BATCH = 50
SC_BATCH = 400
CONFLICT_DEG = 0.005  # about 500 m: one parcel number naming two places answers nothing
NC_FIELDS = ("parno,altparno,ownname,siteadd,scity,szip,saledate,structyear,landval,improvval,parval,"
             "mailadd,mcity,mstate,mzip,parusedesc")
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


def targets(board: Path, facts: dict | None = None) -> dict:
    """{(state, county): {normalized id: the id as the row spells it}} for HOT/WARM rows with a gap."""
    con = sqlite3.connect(f"file:{board}?mode=ro", uri=True, timeout=60)
    cols = ",".join(f"json_extract(doc,'$.{k}')" for k in
                    ("latitude", "zip_code", "city", "year_built", "street_address", "listing_type",
                     "raw.value_split"))
    raws = ",".join(f"json_extract(doc,'$.raw.{k}')" for k in PROVENANCE_RAW)
    out: dict = defaultdict(dict)
    q = (f"select state,county,parcel_id,{cols},{raws},json_extract(doc,'$.owner_name') from listings where "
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
        for k, v in zip(PROVENANCE_RAW, row[10:-1]):
            if v is None:
                continue
            try:
                raw[k] = json.loads(v) if isinstance(v, str) and v[:1] in "{[" else v
            except ValueError:
                raw[k] = v
        if parcel_id_provenance_block(raw):
            continue
        out[(state, county)][n] = pid
        if facts is not None:
            facts[(county, n)] = (row[-1] or "", street or "")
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


def id_variants(pid: str) -> set:
    """The same number as NC OneMap may punctuate it."""
    bare = "".join(c for c in pid if c.isalnum())
    out = {pid.strip(), bare}
    if len(bare) > 6:
        out.add(f"{bare[:6]} {bare[6:]}")
    return {v for v in out if v and "'" not in v}


def corroborated(feature: dict, owner: str, street: str) -> bool:
    """The layer's record is the row's property: same owner, or the same numbered street."""
    a = {k.lower(): v for k, v in (feature.get("attributes") or {}).items()}
    if owner and a.get("ownname") and owners_agree(owner, str(a["ownname"])):
        return True
    return bool(has_house_number(street) and a.get("siteadd")
                and same_street_address(street, str(a["siteadd"])) is True)


def run_nc_second(src: Source, county: str, ids: dict, facts: dict, write) -> None:
    """Numbers the first pass did not find, asked as the county's other number. Because two numbering
    schemes can overlap, an answer is kept only when owner or street agrees with the row."""
    items = sorted(ids.items())
    for i in range(0, len(items), NC_BATCH):
        part = dict(items[i:i + NC_BATCH])
        by_form: dict = defaultdict(set)
        for n, p in part.items():
            for v in id_variants(p):
                by_form[pc._norm_id(v)].add(n)
        quoted = ",".join(f"'{v}'" for v in sorted({v for p in part.values() for v in id_variants(p)}))
        name = county.replace("'", "''")
        body = src.query(NC1MAP_PARCELS_URL, {
            "where": f"cntyname='{name}' AND (altparno IN ({quoted}) OR parno IN ({quoted}))",
            "outFields": NC_FIELDS, "returnGeometry": "true", "outSR": 4326, "geometryPrecision": 6})
        if "features" not in body or body.get("exceededTransferLimit"):
            continue
        got = defaultdict(list)
        for f in body["features"]:
            a = f.get("attributes") or {}
            for k in {pc._norm_id(a.get("parno")), pc._norm_id(a.get("altparno"))}:
                for n in by_form.get(k, ()):
                    if corroborated(f, *facts.get((county, n), ("", ""))):
                        got[n].append(f)
        for n in part:
            write("NC", county, n, answer(got.get(n, [])), "NC OneMap parcels", second=True)


def _names(spec) -> list[str]:
    """The layer fields behind one mapped value (a name or a list of names)."""
    return [spec] if isinstance(spec, str) else [x for x in spec or [] if isinstance(x, str)]


def run_sc_by_id(src: Source, county: str, ids: dict, url: str, fields: list, write,
                 mapping: dict | None = None) -> None:
    """A short list is asked for by parcel number (as the row spells it, with and without its
    punctuation). A number the layer spells another way is simply not found."""
    items = sorted(ids.items())
    owner, street = _names((mapping or {}).get("owner")), _names((mapping or {}).get("address"))
    extra = [f for f in (*owner, *street) if f not in fields]
    for i in range(0, len(items), NC_BATCH):
        part = dict(items[i:i + NC_BATCH])
        forms = {v for p in part.values() for v in (p, "".join(c for c in p if c.isalnum())) if "'" not in v}
        quoted = ",".join(f"'{v}'" for v in sorted(forms))
        body = src.query(url, {"where": " OR ".join(f"{f} IN ({quoted})"
                                                 for f in SC_QUERY_FIELDS.get(county, fields)),
                               "outFields": ",".join([*fields, *extra]), "returnGeometry": "true",
                               "outSR": 4326, "geometryPrecision": 6, "maxAllowableOffset": 0.0001})
        if "features" not in body or body.get("exceededTransferLimit"):
            continue  # not asked: a later run asks again
        got = defaultdict(list)
        for f in body["features"]:
            a = f.get("attributes") or {}
            # the same two names the NC layer uses, so a record can be checked against the row
            for name, cols in (("ownname", owner), ("siteadd", street)):
                text = " ".join(str(a.get(c) or "").strip() for c in cols).split()
                if text:
                    a[name] = " ".join(text)
            for k in {pc._norm_id(a.get(x)) for x in fields}:
                if k in ids:
                    got[k].append(f)
        for n in part:
            write("SC", county, n, answer(got.get(n, [])), f"{county} County parcel layer")


#: id fields a quoted list may be asked against (Horry's PIN is numeric: quoting it is a query error)
SC_QUERY_FIELDS = {"Horry": ["PINtext", "TMS"]}
#: at or under this many numbers an SC layer is asked by number, not paged whole
SC_BY_ID = 2000


def run_sc(src: Source, county: str, ids: dict, write) -> None:
    cfg = pc.resolve_layer_cfg(county, "SC")
    if not cfg or "/query" not in cfg.get("url", ""):
        print(f"SC {county}: no open parcel layer", flush=True)
        return
    url, fields = cfg["url"], cfg["id_fields"]
    if len(ids) <= SC_BY_ID:
        run_sc_by_id(src, county, ids, url, fields, write, cfg.get("map"))
        return
    head = src.query(url, {"where": "1=1", "returnIdsOnly": "true"})
    oids = sorted(head.get("objectIds") or [])
    if not oids:
        print(f"SC {county}: layer gave no object ids", flush=True)
        return
    got = defaultdict(list)
    size, i = SC_BATCH, 0
    while i < len(oids):
        body = src.query(url, {"objectIds": ",".join(map(str, oids[i:i + size])),
                               "outFields": ",".join(fields), "returnGeometry": "true", "outSR": 4326,
                               "geometryPrecision": 6, "maxAllowableOffset": 0.0001})
        if "features" not in body or body.get("exceededTransferLimit"):
            if size <= 50:
                print(f"SC {county}: page not read; county left for another run", flush=True)
                return
            size //= 2  # a layer with a smaller page than ours
            continue
        i += size
        for f in body["features"]:
            a = f.get("attributes") or {}
            for k in {pc._norm_id(a.get(x)) for x in fields}:
                if k in ids:
                    got[k].append(f)
    for n in ids:
        write("SC", county, n, answer(got.get(n, [])), f"{county} County parcel layer")


#: an SC layer is paged whole, so a recurring run waits until a county has this many new numbers
SC_MIN = 25


def fetch_missing(todo: dict, path: Path, sc_min: int = SC_MIN, client=None) -> int:
    """Ask for every (state, county, id) in `todo` that the answer file does not hold yet, and
    append the answers. `todo` is {(state, county): {normalized id: id as spelled}}."""
    done = set()
    if path.is_file():
        done = {(e["state"], e["county"], e["id"]) for e in map(json.loads, open(path))}
    left = {}
    for (st, co), ids in todo.items():
        new = {n: p for n, p in ids.items() if (st, co, n) not in done}
        if new and (st == "NC" or len(new) >= sc_min):
            left[(st, co)] = new
    if not left:
        return 0
    path.parent.mkdir(parents=True, exist_ok=True)
    today = datetime.now(timezone.utc).date().isoformat()
    with open(path, "a") as out, (client or httpx.Client(headers=UA)) as c:
        src = Source(c)

        def write(state, county, n, ans, source, second=False):
            out.write(json.dumps({"state": state, "county": county, "id": n, "answer": ans,
                                  "source": source, "at": today}) + "\n")

        for (st, co), ids in sorted(left.items()):
            try:
                (run_nc if st == "NC" else run_sc)(src, co, ids, write)
            except Rest as exc:
                print(f"{st} {co}: {exc}", flush=True)
            out.flush()
        return src.requests


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--board", default=str(REPO / "board.db"))
    ap.add_argument("--out", default=str(REPO / "data" / "parcel_points.jsonl"))
    ap.add_argument("--count", action="store_true")
    ap.add_argument("--second-pass", action="store_true",
                    help="NC numbers not found: ask them as the county's other number")
    a = ap.parse_args()
    path = Path(a.out)
    done, missed, again = set(), set(), set()
    if path.is_file():
        for e in map(json.loads, open(path)):
            k = (e["state"], e["county"], e["id"])
            done.add(k)
            if e.get("second"):
                again.add(k)
            if e["state"] == "NC" and not e["answer"]:
                missed.add(k)
    todo, facts = {}, {}
    for (st, co), ids in sorted(targets(Path(a.board), facts).items()):
        if a.second_pass:
            left = {n: p for n, p in ids.items() if (st, co, n) in missed and (st, co, n) not in again}
        else:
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

        def write(state, county, n, ans, source, second=False):
            line = {"state": state, "county": county, "id": n, "answer": ans, "source": source, "at": today}
            if second:
                line["second"] = True
            out.write(json.dumps(line) + "\n")

        for (st, co), ids in todo.items():
            try:
                if a.second_pass:
                    run_nc_second(src, co, ids, facts, write)
                else:
                    (run_nc if st == "NC" else run_sc)(src, co, ids, write)
            except Rest as exc:
                print(f"{st} {co}: {exc}", flush=True)
                continue
            out.flush()
            print(f"{st} {co}: done ({src.requests:,} requests)", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
