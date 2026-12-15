#!/usr/bin/env python3
"""
NCPTS LRC enrichment for listings missing coordinates.

For each NC listing without lat/lon that has raw.nc_ptscloud_delinquent_tax
data (tenant + parcel number), queries the LRC API to get:
  - Property street address (fills street_address, city, zip_code)
  - Assessed value (totalPropertyValue)
  - Building details (year_built, bedrooms, heatedArea/sqft)
  - Acreage, zoning
  - Deed book/page/date, sale price
  - Mailing address
  - Parcel photo URL, tax bill URL

Fills whichever of the above the LRC has and the listing doesn't yet. (The
LRC response carries no lat/lon -- despite this docstring's own prior claim,
enrich_one() never wrote latitude/longitude; corrected here. Geocoding the
address this script fills is a separate job: resolver_backfill_geocode.py's.)

BOARD I/O REWRITE (2026-12-15, same pattern as resolve_anderson_from_roll.py's
and resolver_backfill_parcel.py's 2026-12-14/2026-09-29 rewrites): used to
load_board() the whole board (~2.8GB on this 8GB Mac) purely to find and
mutate a real but modest subset -- 14,695 of 913,536 rows today match this
script's filter (NC, no coords, no raw['ncpts_lrc'] flag yet, carries
raw['nc_ptscloud_delinquent_tax'] with both tenant and parcel). Checked this
population is NOT already covered by the scheduled, already board-I/O-rewritten
lrcpwa_refresh.py/enrich_lrcpwa_parcel() pipeline (same underlying
lrcpwa.ncptscloud.com API): that pipeline requires listing.parcel_id to
already be set (it fills the ADDRESS from an existing top-level parcel
number); this script's targets carry their parcel number only inside the
nc_ptscloud_delinquent_tax sidecar, not yet on the top-level field, so they
are invisible to that pipeline's own filter -- a genuine, separate gap, not
duplicate work.

Fixed the same way as resolve_anderson_from_roll.py: stream the board once
via board_stream.iter_board_rows() with a cheap dict-level pre-filter
(_is_candidate) before ever calling Listing.model_validate() -- only the
~14,695 candidates are materialized as real Listing objects. A thin,
identity-only construct would not do here: enrich_one() reads existing typed
fields (assessed_value, acreage, year_built, ...) before deciding whether to
fill them, so it needs the row's REAL current values, not pydantic defaults
that would read as "nothing there yet" and cause it to overwrite real data.
dedupe_key() is captured per target BEFORE enrich_one() runs, not after:
enrich_one() can set listing.parcel_id and listing.street_address for the
first time on a row that had neither, which would jump dedupe_key() from its
case_number/address branch to its (different, stronger) parcel branch -- the
same identity-capture hazard resolver_backfill_parcel.py's own comment
names, applicable here because this script's targets, by construction, may
lack both fields today.

Checkpoints every CHECKPOINT_EVERY_BATCHES batches via patch_existing_rows()
(resolver_backfill_parcel.py's own pattern) instead of write_artifact() with
the whole board -- the original's per-batch write_artifact() call paid the
whole board's size every checkpoint; patch_existing_rows() only pays for the
rows actually changed since the last one. Added --dry-run and --limit (this
script had neither before), matching every sibling script's own interface.
The NCPTS network logic itself (search_by_parcel, get_parcel_detail,
enrich_one) is unchanged.

    python scripts/run_ncpts_lrc.py --dry-run
    python scripts/run_ncpts_lrc.py --limit 50   # testing
    python scripts/run_ncpts_lrc.py
"""
from __future__ import annotations

import argparse
import asyncio
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))

import httpx  # noqa: E402

from foreclosure_scraper.board_stream import iter_board_rows  # noqa: E402
from foreclosure_scraper.models import Listing  # noqa: E402
from foreclosure_scraper.web_artifact import board_lock, patch_existing_rows  # noqa: E402

DOCS = REPO / "docs"
BASE = "https://lrcpwa.ncptscloud.com"
SEARCH_URL = f"{BASE}/api/SimpleParcelSearch"
DETAIL_URL = f"{BASE}/api/getParcelDetails"
BATCH_SIZE = 100                # network-politeness batch size; unrelated to board writes
CHECKPOINT_EVERY_BATCHES = 20   # ~2,000 rows between patch_existing_rows() checkpoints
MAX_CONCURRENT = 5  # be polite to NCPTS


