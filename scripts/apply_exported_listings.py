"""Mac (or any machine with real disk headroom) side of export_new_listings_for_county.py's
scrape-here/write-elsewhere split -- see that script's own docstring for why this exists
(2026-12-17 VM2 disk-guard incident: append_new_rows() refused a real write because the local
board was too close to full for the write's old-file/backup/new-tmp overlap, not because of
anything wrong with the scraped data itself).

Loads one or more exported JSON files (Listing.model_dump(mode="json") round-trip, written by
export_new_listings_for_county.py), reconstructs real Listing objects, and calls the SAME
unmodified append_new_rows() every other landing script in this codebase already uses -- under
this machine's own board_lock(), against THIS machine's own board. No new board-write code
path: this is a thin loader in front of existing, already-trusted machinery.

    python scripts/apply_exported_listings.py /tmp/onslow_new.json
    python scripts/apply_exported_listings.py /tmp/*_new.json  # shell-globbed, several at once
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))

from foreclosure_scraper.models import Listing  # noqa: E402
from foreclosure_scraper.web_artifact import (  # noqa: E402
    append_new_rows, board_lock, board_patch_size_state,
)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("files", nargs="+", help="exported JSON file(s) to apply")
    ap.add_argument("--allow-large", action="store_true")
    args = ap.parse_args()

    docs_dir = REPO / "docs"
    size_state = board_patch_size_state(docs_dir)
    if not size_state["ok"] and not args.allow_large:
        print(f"REFUSING: {size_state['reason']}. Re-run with --allow-large.")
        return 1

    all_new: list[Listing] = []
    by_source: dict[str, int] = {}
    for fp in args.files:
        payload = json.loads(Path(fp).read_text())
        county = payload.get("county")
        source = payload.get("source", "counties_nc.nc_its_public_tax")
        raw = payload.get("new_listings") or []
        listings = [Listing.model_validate(r) for r in raw]
        print(f"{fp}: county={county} host={payload.get('host')} "
              f"exported_at={payload.get('exported_at')} -> {len(listings)} listing(s)")
        all_new.extend(listings)
        by_source[source] = by_source.get(source, 0) + len(listings)

    if not all_new:
        print("nothing to apply.")
        return 0

    # Re-check against THIS machine's current board -- the export already deduped against the
    # VM's board at export time, but this machine's board can genuinely differ (see the known
    # Mac/VM divergence), so the real guard is append_new_rows()'s own existing-key check, not
    # a promise carried over from the export side.
    print(f"applying {len(all_new)} listing(s) ({by_source}) under board_lock()...")
    with board_lock(REPO, owner="apply_exported_listings", wait=900, poll=10, exclusive=True):
        stats = append_new_rows(all_new, by_source, docs_dir=docs_dir)
    print(f"append_new_rows: {stats}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
