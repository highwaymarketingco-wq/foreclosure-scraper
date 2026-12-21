"""Pick the next-largest county (by missing raw.comps rows) not yet in the done-list.

Used only by scripts/unattended_comps_loop.sh. Reads the done-counties file
(one "STATE,County" per line) and prints "County:STATE" for the biggest
remaining backlog, or nothing if none remain.
"""
import sys
from collections import defaultdict

sys.path.insert(0, "src")
from foreclosure_scraper.board_stream import iter_board_rows_with_detail  # noqa: E402

done_path = sys.argv[1]
done = set()
with open(done_path) as f:
    for line in f:
        line = line.strip()
        if not line:
            continue
        state, county = line.split(",", 1)
        done.add((state.strip().upper(), county.strip()))

totals = defaultdict(int)
missing = defaultdict(int)
for rec in iter_board_rows_with_detail("docs/listings.json.gz", keys=("comps",)):
    state = (rec.get("state") or "").strip().upper()
    county = (rec.get("county") or "").strip()
    if not state or not county:
        continue
    key = (state, county)
    if key in done:
        continue
    totals[key] += 1
    raw = rec.get("raw") if isinstance(rec.get("raw"), dict) else {}
    if "comps" not in raw:
        missing[key] += 1

ranked = sorted(missing.items(), key=lambda kv: -kv[1])
if ranked and ranked[0][1] > 0:
    (state, county), _m = ranked[0]
    print(f"{county}:{state}")
