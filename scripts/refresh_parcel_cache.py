#!/usr/bin/env python3
"""Weekly parcel-cache refresh — bulk-download every configured county's parcel
layer into local SQLite (completeness-verified, overwrite-in-place). Runs just READ
the cache via parcel_cache.lookup(); this job is the only thing that hits the county
GIS in bulk. Schedule weekly (parcels are slow-moving). ~5-10 min for all counties.

    python scripts/refresh_parcel_cache.py               # all configured counties
    python scripts/refresh_parcel_cache.py Buncombe      # one county
    python scripts/refresh_parcel_cache.py Beaufort:SC   # the SC half of a two-state name
"""
from __future__ import annotations
import asyncio, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
from foreclosure_scraper import parcel_cache  # noqa: E402
from foreclosure_scraper.parcel_cache import (  # noqa: E402
    PARCEL_LAYERS, SC_DUAL_LAYERS, cache_age_days, refresh_county)

# Not requested at all: there is nothing this generic downloader may or can do.
SKIP = {
    "Williamsburg": "built by scripts/ingest_williamsburg_wthgis_parcels.py",
    "Jasper": "county layer now answers 'Token Required' (2026-12-28); not requested",
}
# Still requested every week so a recovery is picked up. A failure to even read the
# row count keeps the old cache and does not fail the job; any other failure does.
SOURCE_DOWN = {
    "Charleston": "county REST directory answers 404 (2026-12-28)",
    "Dorchester": "county GIS host times out",
    "Georgetown": "county GIS host sends an unverifiable TLS certificate chain",
}


def onemap_cached() -> list[str]:
    """NC counties with a cache built off the statewide layer and no PARCEL_LAYERS entry.
    The weekly job never re-read them, so their values were withheld as stale."""
    listed = {c.lower() for c in PARCEL_LAYERS}
    out = set()
    for p in parcel_cache.CACHE_DIR.glob("*.sqlite"):
        stem = p.stem.removesuffix("_nc")     # dual-state names are cached as <name>_nc
        name = parcel_cache._nc_name_ci(stem.replace("_", " "))
        if not name or name.lower() in listed:
            continue
        if parcel_cache._db_path(name, "NC") == p:
            out.add(name)
        elif (name in parcel_cache.DUAL_STATE_COUNTIES and p.stem == name.lower()
                and p.stat().st_size):
            out.add(name)     # built before the name needed a state: lookup() no longer reads it
    return sorted(out)


def targets(argv: list[str]) -> list[tuple[str, str | None]]:
    """(county, state) pairs. "Name:SC" names the SC half of a DUAL_STATE_COUNTIES county
    (parcel_cache.SC_DUAL_LAYERS); a bare name keeps its old meaning."""
    if not argv:
        return ([(c, None) for c in PARCEL_LAYERS] + [(c, "SC") for c in SC_DUAL_LAYERS]
                + [(c, None) for c in onemap_cached()])
    out = []
    for a in argv:
        name, _, st = a.partition(":")
        out.append((name, st.strip().upper() or None))
    return out


async def main() -> int:
    ok = bad = kept = skipped = 0
    for county, state in targets(sys.argv[1:]):
        label = f"{county}:{state}" if state else county
        if county in SKIP:
            skipped += 1
            print(f"  [SKIP] {label:14} {SKIP[county]}")
            continue
        r = await refresh_county(county, state)
        if r.get("ok"):
            ok += 1
            print(f"  [OK]   {label:14} {r['downloaded']:>7,}/{r['expected']:,} parcels "
                  f"{r['seconds']:>5}s {r['mb']:>5} MB")
        elif (county in SOURCE_DOWN and str(r.get("error", "")).startswith("count:")
              and (age := cache_age_days(county, state)) is not None):
            kept += 1
            print(f"  [KEPT] {label:14} {SOURCE_DOWN[county]}; old cache kept, {age:.0f} days old")
        else:
            bad += 1
            print(f"  [FAIL] {label:14} {r.get('error','?')}  "
                  f"(downloaded {r.get('downloaded')}/{r.get('expected')})")
    print(f"\n{ok} refreshed, {bad} failed, {kept} source down (old cache kept), "
          f"{skipped} skipped. Cache: data/parcel_cache/")
    return 0 if bad == 0 else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
