"""Read-only live dry run: presumed_withdrawn WARM tax rows whose existing verifier has no usable
verdict yet (unconfirmed or never checked). Samples N rows per (verifier, county), runs the existing
verify() through the paced Fetcher, prints verdict/reason counts. No board write, no ledger write,
no names or addresses. Usage: python scripts/withdrawn_recheck_dryrun.py OUT.json [N]"""
import asyncio, collections, json, random, sys
sys.path.insert(0, "src")
from foreclosure_scraper import board_db
from foreclosure_scraper.verification import registry, ledger
from foreclosure_scraper.verification.core import tier_of
from foreclosure_scraper.verification.fetch import Fetcher

SKIP_COUNTY = {"Horry"}


async def main(out, n):
    random.seed(7)
    vs = registry.discover()
    leds = {}
    pool = collections.defaultdict(list)
    seen = collections.Counter()
    for rec in board_db.iter_records(drop_detail=True):
        if rec.get("auction_status") != "presumed_withdrawn" or rec.get("county") in SKIP_COUNTY:
            continue
        if rec.get("listing_type") not in ("tax_lien", "tax_sale") or tier_of(rec) != "WARM":
            continue
        v = registry.verifier_for(rec, vs)
        if v is None or v.wall or v.signal != "tax_lien":
            continue
        led = leds.setdefault(v.signal, ledger.Ledger.load(v.signal, strict=False))
        _, e = led.find_row(rec)
        vd = ((e or {}).get("latest") or {}).get("verdict") or "never_checked"
        if vd not in ("unconfirmed", "never_checked"):
            continue
        k = (v.name, rec.get("county"))
        seen[k] += 1
        if len(pool[k]) < n:
            pool[k].append((v, rec))
        else:
            j = random.randrange(seen[k])
            if j < n:
                pool[k][j] = (v, rec)
    print("scan done", {k: (seen[k], len(v)) for k, v in pool.items()}, flush=True)
    f = Fetcher()
    res = {}
    for k, items in sorted(pool.items()):
        c = collections.Counter(); why = collections.Counter()
        for v, rec in items:
            import time; t0 = time.time()
            try:
                r = await asyncio.wait_for(v.verify(rec, f), 90)
                c[r.verdict] += 1
                if r.evidence.get("reason"):
                    why[f"{r.verdict}:{r.evidence['reason']}"] += 1
            except Exception as ex:
                c["error"] += 1; why["error:" + type(ex).__name__] += 1
            print("  row", k, round(time.time() - t0, 1), flush=True)
        key = f"{k[0]}|{k[1]}"
        res[key] = dict(group_rows=seen[k], sampled=len(items), verdicts=dict(c), reasons=dict(why))
        print(key, res[key], flush=True)
    res["requests"] = f.stats()
    json.dump(res, open(out, "w"), indent=1)
    print(res["requests"])

asyncio.run(main(sys.argv[1], int(sys.argv[2]) if len(sys.argv) > 2 else 12))
