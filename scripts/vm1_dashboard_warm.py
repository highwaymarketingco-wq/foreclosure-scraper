#!/usr/bin/env python3
"""Run the dashboard's own first-page queries against an index file so its pages are in memory.

WHY. The hourly reindex swaps in a fresh ~9GB dashboard_board.db. The unfiltered list query
(`/api/listings` with no lens) has no index to sort by, so it walks the whole table: about 0.9s
when the file is in memory, 139s when it is not (measured 2026-12-22 on VM1 with four backfills
running). Caddy gives up at 25s, so the first visitor after a swap got a 504.

This calls the API's own query functions (imported from dashboard_api.py, pointed at the file
given), so the queries warmed are exactly the ones a page load sends and stay in step if the API
changes. It runs them twice: the second pass shows the warm time, and a page read twice is kept
in memory ahead of pages read once. Read-only. Prints one JSON line.

    python3.12 scripts/vm1_dashboard_warm.py /home/opc/dashboard/dashboard_board.disk.db
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

DASH = Path("/home/opc/dashboard")


def main() -> int:
    if len(sys.argv) != 2:
        print("usage: vm1_dashboard_warm.py <index file>", file=sys.stderr)
        return 2
    target = Path(sys.argv[1])
    if not target.exists():
        print(f"no such file: {target}", file=sys.stderr)
        return 2
    sys.path.insert(0, str(DASH))
    import dashboard_api as api  # noqa: E402 - the live API module, so the queries match it

    api.DB_PATH = target
    # What a page load sends: app.js starts on lens "foreclosure", page_size 20, deal_score_desc,
    # and offers the "dpa" lens; an outside check sends the list with no lens at all.
    page = {"page": ["1"], "page_size": ["20"], "sort": ["deal_score_desc"]}
    calls = [
        ("list_no_lens", lambda: api._query_listings({})),
        ("list_foreclosure", lambda: api._query_listings({**page, "lens": ["foreclosure"]})),
        ("list_dpa", lambda: api._query_listings({**page, "lens": ["dpa"]})),
        ("stats", api._stats),
        ("map_foreclosure", lambda: api._query_map_points({"lens": ["foreclosure"]})),
        ("map_dpa", lambda: api._query_map_points({"lens": ["dpa"]})),
    ]
    out: dict = {"file": str(target)}
    for label in ("first", "second"):
        timings = {}
        start = time.time()
        for name, fn in calls:
            t0 = time.time()
            fn()
            timings[name] = round(time.time() - t0, 2)
        out[label] = {"total_s": round(time.time() - start, 2), **timings}
    print(json.dumps(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
