"""Read-only survey: HOT/WARM board rows with no applicable verifier, grouped by
state/county/source/listing_type. Counts only (no names or addresses). Never writes the board.
Usage: python scripts/hot_warm_no_checker_survey.py OUT.json"""
import json, sys, collections
sys.path.insert(0, "src")
from foreclosure_scraper import board_db
from foreclosure_scraper.verification import registry
from foreclosure_scraper.verification.core import tier_of


def main(out):
    vs = registry.discover()
    cnt = collections.Counter()
    tot = hw = 0
    for rec in board_db.iter_records(drop_detail=True):
        tot += 1
        if tot % 50000 == 0:
            print(tot, hw, sum(cnt.values()), flush=True)
        t = tier_of(rec)
        if t not in ("HOT", "WARM"):
            continue
        hw += 1
        if registry.verifier_for(rec, vs) is not None:
            continue
        cnt[(rec.get("state"), rec.get("county"), rec.get("source"),
             rec.get("listing_type"), t)] += 1
    rows = [dict(state=k[0], county=k[1], source=k[2], listing_type=k[3], tier=k[4], n=v)
            for k, v in cnt.most_common()]
    json.dump(dict(total=tot, hot_warm=hw, no_checker=sum(cnt.values()), groups=rows), open(out, "w"))
    print("done", tot, hw, sum(cnt.values()), len(rows))


main(sys.argv[1])
