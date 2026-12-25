"""Read-only live dry run of the five small-group verifiers (card t_356c00a9).
Iterates board.db (board_db.iter_records, never loads it whole), keeps HOT/WARM rows the five
verifiers apply to, runs each verify() against the live open source through the paced Fetcher and
prints verdict counts per verifier. No board write, no ledger write, no names or addresses printed.
Usage: python scripts/small_open_groups_dryrun.py [OUT.json]"""
import asyncio, collections, json, sys
sys.path.insert(0, "src")
from foreclosure_scraper import board_db
from foreclosure_scraper.verification.core import tier_of
from foreclosure_scraper.verification.fetch import Fetcher
from foreclosure_scraper.verification.verifiers import (
    blight_survey_rocky_mount, buyout_applicant_hmgp, storm_damage_helene,
    storm_damage_landslide, tax_sale_overage_york)

MODS = (blight_survey_rocky_mount, buyout_applicant_hmgp, storm_damage_helene,
        storm_damage_landslide, tax_sale_overage_york)


async def main(out):
    rows = collections.defaultdict(list)
    for rec in board_db.iter_records(drop_detail=True):
        if not any(m.ROW_SOURCE == rec.get("source") for m in MODS):
            continue
        t = tier_of(rec)
        if t not in ("HOT", "WARM"):
            continue
        for m in MODS:
            if m.applies(rec):
                rows[m.__name__.rsplit(".", 1)[-1]].append(rec)
    f = Fetcher()
    res = {}
    for m in MODS:
        n = m.__name__.rsplit(".", 1)[-1]
        c = collections.Counter(); why = collections.Counter()
        for rec in rows[n]:
            r = await m.verify(rec, f)
            c[r.verdict] += 1
            if r.evidence.get("reason"):
                why[f"{r.verdict}:{r.evidence['reason']}"] += 1
        res[n] = dict(rows=len(rows[n]), verdicts=dict(c), reasons=dict(why))
        print(n, res[n], flush=True)
    res["requests"] = f.stats()
    json.dump(res, open(out, "w"), indent=1)
    print(res["requests"])

asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else "/dev/null"))
