"""Pick the next-largest county (by missing raw.comps rows) not yet in the done-list.

Used only by scripts/unattended_comps_loop.sh. Reads the done-counties file
(one "STATE,County" per line) and prints "County:STATE" for the biggest
remaining backlog, or nothing if none remain.

2026-12-22 hardening: "done" used to be a PERMANENT veto, which broke when a
county already marked done got a brand-new bulk import afterward (found live:
Columbus/Burke/Cleveland NC each re-grew to thousands of missing rows, almost
all with today's first_seen, after being marked done on a much smaller
backlog earlier the same day -- the loop then reported "no more counties"
while real, large, fresh backlogs sat untouched). Fix: a done county is
un-done for this run if its current missing rows are a) more than
_STALE_DONE_MIN_MISSING and b) mostly (> _STALE_DONE_FRESH_FRACTION) dated
today -- the same freshness signal that distinguishes a fresh reimport from a
county's normal, permanent identity-collision floor (which is always old).
"""
import sys
import time
from collections import defaultdict

sys.path.insert(0, "src")
from foreclosure_scraper.board_stream import iter_board_rows_with_detail  # noqa: E402

_STALE_DONE_MIN_MISSING = 1000
_STALE_DONE_FRESH_FRACTION = 0.5
_today = time.strftime("%Y-%m-%d")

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
missing_today = defaultdict(int)
for rec in iter_board_rows_with_detail("docs/listings.json.gz", keys=("comps",)):
    state = (rec.get("state") or "").strip().upper()
    county = (rec.get("county") or "").strip()
    if not state or not county:
        continue
    key = (state, county)
    totals[key] += 1
    raw = rec.get("raw") if isinstance(rec.get("raw"), dict) else {}
    if "comps" not in raw:
        missing[key] += 1
        if (rec.get("first_seen") or "")[:10] == _today:
            missing_today[key] += 1

stale_done = {
    key
    for key in done
    if missing.get(key, 0) >= _STALE_DONE_MIN_MISSING
    and missing_today.get(key, 0) / missing[key] > _STALE_DONE_FRESH_FRACTION
}
for key in stale_done:
    print(f"stale-done reclaimed: {key[1]}:{key[0]} missing={missing[key]}", file=sys.stderr)

eligible = {k: v for k, v in missing.items() if k not in done or k in stale_done}
ranked = sorted(eligible.items(), key=lambda kv: -kv[1])
if ranked and ranked[0][1] > 0:
    (state, county), _m = ranked[0]
    print(f"{county}:{state}")
