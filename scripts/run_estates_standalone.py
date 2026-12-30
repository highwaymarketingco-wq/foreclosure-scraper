#!/usr/bin/env python3
"""Run nc_ecourts_estates standalone and save results to data/.

Env vars:
  NC_ESTATES_LOOKBACK_DAYS  Lookback window (default 120, set 200 for ~40K hits)
  NC_ESTATES_PARALLEL       Concurrent county workers (default 1, set 10 for 10x speedup)
  NC_ESTATES_COUNTIES       Comma-separated county filter (optional)
"""
import asyncio, json, os, sys, time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
os.chdir(ROOT)
sys.path.insert(0, str(ROOT / "src"))

os.environ.setdefault("NC_ESTATES_NO_HTTP", "0")
os.environ.setdefault("TWOCAPTCHA_API_KEY", open(".secrets/2captcha_api_key.txt").read().strip())

lookback = os.environ.get("NC_ESTATES_LOOKBACK_DAYS", "120")
parallel = os.environ.get("NC_ESTATES_PARALLEL", "1")
print(f"Config: lookback={lookback}d, parallel={parallel} workers", flush=True)

from foreclosure_scraper.scrapers.counties_nc.nc_ecourts_estates import NCECourtsEstates

async def main():
    out = ROOT / "data" / "nc_ecourts_estates.jsonl"
    out.parent.mkdir(exist_ok=True)

    scraper = NCECourtsEstates()
    print(f"Running {scraper.slug} (timeout={scraper.timeout_s}s)...", flush=True)
    t0 = time.time()
    results = await scraper.safe_run()
    elapsed = time.time() - t0

    print(f"Outcome: {scraper.last_outcome} ({scraper.last_reason})", flush=True)
    print(f"Collected {len(results)} listings in {elapsed:.0f}s", flush=True)

    # Write results (overwrite — dedup happens at board load)
    with open(out, "w") as f:
        for li in results:
            f.write(li.model_dump_json() + "\n")

    print(f"Wrote {len(results)} records to {out}", flush=True)
    print(f"File size: {out.stat().st_size / 1024:.0f}KB", flush=True)

    # Show sample
    for r in results[:5]:
        print(f"  {r.county}: case={r.case_number} owner={r.owner_name}", flush=True)

asyncio.run(main())
