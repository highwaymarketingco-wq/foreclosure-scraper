#!/usr/bin/env python3
"""V3: share of tax-delinquent board rows that carry any death signal, per county, plus board-wide
counts for the causes named in the report. Read only; one streamed SQLite pass, counts only."""
import collections, csv, json, re, sqlite3
from pathlib import Path

TREE = Path(__file__).resolve().parent.parent
BOARD = "/Users/cashhigh/foreclosure-scraper/board.db"
DEATH = ('"estate_lead"', '"probate_deed"', '"probate"', '"probate_notice"')

c = sqlite3.connect(f"file:{BOARD}?mode=ro", uri=True)
q = """select state, county, json_extract(doc,'$.raw.distress_stack.signals') from listings"""
tax, dead = collections.Counter(), collections.Counter()
for st, co, s in c.execute(q):
    if s and ('"tax_lien"' in s or '"tax_sale"' in s):
        k = (st, co or "unknown")
        tax[k] += 1
        dead[k] += any(x in s for x in DEATH)
with open(TREE / "docs" / "handoff" / "dead_owner_share_by_county_2026-12-29.tsv", "w") as f:
    w = csv.writer(f, delimiter="\t", lineterminator="\n")
    w.writerow(["state", "county", "tax_rows", "with_death_signal", "share"])
    for k, n in sorted(tax.items()):
        w.writerow([*k, n, dead[k], round(dead[k] / n, 3)])
big = [(dead[k] / n, k, n) for k, n in tax.items() if n >= 500]
big.sort()
for st in ("NC", "SC"):
    t = sum(n for k, n in tax.items() if k[0] == st)
    d = sum(dead[k] for k in tax if k[0] == st)
    print(st, "tax rows", t, "death signal", d, round(d / t, 3), "counties", sum(1 for k in tax if k[0] == st))
print("counties >=500 tax rows:", len(big), "under 2%:", sum(x[0] < .02 for x in big), "median", big[len(big) // 2][0])
print("lowest", big[:6]); print("highest", big[-4:])
