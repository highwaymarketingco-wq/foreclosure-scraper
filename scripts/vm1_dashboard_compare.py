#!/usr/bin/env python3
"""Compare two dashboard index files side by side (read-only): row count by lens, coverage of
comps / market_velocity / condition_tier / lien_stack_screened, and the top 25 by deal score.

Coverage is counted on each row's stored JSON: comps = the raw.comps key is present (an empty
list is a real "looked, found none"); the other three = the key holds a value.

    python3.12 scripts/vm1_dashboard_compare.py vm1=/home/opc/dashboard/dashboard_board.db central=/dev/shm/central_test.db
"""
import json
import sqlite3
import sys

FIELDS = ("comps", "market_velocity", "condition_tier", "lien_stack_screened")
out = {}
for arg in sys.argv[1:]:
    label, path = arg.split("=", 1)
    c = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    total = c.execute("select count(*) from listings").fetchone()[0]
    sel = ", ".join(f"sum(json_type(full_json, '$.raw.{f}') is not null"
                    + ("" if f == "comps" else f" and json_type(full_json, '$.raw.{f}') not in ('null','false')") + ")"
                    for f in FIELDS)
    cov = c.execute(f"select {sel} from listings").fetchone()
    top = c.execute("select rowid_key, deal_score, lens, listing_type, county, state, street_address, "
                    "as_is_value, triage from listings order by deal_score desc, rowid_key limit 25").fetchall()
    out[label] = {
        "file": path, "index_rows": total,
        "by_lens": dict(c.execute("select lens, count(*) from listings group by lens").fetchall()),
        "coverage": {f: {"rows": n, "pct": round(100.0 * n / total, 1)} for f, n in zip(FIELDS, cov)},
        "top25": [list(r) for r in top],
    }
print(json.dumps(out, indent=1))
