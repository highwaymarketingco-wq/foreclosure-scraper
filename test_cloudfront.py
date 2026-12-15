#!/usr/bin/env python
"""Test Catalis/Avalon CloudFront wall with a real browser."""
import asyncio
from playwright.async_api import async_playwright

async def test_cloudfront_wall():
    """Test if a real browser can bypass the CloudFront block."""
    
    # The bare root that's been returning 403
    test_url = "https://d1ebsyxxbc7tep.cloudfront.net/"
    
    # Also test with a full county path
    lincoln_url = "https://d1ebsyxxbc7tep.cloudfront.net/lincolncountync"
    
    async with async_playwright() as p:
        print("Launching real Chrome browser...")
        browser = await p.chromium.launch(headless=False)  # Visible browser
        context = await browser.new_context(
            user_agent='Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36'
        )
        page = await context.new_page()
        
        print(f"\n1. Testing bare root: {test_url}")
        try:
            response = await page.goto(test_url, wait_until='networkidle', timeout=30000)
            status = response.status if response else 'no response'
            print(f"   Status: {status}")
            
            content = await page.content()
            if 'request blocked' in content.lower():
                print("   ✗ Still blocked - 'Request blocked' found in response")
            elif 'cloudfront' in content.lower() and len(content) < 2000:
                print(f"   ✗ CloudFront error page (size: {len(content)} bytes)")
                print(f"   Preview: {content[:200]}")
            else:
                print(f"   ? Unclear - got {len(content)} bytes")
                print(f"   Preview: {content[:300]}")
        except Exception as e:
            print(f"   Exception: {e}")
        
        print(f"\n2. Testing Lincoln County path: {lincoln_url}")
        try:
            response = await page.goto(lincoln_url, wait_until='networkidle', timeout=30000)
            status = response.status if response else 'no response'
            print(f"   Status: {status}")
            
            content = await page.content()
            if 'request blocked' in content.lower():
                print("   ✗ Still blocked - 'Request blocked' found in response")
            elif 'cloudfront' in content.lower() and len(content) < 2000:
                print(f"   ✗ CloudFront error page (size: {len(content)} bytes)")
            elif 'catalis' in content.lower() or 'property search' in content.lower():
                print(f"   ✓ SUCCESS - appears to be real Catalis app ({len(content)} bytes)")
                print(f"   Title: {await page.title()}")
            else:
                print(f"   ? Unclear - got {len(content)} bytes")
                print(f"   Preview: {content[:300]}")
        except Exception as e:
            print(f"   Exception: {e}")
        
        input("\nPress Enter to close browser...")
        await browser.close()

if __name__ == "__main__":
    asyncio.run(test_cloudfront_wall())
