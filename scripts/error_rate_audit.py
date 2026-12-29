#!/usr/bin/env python3
"""Hand-check sheet for the automated flags (burndown R20, R51). Read only on the board.

  sample  all HOT plus 200 seeded WARM rows -> data/error_rates/sample.jsonl
  live    NC OneMap parcel layer (county parcel cache for SC) -> data/error_rates/live.json
  verify  the board's own tax and code-case verifiers -> data/error_rates/verify.json
          (2.5 s spacing per host, resting hosts honoured, no ledger written)

Per-row files hold names and stay under gitignored data/. Never writes board.db or a ledger.
"""
import asyncio, json, random, re, shutil, sqlite3, sys, time, urllib.parse, urllib.request
from pathlib import Path

TREE = Path(__file__).resolve().parent.parent
MAIN = Path("/Users/cashhigh/foreclosure-scraper")
sys.path[:0] = [str(TREE / "src"), str(TREE / "scripts")]
import warm_accuracy_audit as W  # noqa: E402

OUT = TREE / "data" / "error_rates"
SEED, WARM_N = 20261229, 200


def sample():
    c = sqlite3.connect(f"file:{MAIN/'board.db'}?mode=ro", uri=True)
    tiers = {"HOT": [], "WARM": []}
    for i, t in c.execute("select id, json_extract(doc,'$.raw.distress_stack.tier') from listings"):
        if t in tiers:
            tiers[t].append(i)
    random.seed(SEED)
    pick = [("HOT", i) for i in tiers["HOT"]] + [("WARM", i) for i in random.sample(sorted(tiers["WARM"]), WARM_N)]
    OUT.mkdir(parents=True, exist_ok=True)
    with open(OUT / "sample.jsonl", "w") as f:
        for t, i in pick:
            k, d = c.execute("select dedupe_key, doc from listings where id=?", (i,)).fetchone()
            f.write(json.dumps({"id": i, "tier": t, "dedupe_key": k, "doc": json.loads(d)}) + "\n")
    print({t: len(v) for t, v in tiers.items()}, "sampled", len(pick))


def rows():
    return [json.loads(l) for l in open(OUT / "sample.jsonl")]


_last = [0.0]


def onemap(county, pid):
    for v in W.pid_variants(pid):
        for fld in ("parno", "altparno"):
            time.sleep(max(0.0, 2.5 - (time.time() - _last[0])))
            _last[0] = time.time()
            q = dict(where=f"cntyname='{county}' AND {fld}='{v}'", returnGeometry="false", f="json",
                     outFields="parno,ownname,ownname2,siteadd,scity,mailadd,parval,landval,improvval,saledate,transfdate")
            try:
                r = json.load(urllib.request.urlopen(W.ONEMAP + "?" + urllib.parse.urlencode(q), timeout=40))
            except Exception as e:
                return {"found": None, "err": str(e)[:80]}
            f = r.get("features")
            if f is None:
                return {"found": None, "err": json.dumps(r)[:80]}
            if f:
                return {"found": True, "n": len(f), "attrs": f[0]["attributes"]}
    return {"found": False}


async def verifiers(todo, res):
    from foreclosure_scraper.verification.fetch import Fetcher
    from foreclosure_scraper.verification.registry import discover
    rest = OUT / "resting_hosts.json"
    src = MAIN / "var" / "verify_resting_hosts.json"
    if src.exists():
        shutil.copy(src, rest)
    client = Fetcher(min_interval_s=2.5, host_rest_file=rest)
    vs = [v for v in discover() if v.signal in ("tax_lien", "code_enforcement", "tax_sale_overage") and not v.wall]
    sem = asyncio.Semaphore(6)

    async def one(r, v):
        async with sem:
            try:
                a = await asyncio.wait_for(v.verify(r["doc"], client), timeout=90)
                res[str(r["id"])].setdefault("verify", {})[v.signal] = a.to_dict()
            except Exception as e:
                res[str(r["id"])].setdefault("verify", {})[v.signal] = {
                    "verdict": "unconfirmed", "verifier": v.name, "evidence": {"reason": type(e).__name__}}

    jobs = [one(r, v) for r in todo for v in vs if v.safe_applies(r["doc"])]
    print("verifier checks:", len(jobs), flush=True)
    await asyncio.gather(*jobs)
    print(client.stats())


def live():
    p = OUT / "live.json"
    res = json.loads(p.read_text()) if p.exists() else {}
    todo = rows()
    for k, r in enumerate(todo):
        key, d = str(r["id"]), r["doc"]
        o = res.setdefault(key, {})
        if "cache" in o or "nopid" in o:
            continue
        if not d.get("parcel_id"):
            o["nopid"] = True
            continue
        o["cache"] = W.cache_lookup(d["state"], d.get("county"), d["parcel_id"])
        if d["state"] == "NC":
            o["live"] = onemap(re.sub(r"\s+County$", "", d.get("county") or ""), d["parcel_id"])
        if k % 25 == 0:
            p.write_text(json.dumps(res))
            print("layer", k, flush=True)
    p.write_text(json.dumps(res))
    print("done", len(res))


def verify():
    todo = rows()
    res = {str(r["id"]): {} for r in todo}
    asyncio.run(verifiers(todo, res))
    (OUT / "verify.json").write_text(json.dumps(res))


if __name__ == "__main__":
    {"sample": sample, "live": live, "verify": verify}[sys.argv[1]]()
