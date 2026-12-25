#!/usr/bin/env python3
"""Read-only accuracy audit of a random WARM sample. board.db is opened mode=ro, rows drawn by random
primary-key probes (never a full load). Checks owner/address/parcel against (a) the NC OneMap
statewide parcel layer, live, 2.5 s apart (open, no login) and (b) data/parcel_cache snapshots built
from open county layers. Writes per-row results (with names) to scratch only; the committed report
holds counts. Usage: scripts/warm_accuracy_audit.py draw|check"""
import json, os, re, sqlite3, sys, time, urllib.parse, urllib.request, random
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
TMP = Path(os.environ.get("TMPDIR", "/tmp"))
SAMPLE, RESULT = TMP / "warm300.json", TMP / "warm300_results.json"
ONEMAP = "https://services.nconemap.gov/secure/rest/services/NC1Map_Parcels/FeatureServer/1/query"
CACHE = ROOT / "data" / "parcel_cache"
SUF = {"STREET":"ST","ROAD":"RD","DRIVE":"DR","AVENUE":"AVE","LANE":"LN","COURT":"CT","HIGHWAY":"HWY","CIRCLE":"CIR","BOULEVARD":"BLVD","TRAIL":"TRL","PLACE":"PL"}
NOISE = {"AND","WIFE","ET","AL","ETAL","ETUX","JR","SR","II","III","LLC","INC","HEIRS","OF","THE","EST","ESTATE","C","LIFE","TENANT","TRUST","TRUSTEE","REV","LIVING","HUSBAND"}

def toks(s):
    return {t for t in re.sub(r"[^A-Z0-9 ]", " ", (s or "").upper()).split() if t not in NOISE and len(t) > 1}
def owner_cmp(a, b):
    ta, tb = toks(a), toks(b)
    if not ta or not tb: return "missing"
    j = len(ta & tb) / min(len(ta), len(tb))
    return "match" if j >= 0.99 else "partial" if j >= 0.5 else "different"
def addr_norm(a):
    w = re.sub(r"[^A-Z0-9 ]", " ", (a or "").upper()).split()
    return [SUF.get(x, x) for x in w]
def addr_cmp(a, b):
    na, nb = addr_norm(a), addr_norm(b)
    if not na or not nb: return "missing"
    if na[0].isdigit() and nb[0].isdigit() and na[0] != nb[0]: return "different"
    ta, tb = set(na), set(nb)
    return "match" if len(ta & tb) / min(len(ta), len(tb)) >= 0.7 else "different"
def pid_variants(p):
    p = str(p).strip(); v = {p, re.sub(r"[^0-9A-Za-z]", "", p), re.sub(r"[^0-9A-Za-z]", "", p).lstrip("0")}
    return [x for x in v if x]

def draw():
    random.seed(20261224)
    c = sqlite3.connect(f"file:{ROOT/'board.db'}?mode=ro", uri=True)
    mx = c.execute("select max(id) from listings").fetchone()[0]
    out, seen = [], set()
    while len(out) < 300:
        ids = random.sample(range(1, mx + 1), 3000)
        for i, doc in c.execute(f"select id,doc from listings where id in ({','.join(map(str, ids))})"):
            if len(out) >= 300: break
            d = json.loads(doc); r = d.get("raw", {})
            if (r.get("distress_stack") or {}).get("tier") != "WARM" or i in seen: continue
            seen.add(i)
            k = {x: d.get(x) for x in ["source","listing_type","street_address","city","state","county","parcel_id","owner_name","judgment_amount","auction_status","sale_date","description","last_seen","first_seen","case_number","foreclosure_process"]}
            k.update(id=i, signals=r["distress_stack"].get("signals"), gis=r.get("gis"), tax_owed=r.get("tax_owed"),
                     verification=r.get("verification"), owner_mailing=r.get("owner_mailing"), stale_case=r.get("stale_case"))
            out.append(k)
    SAMPLE.write_text(json.dumps(out)); print("drew", len(out))

_cache_con = {}
def cache_lookup(state, county, pid):
    c = re.sub(r"\s+county$", "", (county or ""), flags=re.I).lower().strip()
    c = re.sub(r"[^a-z0-9]+", "_", c)
    for n in (f"{c}_{state.lower()}", c):
        p = CACHE / f"{n}.sqlite"
        if p.exists() and p.stat().st_size:
            try:
                con = _cache_con.get(p) or sqlite3.connect(f"file:{p}?mode=ro", uri=True); _cache_con[p] = con
                for v in pid_variants(pid):
                    r = con.execute("select id,owner,address from parcels where id=? limit 2", (v,)).fetchall()
                    if r: return {"found": True, "owner": r[0][1], "address": r[0][2], "n": len(r), "cache": n}
                return {"found": False, "cache": n}
            except sqlite3.Error: continue
    return {"found": None, "cache": None}

_last = [0.0]
def onemap(county, pid):
    for v in pid_variants(pid):
        for fld in ("parno", "altparno"):
            wait = 2.5 - (time.time() - _last[0])
            if wait > 0: time.sleep(wait)
            _last[0] = time.time()
            q = dict(where=f"cntyname='{county}' AND {fld}='{v}'", outFields="parno,ownname,siteadd,scity,mailadd,mcity,transfdate", returnGeometry="false", f="json")
            try:
                r = json.load(urllib.request.urlopen(ONEMAP + "?" + urllib.parse.urlencode(q), timeout=40))
            except Exception as e:
                return {"found": None, "err": str(e)[:80]}
            f = r.get("features")
            if f is None: return {"found": None, "err": json.dumps(r)[:80]}
            if f:
                a = f[0]["attributes"]
                return {"found": True, "owner": a["ownname"], "address": ((a.get("siteadd") or "")).strip(), "n": len(f), "mail": a.get("mailadd"), "transf": a.get("transfdate")}
    return {"found": False}

def check():
    rows = json.loads(SAMPLE.read_text()); res = json.loads(RESULT.read_text()) if RESULT.exists() else {}
    for k, x in enumerate(rows):
        key = str(x["id"])
        if key in res: continue
        o = {"id": x["id"], "county": x["county"], "state": x["state"], "source": x["source"], "lt": x["listing_type"]}
        if not x["parcel_id"]:
            o["parcel"] = "no_parcel_id"
        else:
            o["cache"] = cache_lookup(x["state"], x["county"], x["parcel_id"])
            if x["state"] == "NC" and x["county"] not in ("Horry",):
                o["live"] = onemap(x["county"], x["parcel_id"])
        res[key] = o
        if k % 20 == 0: RESULT.write_text(json.dumps(res)); print(k, flush=True)
    RESULT.write_text(json.dumps(res)); print("done", len(res))

if __name__ == "__main__":
    {"draw": draw, "check": check}[sys.argv[1]]()
