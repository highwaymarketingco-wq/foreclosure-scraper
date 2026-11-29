#!/usr/bin/env python3
"""Test Tyler probate AWS WAF 20-puzzle cap diagnosis.

Per Claude's directive 2026-11-29:
- Puzzle solving already works (enrichment_waf_oss.py with Gemini vision)
- Hard capped at 20 solved puzzles per run regardless of solve accuracy
- Solving every puzzle perfectly still stops run after 20

TASK: Diagnose the cap itself, not the solving
- Is it per session, per IP, per cookie jar, or something else?
- Does a fresh session (new IP, new cookies, wait period) raise or reset it?
- Do not spend time on puzzle-solve accuracy
"""
import asyncio
import os
import sys
sys.path.insert(0, "src")

from foreclosure_scraper.scrapers.counties_nc.nc_ecourts_estates import NCECourtsEstates

async def main():
    scraper = NCECourtsEstates()
    print(f"Testing {scraper.name}...")
    print(f"Target counties: {len(scraper.TARGET_COUNTIES)} counties")
    print("Diagnosing AWS WAF 20-puzzle cap...")
    
    # Run the scraper and watch for the cap
    results = list(await scraper.fetch())
    print(f"\nGot {len(results)} results")
    
    # Check if we hit the cap
    if len(results) == 0:
        print("⚠️ Zero results - likely hit WAF cap")
    elif len(results) < 100:
        print(f"⚠️ Suspiciously low results - may have hit cap partway through")
    
    for i, r in enumerate(results[:5]):
        print(f"{i+1}. {r.listing_type} - County: {r.county} - Owner: {r.owner_name}")
    
    return results

if __name__ == "__main__":
    asyncio.run(main())
