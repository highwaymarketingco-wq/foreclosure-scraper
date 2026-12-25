#!/usr/bin/env python3
"""DRY RUN t_2937e30f: NC HOT/WARM no-parcel rows with lat/lon -> NC OneMap parcel polygon (open ArcGIS layer),
corroborated by owner or street address. board.db read-only. Writes keys-only plan + counts json. No names/addresses output."""
import json, re, sqlite3, sys, time, urllib.parse, urllib.request, collections
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
from foreclosure_scraper.situs_match import street_parts
URL = "https://services.nconemap.gov/secure/rest/services/NC1Map_Parcels/FeatureServer/1/query"
def norm(s):
    s = re.sub(r'[^A-Z0-9 ]', ' ', (s or '').upper())
    s = re.sub(r'\b(JR|SR|II|III|IV|ET|AL|ETAL|ETUX|ETVIR|HEIRS|OF|EST|ESTATE|LLC|INC|THE|TRUSTEE|TRUST|LIFE|ESTATE|C|O)\b', ' ', s)
    return set(s.split())
def q(lat, lon):
    p = dict(f="json", geometry=f"{lon},{lat}", geometryType="esriGeometryPoint", inSR=4326, spatialRel="esriSpatialRelIntersects",
             outFields="parno,ownname,ownname2,siteadd,cntyname,gisacres", returnGeometry="false")
    for t in range(3):
        try:
            d = json.load(urllib.request.urlopen(URL + "?" + urllib.parse.urlencode(p), timeout=60))
            if "features" in d: return [f["attributes"] for f in d["features"]]
        except Exception: pass
        time.sleep(5)
    return None
for _t in range(10):
    try:
        con = sqlite3.connect(f"file:{ROOT/'board.db'}?mode=ro", uri=True); con.execute("select 1"); break
    except sqlite3.OperationalError: time.sleep(10)
rows = list(con.execute("select id,county,json_extract(doc,'$.latitude'),json_extract(doc,'$.longitude'),json_extract(doc,'$.owner_name'),json_extract(doc,'$.street_address') from listings where state='NC' and (parcel_id is null or parcel_id='') and json_extract(doc,'$.raw.distress_stack.tier') in ('HOT','WARM') and json_extract(doc,'$.latitude') is not null"))
con.close()
pts = collections.Counter((r[2], r[3]) for r in rows)
cache = {}
for i, k in enumerate(pts):
    cache[k] = q(*k); time.sleep(2.5)
res = collections.Counter(); bycounty = collections.defaultdict(collections.Counter); plan = {}
for rid, cty, lat, lon, own, addr in rows:
    shared = pts[(lat, lon)] > 1
    f = cache[(lat, lon)]
    def done(k): res[k] += 1; bycounty[cty][k] += 1
    if f is None: done("query_failed"); continue
    if not f: done("no_polygon_at_point"); continue
    if len(f) > 1: done("rejected_multiple_polygons"); continue
    a = f[0]
    cn = (a.get("cntyname") or "").upper().replace(" COUNTY", "")
    if cn and cn != (cty or "").upper().replace(" COUNTY", ""): done("rejected_county_mismatch"); continue
    ow = norm(own); po = norm(a.get("ownname")) | norm(a.get("ownname2"))
    own_ok = bool(ow) and len(ow & po) >= 2 or (len(ow) == 1 and ow <= po and bool(ow))
    sp = street_parts(addr); ps = street_parts(a.get("siteadd"))
    adr_ok = bool(sp and ps and sp[0] == ps[0] and sp[1] == ps[1])
    if own_ok or adr_ok:
        tag = ("owner+" if own_ok else "") + ("address+" if adr_ok else "") + "point"
        if shared: tag += "_shared_centroid_point"; done("rejected_shared_point_" + tag.split("_")[0]); continue
        done("accepted_" + tag); plan[rid] = a["parno"]
    else:
        done("rejected_point_only_no_corroboration" + ("_shared_point" if shared else ""))
(ROOT/"data"/"point_match_plan.json").write_text(json.dumps(plan))
out = {"rows": len(rows), "distinct_points": len(pts), "rows_on_shared_points": sum(v for v in pts.values() if v > 1),
       "total": dict(res), "by_county": {k: dict(v) for k, v in bycounty.items()}}
(ROOT/"data"/"point_match_summary.json").write_text(json.dumps(out, indent=1))
print(json.dumps(out["total"]), len(plan))
