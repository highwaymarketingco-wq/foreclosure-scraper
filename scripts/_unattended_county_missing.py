"""Print the current missing-comps row count for one county.

Used only by scripts/unattended_comps_loop.sh to decide when a county has
stopped gaining.
"""
import sys

sys.path.insert(0, "src")
from foreclosure_scraper.board_stream import iter_board_rows_with_detail  # noqa: E402

county, state = sys.argv[1], sys.argv[2]
target = (state.strip().upper(), county.strip())
missing = 0
for rec in iter_board_rows_with_detail("docs/listings.json.gz", keys=("comps",)):
    pair = ((rec.get("state") or "").strip().upper(), (rec.get("county") or "").strip())
    if pair == target:
        raw = rec.get("raw") if isinstance(rec.get("raw"), dict) else {}
        if "comps" not in raw:
            missing += 1
print(missing)