async def search_by_parcel(client, tenant, parcel_num):
    """Search NCPTS LRC by parcel number. Returns list of results."""
    try:
        resp = await client.get(SEARCH_URL, params={
            "query": str(parcel_num), "pageSize": 5, "pageIndex": 0,
        }, headers={"X-Tenant": tenant, "Accept": "application/json"}, timeout=15.0)
        if resp.status_code != 200:
            return []
        data = resp.json()
        return data.get("results", [])
    except Exception:
        return []


async def get_parcel_detail(client, tenant, parcel_id):
    """Get full CAMA details for a parcel."""
    try:
        resp = await client.get(DETAIL_URL, params={
            "ParcelId": str(parcel_id),
        }, headers={"X-Tenant": tenant, "Accept": "application/json"}, timeout=15.0)
        if resp.status_code != 200:
            return None
        return resp.json()
    except Exception:
        return None


async def enrich_one(client, listing, tenant, parcel_num):
    """Search by parcel, get details, fill listing fields."""
    results = await search_by_parcel(client, tenant, parcel_num)
    if not results:
        return False

    # Take first match (parcel number search is exact)
    matched = results[0]
    parcel_id = matched.get("id")
    if not parcel_id:
        return False

    # Fill property address from search result if available
    prop_addr = matched.get("propertyAddress1")
    if prop_addr and (not listing.street_address or listing.street_address in (None, "None", "")):
        listing.street_address = prop_addr
    prop_addr2 = matched.get("propertyAddress2")
    if prop_addr2 and not listing.city:
        listing.city = prop_addr2

    # Get full details
    detail = await get_parcel_detail(client, tenant, parcel_id)
    if not detail:
        # Still save the address from search results
        if prop_addr:
            if not isinstance(listing.raw, dict):
                listing.raw = {}
            listing.raw.setdefault("ncpts_lrc", True)
            return True
        return False

    # Fill listing fields — never overwrite good data
    if not listing.owner_name and detail.get("primaryOwnerName"):
        listing.owner_name = detail["primaryOwnerName"]

    if not listing.parcel_id and detail.get("formattedPin"):
        listing.parcel_id = detail["formattedPin"]

    # Assessed value — THE KEY FIELD for equity engine
    if not listing.assessed_value and detail.get("totalPropertyValue"):
        try:
            listing.assessed_value = float(detail["totalPropertyValue"])
        except (TypeError, ValueError):
            pass

    if not listing.acreage and detail.get("acreage"):
        try:
            listing.acreage = float(detail["acreage"])
        except (TypeError, ValueError):
            pass

    if not listing.zoning and detail.get("zoning"):
        listing.zoning = detail["zoning"]

    if not listing.year_built:
        buildings = detail.get("buildings", [])
        if buildings and buildings[0].get("yearBuilt"):
            try:
                listing.year_built = int(buildings[0]["yearBuilt"])
            except (TypeError, ValueError):
                pass

    if not listing.bedrooms:
        buildings = detail.get("buildings", [])
        if buildings and buildings[0].get("bedrooms"):
            try:
                listing.bedrooms = float(buildings[0]["bedrooms"])
            except (TypeError, ValueError):
                pass

    if not listing.living_sqft and detail.get("heatedArea"):
        try:
            listing.living_sqft = float(detail["heatedArea"])
        except (TypeError, ValueError):
            pass

    # Store everything in raw
    if not isinstance(listing.raw, dict):
        listing.raw = {}
    raw_update = {"ncpts_lrc": True}

    # Property address (overwrite if we now have one)
    if detail.get("propertyAddress1"):
        raw_update["lrc_property_address"] = detail["propertyAddress1"]
    if detail.get("propertyAddress2"):
        raw_update["lrc_property_city"] = detail["propertyAddress2"]

    # Mailing address
    if detail.get("mailingAddress1"):
        raw_update["mailing_address"] = {
            "line1": detail.get("mailingAddress1"),
            "line2": detail.get("mailingAddress2"),
            "city": detail.get("mailingAddressCity"),
            "state": detail.get("mailingAddressState"),
            "zip": detail.get("mailingAddressZip"),
        }

    # Deed info
    if detail.get("deedBook"):
        raw_update["deed"] = {
            "book": detail.get("deedBook"),
            "page": detail.get("deedPage"),
            "date": detail.get("deedDate"),
            "sale_price": detail.get("packageSalePrice"),
        }

    # Land/building assessed values
    if detail.get("totalLandValueAssessed"):
        raw_update["land_value_assessed"] = detail["totalLandValueAssessed"]
    if detail.get("totalBuildingValueAssessed"):
        raw_update["building_value_assessed"] = detail["totalBuildingValueAssessed"]

    # URLs
    if detail.get("taxBillUrl"):
        raw_update["tax_bill_url"] = detail["taxBillUrl"]
    if detail.get("deedBookUrl"):
        raw_update["deed_book_url"] = detail["deedBookUrl"]
    if detail.get("parcelPhotoPath"):
        raw_update["parcel_photo_url"] = detail["parcelPhotoPath"]

    # Building details
    buildings = detail.get("buildings", [])
    if buildings:
        b = buildings[0]
        raw_update["building"] = {
            "year_built": b.get("yearBuilt"),
            "bedrooms": b.get("bedrooms"),
            "heated_area": b.get("heatedArea"),
            "total_units": b.get("totalUnits"),
            "baths": b.get("baths"),
        }

    # Land use
    if detail.get("landUse"):
        raw_update["land_use"] = detail["landUse"]

    listing.raw = {**listing.raw, **raw_update}
    return True


