"""Scrape-here, write-elsewhere split for NcItsPublicTax, for a machine whose disk can't
safely hold a real board write right now (2026-12-17, VM2 disk-guard incident).

THE PROBLEM THIS SOLVES. land_nc_its_public_tax.py's own append_new_rows() call can fail a
DISK GUARD (web_artifact._count_guard_and_backup) when the local board is too close to full for
the write's old-file/backup/new-tmp overlap -- confirmed live on VM2 2026-12-17 (Onslow: 178
genuinely-new rows, fetch succeeded, append refused, nothing written, nothing corrupted). The
existing cross-machine pattern for this shape of problem (PATCH_EXPORT_DIR / patch_existing_rows(),
scripts/sync_vm_patch_exports.py) is identity-keyed PATCHES to rows that already exist on the
destination board -- it has no equivalent for genuinely NEW rows, because patch_existing_rows()
reports every row "not_found" against a county that isn't on the board at all yet (see its own
docstring: "unlike append_new_rows(), a patch pass has no legitimate first ever write case").

THE FIX. Run the exact same fetch + existing-keys dedupe as land_nc_its_public_tax.py (verbatim
logic, same streaming board read, same Listing.dedupe_key() matching), but instead of calling
append_new_rows() here, serialize the resulting `new_listings` (Listing.model_dump(mode="json"),
a plain pydantic round-trip, not the ad-hoc PATCH_EXPORT_DIR shape) to one JSON file. Nothing in
this script touches board_lock or any board file -- it is read-only against the board (a cheap
streaming scan for existing_keys) plus live HTTP against the county portal, so it carries none
of the destination machine's disk risk. A human/another script then moves that file to a machine
with real headroom and runs apply_exported_listings.py there, which is a thin wrapper around the
same, unmodified append_new_rows() every other landing script already uses and trusts.

    python scripts/export_new_listings_for_county.py --county Onslow --out /tmp/onslow_new.json
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--county", action="append", required=True,
                     help="county name, repeatable (e.g. --county Onslow --county Anson)")
    ap.add_argument("--county-budget-s", type=float, default=None)
    ap.add_argument("--out", required=True, help="where to write the exported JSON")
    args = ap.parse_args()

    os.environ["ITS_TAX_COUNTIES"] = ",".join(args.county)
    if args.county_budget_s:
        os.environ["ITS_TAX_COUNTY_BUDGET_S"] = str(args.county_budget_s)

    from foreclosure_scraper.board_stream import iter_board_rows
    from foreclosure_scraper.models import Listing
    from foreclosure_scraper.scrapers.counties_nc.nc_its_public_tax import NcItsPublicTax

    docs_dir = REPO / "docs"

    print(f"fetching NcItsPublicTax scoped to {args.county} "
          f"(ITS_TAX_COUNTIES={os.environ['ITS_TAX_COUNTIES']})...")
    s = NcItsPublicTax()
    listings = asyncio.run(s.safe_run())
    print(f"outcome={s.last_outcome} reason={s.last_reason!r} classified={len(listings)} "
          f"stats={getattr(s, 'county_stats', {})}")
    if not listings:
        print("nothing to export.")
        Path(args.out).write_text(json.dumps({"county": args.county, "new_listings": []}))
        return 0

    print("checking against existing board for already-known keys (read-only, no board_lock)...")
    existing_keys: set[str] = set()
    for rec in iter_board_rows(docs_dir / "listings.json.gz"):
        light = Listing.model_construct(**{
            k: rec.get(k) for k in
            ("state", "county", "parcel_id", "street_address", "zip_code",
             "case_number", "source_url", "listing_type")
        })
        try:
            existing_keys.add(light.dedupe_key())
        except Exception:  # noqa: BLE001
            continue

    new_listings = []
    seen: set[str] = set()
    for li in listings:
        try:
            key = li.dedupe_key()
        except Exception:  # noqa: BLE001
            continue
        if key in existing_keys or key in seen:
            continue
        seen.add(key)
        new_listings.append(li)

    print(f"genuinely new (not already on board): {len(new_listings)} of {len(listings)}")
    payload = {
        "county": args.county,
        "source": "counties_nc.nc_its_public_tax",
        "exported_at": __import__("datetime").datetime.utcnow().isoformat() + "Z",
        "host": os.uname().nodename if hasattr(os, "uname") else "unknown",
        "new_listings": [li.model_dump(mode="json") for li in new_listings],
    }
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(payload, ensure_ascii=False))
    print(f"wrote {len(new_listings)} listing(s) to {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
