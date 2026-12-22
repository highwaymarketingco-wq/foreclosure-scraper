#!/usr/bin/env python3
"""Report-only: how many board rows carry an NC dam-safety inventory ID ("NC#####",
NID_ID) in parcel_id instead of a real tax parcel number, and which source wrote it.

Confirmed in src/foreclosure_scraper/scrapers/counties_generic/state_contamination.py:
nc_dam_safety is the ONLY Registry with id_field set (NID_ID), and _to_listing() writes
parcel_id=record_id directly -- so every row carrying this shape is nc_dam_safety's own
dam listing, not a tax row contaminated by it (enrichment_iredell_multiyear_tax.py's own
docstring already names this for Iredell's 2,840-row population: 168 of them are
nc_dam_safety's own Iredell-county rows swept into that gap list by a broad county filter,
not Iredell tax rows with a wrong parcel).

One streamed pass (board_stream.iter_board_rows -- constant memory). No board write.

  BOARD_DB=/home/opc/board.db .venv/bin/python3.12 scripts/report_dam_id_in_parcel_id.py
"""
from __future__ import annotations

import re
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from foreclosure_scraper.board_stream import iter_board_rows  # noqa: E402

_DAM_ID = re.compile(r"^NC\d+$")


def main() -> int:
    docs = ROOT / "docs" / "listings.json.gz"
    total = 0
    matches = 0
    by_county = Counter()
    by_source = Counter()
    non_dam_source_examples: list[dict] = []
    for row in iter_board_rows(docs):
        total += 1
        pid = row.get("parcel_id")
        if not pid or not _DAM_ID.match(str(pid)):
            continue
        matches += 1
        county = row.get("county") or "?"
        source = row.get("source") or "?"
        by_county[county] += 1
        by_source[source] += 1
        if "nc_dam_safety" not in source and len(non_dam_source_examples) < 10:
            non_dam_source_examples.append({"source": source, "county": county,
                                              "parcel_id": pid})

    print(f"rows scanned: {total}")
    print(f"rows with parcel_id shaped like a dam NID (^NC\\d+$): {matches}")
    print(f"by source: {dict(by_source.most_common(20))}")
    print(f"by county: {dict(by_county.most_common(40))}")
    print(f"non-nc_dam_safety sources carrying this shape (first 10): "
          f"{non_dam_source_examples}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