def _is_candidate(rec: dict) -> tuple[str, str] | None:
    """Return (tenant, parcel) when rec is NC, has no coords, no raw['ncpts_lrc'] flag yet,
    and carries raw['nc_ptscloud_delinquent_tax'] with both tenant and parcel; else None."""
    if rec.get("state") != "NC":
        return None
    if rec.get("latitude") and rec.get("longitude"):
        return None
    raw = rec.get("raw")
    if not isinstance(raw, dict):
        return None
    if raw.get("ncpts_lrc"):
        return None
    ncpts = raw.get("nc_ptscloud_delinquent_tax")
    if isinstance(ncpts, dict) and ncpts.get("tenant") and ncpts.get("parcel"):
        return (ncpts["tenant"], ncpts["parcel"])
    return None


def _dedupe_key(li) -> str | None:
    try:
        return li.dedupe_key()
    except Exception:  # noqa: BLE001 - a row too malformed to key is simply skipped
        return None


def _diff_dump(before: dict, after: dict) -> dict | None:
    """Every top-level field that changed since `before` (a Listing.model_dump(mode="json")
    snapshot taken pre-mutation), plus a one-level raw sub-diff matching patch_existing_rows'
    own merge depth. None when nothing changed. Field-agnostic, same as
    resolve_anderson_from_roll.py's _diff_dump() -- needs no enumeration of enrich_one()'s
    own long field list to stay correct if that list grows."""
    patch: dict = {}
    for key, before_val in before.items():
        if key == "raw":
            continue
        after_val = after.get(key)
        if after_val != before_val:
            patch[key] = after_val
    raw_before = before.get("raw") if isinstance(before.get("raw"), dict) else {}
    raw_after = after.get("raw") if isinstance(after.get("raw"), dict) else {}
    raw_patch = {k: v for k, v in raw_after.items() if raw_before.get(k) != v}
    if raw_patch:
        patch["raw"] = raw_patch
    return patch or None


