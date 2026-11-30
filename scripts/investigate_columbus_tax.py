#!/usr/bin/env python3
"""Quick investigation of Columbus County NC tax site structure."""
import asyncio
from patchright.async_api import async_playwright

URL = "https://secure.webtaxpay.com/?county=columbus&state=NC"
SITEKEY = None  # Will detect from page


async def main():
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(
            headless=False,
            args=["--no-sandbox", "--disable-gpu"],
        )
        ctx = await browser.new_context(
            viewport={"width": 1280, "height": 800}
        )
        page = await ctx.new_page()

        print(f"Loading {URL}...")
        await page.goto(URL, timeout=60000)
        await asyncio.sleep(5)

        # Check for Turnstile
        content = await page.content()
        if "turnstile" in content.lower():
            print("✓ Turnstile detected")
            
            # Try to extract sitekey
            import re
            match = re.search(r'data-sitekey="([^"]+)"', content)
            if match:
                print(f"  Sitekey: {match.group(1)}")
            
        # Wait for Turnstile to auto-resolve
        print("Waiting for Turnstile to auto-resolve (30s)...")
        await asyncio.sleep(30)

        # Check if we're past the challenge
        current_url = page.url
        print(f"Current URL: {current_url}")
        
        # Look for the main interface
        content = await page.content()
        print(f"Page size: {len(content)} bytes")
        
        # Try to find search form
        forms = await page.query_selector_all("form")
        print(f"Found {len(forms)} forms")
        
        # Look for delinquent tax link/button
        links = await page.query_selector_all("a")
        for link in links[:30]:  # Check first 30 links
            text = await link.inner_text()
            if text and ("delinquent" in text.lower() or "tax" in text.lower()):
                href = await link.get_attribute("href")
                print(f"  Link: '{text.strip()}' → {href}")
        
        # Look for input fields
        inputs = await page.query_selector_all("input[type='text'], input[type='search']")
        print(f"Found {len(inputs)} text inputs")
        for inp in inputs[:10]:
            name = await inp.get_attribute("name")
            placeholder = await inp.get_attribute("placeholder")
            print(f"  Input: name={name}, placeholder={placeholder}")

        print("\n--- Waiting 60s for manual inspection ---")
        await asyncio.sleep(60)
        
        await browser.close()


if __name__ == "__main__":
    asyncio.run(main())
