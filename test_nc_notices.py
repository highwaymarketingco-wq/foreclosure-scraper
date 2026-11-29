#!/usr/bin/env python3
"""Test NC Notices County scraper to see actual error."""
import asyncio
import sys
sys.path.insert(0, "src")

from foreclosure_scraper.scrapers.public_notices.nc_notices_counties import NCNoticesCounties

async def main():
    scraper = NCNoticesCounties()
    print(f"Testing {scraper.name}...")
    results = list(await scraper.fetch())
    print(f"Got {len(results)} results")
    for i, r in enumerate(results[:5]):
        print(f"{i+1}. {r.listing_type} - County: {r.county} - {r.defendant or r.case_number}")
    return results

if __name__ == "__main__":
    asyncio.run(main())
