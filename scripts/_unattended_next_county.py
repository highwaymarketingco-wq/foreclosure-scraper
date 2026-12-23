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

2026-12-22 not-applicable fix: "missing" here must count the same rows
scripts/backfill_comps.py's select_candidates() would actually try to fill --
a personal-property-bill row, a registry-site/bank-owned/listed-for-sale row,
or a row with no street_address can never get a real comp, and backfill_comps.py
already skips them as not-applicable. Without the same skip here, a county
whose entire "missing" count is such rows (Columbus NC after the source-hunt
session's deliberate comps reset: 5,416 not-applicable, 0 real candidates)
looks like a huge fresh backlog by this module's own freshness heuristic,
gets reclaimed every single pass, and the loop never advances past it --
found live, 21:38-21:55, five identical reclaim-and-stall cycles on Columbus
while real backlogs elsewhere went untouched. _COMPS_NOT_APPLICABLE_BOARD_
CATEGORIES mirrors backfill_comps.py's own set; keep the two in sync.
"""
import sys
import time
from collections import defaultdict

sys.path.insert(0, "src")
from foreclosure_scraper.board_stream import iter_board_rows_with_detail  # noqa: E402

_STALE_DONE_MIN_MISSING = 1000
_STALE_DONE_FRESH_FRACTION = 0.5

_COMPS_NOT_APPLICABLE_BOARD_CATEGORIES = frozenset(
    {"personal_property_bill", "registry_site", "bank_owned", "listed_for_sale"}
)


def _comps_not_applicable(rec: dict, raw: dict) -> bool:
    """Same not-applicable gate as backfill_comps.py's select_candidates() -- a row this
    describes can never get a real comp, so it must never count toward a county's
    "missing" backlog here either."""
    return bool(
        raw.get("not_a_lead_reason")
        or raw.get("board_category") in _COMPS_NOT_APPLICABLE_BOARD_CATEGORIES
        or not (rec.get("street_address") or "").strip()
    )


def is_stale_done(missing_count: int, missing_today_count: int) -> bool:
    """True if a done county's current backlog looks like a fresh reimport
    (large, and mostly dated today) rather than its normal, permanent floor
    (always old, since a collision floor can't ever be re-resolved by rerunning)."""
    if missing_count < _STALE_DONE_MIN_MISSING:
        return False
    return (missing_today_count / missing_count) > _STALE_DONE_FRESH_FRACTION


def read_done(done_path):
    done = set()
    with open(done_path) as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            state, county = line.split(",", 1)
            done.add((state.strip().upper(), county.strip()))
    return done


def pick_next_county(done_path, board_path="docs/listings.json.gz", today=None):
    """Returns ("County:STATE", stale_done_keys) for the biggest eligible
    backlog, or (None, stale_done_keys) if nothing is eligible."""
    today = today or time.strftime("%Y-%m-%d")
    done = read_done(done_path)

    missing = defaultdict(int)
    missing_today = defaultdict(int)
    for rec in iter_board_rows_with_detail(
            board_path, keys=("comps", "not_a_lead_reason", "board_category")):
        state = (rec.get("state") or "").strip().upper()
        county = (rec.get("county") or "").strip()
        if not state or not county:
            continue
        key = (state, county)
        raw = rec.get("raw") if isinstance(rec.get("raw"), dict) else {}
        if "comps" not in raw and not _comps_not_applicable(rec, raw):
            missing[key] += 1
            if (rec.get("first_seen") or "")[:10] == today:
                missing_today[key] += 1

    stale_done = {
        key for key in done if is_stale_done(missing.get(key, 0), missing_today.get(key, 0))
    }

    eligible = {k: v for k, v in missing.items() if k not in done or k in stale_done}
    ranked = sorted(eligible.items(), key=lambda kv: -kv[1])
    if ranked and ranked[0][1] > 0:
        (state, county), _m = ranked[0]
        return f"{county}:{state}", stale_done
    return None, stale_done


if __name__ == "__main__":
    next_county, stale_done = pick_next_county(sys.argv[1])
    missing_counts = {}  # for the stderr line below; recomputed cheaply is not worth it here
    for key in stale_done:
        print(f"stale-done reclaimed: {key[1]}:{key[0]}", file=sys.stderr)
    if next_county:
        print(next_county)