async def _run_batch(client, sem, batch_targets, batch_tp, counters):
    async def _do_one(li, tenant, parcel):
        async with sem:
            try:
                if await enrich_one(client, li, tenant, parcel):
                    counters["enriched"] += 1
            except Exception:
                pass
            counters["processed"] += 1

    await asyncio.gather(*(_do_one(li, t, p) for li, (t, p) in zip(batch_targets, batch_tp)),
                         return_exceptions=True)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--limit", type=int, default=None, help="Cap total targets processed (testing)")
    args = ap.parse_args()

    t0 = time.time()
    print("[1] Streaming board for targets...")
    scanned = 0
    targets: list[Listing] = []
    tenants_parcels: list[tuple[str, str]] = []
    for rec in iter_board_rows(DOCS / "listings.json.gz"):
        scanned += 1
        hit = _is_candidate(rec)
        if hit is None:
            continue
        try:
            li = Listing.model_validate(rec)
        except Exception:  # noqa: BLE001 - a malformed row must not crash the whole run
            continue
        targets.append(li)
        tenants_parcels.append(hit)

    print(f"    board rows: {scanned:,}")
    print(f"    NC listings without coords, with nc_ptscloud parcel data: {len(targets):,}")

    if args.limit:
        targets = targets[: args.limit]
        tenants_parcels = tenants_parcels[: args.limit]
        print(f"    --limit applied: {len(targets):,}")

    if not targets:
        print("    Nothing to enrich. Done.")
        return 0

    if args.dry_run:
        print("\nDRY RUN — nothing written.")
        return 0

    # Identity captured BEFORE enrich_one() runs -- see module docstring.
    pre = [(_dedupe_key(li), li.model_dump(mode="json")) for li in targets]
    key_counts: dict = {}
    for key, _ in pre:
        if key is not None:
            key_counts[key] = key_counts.get(key, 0) + 1

    print(f"\n[2] Querying NCPTS LRC API (concurrency={MAX_CONCURRENT})...")
    sem = asyncio.Semaphore(MAX_CONCURRENT)
    counters = {"enriched": 0, "processed": 0}
    batch_start = time.time()
    pending_patches: dict[str, dict] = {}

    with board_lock(REPO, owner="run_ncpts_lrc"):
        total_batches = (len(targets) + BATCH_SIZE - 1) // BATCH_SIZE
        for start in range(0, len(targets), BATCH_SIZE):
            batch_num = start // BATCH_SIZE + 1
            idxs = range(start, min(start + BATCH_SIZE, len(targets)))
            batch_targets = [targets[i] for i in idxs]
            batch_tp = [tenants_parcels[i] for i in idxs]

            async def _run():
                async with httpx.AsyncClient() as client:
                    await _run_batch(client, sem, batch_targets, batch_tp, counters)
            asyncio.run(_run())

            elapsed = time.time() - batch_start
            done = min(start + BATCH_SIZE, len(targets))
            rate = done / elapsed if elapsed > 0 else 0
            remaining = (len(targets) - done) / rate if rate > 0 else 0
            print(f"  Batch {batch_num}/{total_batches}: {counters['processed']:,}/{len(targets):,} | "
                  f"Enriched: {counters['enriched']:,} | Rate: {rate:.1f}/s | ETA: {remaining:.0f}s",
                  flush=True)

            for i in idxs:
                key, before = pre[i]
                if key is None or key_counts.get(key, 0) > 1:
                    continue
                patch = _diff_dump(before, targets[i].model_dump(mode="json"))
                if patch is not None:
                    pending_patches[key] = patch

            if batch_num % CHECKPOINT_EVERY_BATCHES == 0 and pending_patches:
                stats = patch_existing_rows(
                    pending_patches, {"run_ncpts_lrc_checkpoint": counters["enriched"]}, docs_dir=DOCS)
                print(f"  [checkpoint] patched {stats['applied']}/{len(pending_patches)} rows "
                      f"at batch {batch_num}/{total_batches}", flush=True)
                pending_patches = {}

        print("\n[3] Final checkpoint...")
        if pending_patches:
            stats = patch_existing_rows(
                pending_patches, {"run_ncpts_lrc": counters["enriched"]}, docs_dir=DOCS)
            print(f"  patched {stats['applied']}/{len(pending_patches)} rows")
        else:
            print("  nothing left to patch")

    elapsed = time.time() - t0
    print(f"\n{'='*60}")
    print(f"COMPLETE: {counters['enriched']:,} listings enriched via NCPTS LRC")
    print(f"  Time: {elapsed:.0f}s")
    print("  Next: run resolver_backfill_geocode.py to backfill coords from new addresses")
    print(f"{'='*60}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
