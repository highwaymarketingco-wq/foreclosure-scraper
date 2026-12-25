"""Read-only survey: WARM rows with auction_status presumed_withdrawn, grouped by
state/county/source/listing_type, with the verifier that applies (module, signal, WALL)
and the latest ledger verdict for the row. Counts only (no names or addresses).
Never writes the board or the ledger. Usage: python scripts/withdrawn_recheck_survey.py OUT.json"""
import json, sys, collections
sys.path.insert(0, "src")
from foreclosure_scraper import board_db
from foreclosure_scraper.verification import registry, ledger
from foreclosure_scraper.verification.core import tier_of


def main(out):
    vs = registry.discover()
    leds = {}
    cnt = collections.Counter()
    tot = pw = 0
    for rec in board_db.iter_records(drop_detail=True):
        tot += 1
        if rec.get("auction_status") != "presumed_withdrawn":
            continue
        pw += 1
        t = tier_of(rec)
        if t != "WARM":
            continue
        v = registry.verifier_for(rec, vs)
        mod = sig = None
        wall = False
        verdict = "no_verifier"
        if v is not None:
            mod = v.name
            sig = v.signal
            wall = bool(v.wall)
            if sig not in leds:
                leds[sig] = ledger.Ledger.load(sig, strict=False)
            try:
                _, e = leds[sig].find_row(rec)
            except Exception:
                e = None
            verdict = ((e or {}).get("latest") or {}).get("verdict") or "never_checked"
        cnt[(rec.get("state"), rec.get("county"), rec.get("source"),
             rec.get("listing_type"), mod, sig, wall, verdict)] += 1
    rows = [dict(zip(("state", "county", "source", "listing_type", "module", "signal", "wall", "verdict"), k), n=n)
            for k, n in cnt.most_common()]
    json.dump(dict(total=tot, presumed_withdrawn=pw, groups=rows), open(out, "w"))
    print("done", tot, pw, len(rows))


main(sys.argv[1])
