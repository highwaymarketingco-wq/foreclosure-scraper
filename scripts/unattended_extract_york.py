#!/usr/bin/env python3
"""Generic York SC comps-candidate extractor for the unattended VM2 loop. Sibling
of unattended_extract_greenville.py -- same shape, different county: the real gap
(comps_tight, 80,550 rows, 0.0% coverage per docs/gap_matrix/gap_matrix_2026-12-22.json)
is the next target once Greenville's own pool exhausts.

Exit 0: wrote candidates. Exit 3: York exhausted (no candidates left), not a
failure. Exit 1: unexpected error.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

REPO = Path("/Users/cashhigh/foreclosure-scraper")
sys.path.insert(0, str(REPO / "src"))

from foreclosure_scraper.board_stream import iter_board_rows_with_detail  # noqa: E402

_LIGHT_FIELDS = (
    "state", "county", "parcel_id", "street_address", "zip_code", "case_number",
    "source_url", "listing_type", "city", "latitude", "longitude", "property_kind",
    "living_sqft", "bedrooms", "bathrooms", "year_built", "lot_size_sqft", "acreage",
    "market_value", "tax_value", "land_use", "description", "source", "raw",
)

TARGET = ("SC", "York")
MAX_ROWS = 2000

out_path = Path(sys.argv[1])
docs = REPO / "docs"
out: list[dict] = []
scanned = 0
for rec in iter_board_rows_with_detail(docs / "listings.json.gz", keys=("comps",)):
    scanned += 1
    if len(out) >= MAX_ROWS:
        break
    pair = ((rec.get("state") or "").strip().upper(), (rec.get("county") or "").strip())
    if pair != TARGET:
        continue
    raw = rec.get("raw") if isinstance(rec.get("raw"), dict) else {}
    if raw.get("comps"):
        continue
    out.append({k: rec.get(k) for k in _LIGHT_FIELDS})

print(f"scanned: {scanned:,} board rows; extracted: {len(out):,}")
if not out:
    print("no candidates left -- York exhausted")
    sys.exit(3)

with open(out_path, "w") as f:
    json.dump(out, f)
print(f"wrote {out_path}")
