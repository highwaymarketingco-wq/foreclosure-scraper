#!/usr/bin/env python
"""Test Charleston County SC ROD reCAPTCHA Enterprise v3."""
import asyncio
from playwright.async_api import async_playwright

async def test_charleston_rod():
    """Test if normal human-driven browsing clears the reCAPTCHA Enterprise v3 score."""
    
    # Charleston County ROD search
    base_url = "https://www.charlestoncounty.org/departments/archives-records/searchrod.php"
    
    async with async_playwright() as p:
        print("Launching real Chrome browser (non-headless)...")
        browser = await p.chromium.launch(headless=False, slow_mo=500)
        context = await browser.new_context(
            user_agent='Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36'
        )
        page = await context.new_page()
        
        print(f"\nNavigating to: {base_url}")
        await page.goto(base_url, wait_until='networkidle')
        
        print("\nPage loaded. Looking for search form...")
        
        # Check what we got
        content = await page.content()
        title = await page.title()
        print(f"Title: {title}")
        
        # Look for recaptcha
        if 'recaptcha' in content.lower() or 'g-recaptcha' in content:
            print("✓ Found reCAPTCHA elements in page")
            
            # Check for Enterprise v3
            if 'enterprise' in content.lower():
                print("  - Appears to be Enterprise version")
            
            # Look for score-based (invisible) vs checkbox
            if 'grecaptcha.execute' in content or 'action:' in content:
                print("  - Appears to be v3 (invisible/score-based)")
            elif 'g-recaptcha-response' in content:
                print("  - Has g-recaptcha-response element")
        
        # Try to interact with the search form
        print("\nLooking for search form fields...")
        
        # Common ROD search field patterns
        selectors_to_try = [
            'input[name*="name"]',
            'input[name*="grantor"]', 
            'input[name*="grantee"]',
            'input[type="text"]',
            'input[placeholder*="search"]',
            'input[placeholder*="name"]'
        ]
        
        found_input = False
        found_sel = None
        for sel in selectors_to_try:
            try:
                if await page.locator(sel).count() > 0:
                    print(f"  Found: {sel}")
                    found_input = True
                    found_sel = sel
                    break
            except:
                pass
        
        if found_input and found_sel:
            print("\n✓ Search form is accessible")
            print("\nAttempting to fill and submit a test search...")
            
            try:
                # Fill in a test name
                await page.fill(found_sel, "SMITH")
                await page.wait_for_timeout(1000)
                
                # Look for submit button
                submit_sel = None
                for s in ['button[type="submit"]', 'input[type="submit"]', 'button:text("Search")']:
                    try:
                        if await page.locator(s).count() > 0:
                            submit_sel = s
                            break
                    except:
                        pass
                
                if submit_sel:
                    print(f"Found submit button: {submit_sel}")
                    print("Clicking submit...")
                    await page.click(submit_sel)
                    await page.wait_for_load_state('networkidle', timeout=15000)
                    
                    # Check result
                    new_url = page.url
                    new_content = await page.content()
                    
                    print(f"\nResult URL: {new_url}")
                    
                    if 'docviewer.charlestoncounty.gov' in new_url:
                        print("✓ Redirected to docviewer - this is where reCAPTCHA Enterprise v3 sits")
                        
                        if 'recaptcha' in new_content.lower():
                            print("  - reCAPTCHA still present on result page")
                            
                            # Check if we can see results anyway
                            if 'result' in new_content.lower() or 'record' in new_content.lower():
                                print("  ✓ But results appear accessible despite reCAPTCHA")
                            else:
                                print("  ✗ No results visible - may be blocked by reCAPTCHA score")
                        else:
                            print("  ✓ reCAPTCHA cleared - normal browsing bypassed it")
                    else:
                        print(f"Stayed on same page or unexpected redirect")
                else:
                    print("Could not find submit button")
                    
            except Exception as e:
                print(f"Error during form interaction: {e}")
        else:
            print("✗ Could not find search form inputs")
        
        print("\n" + "="*60)
        print("Browser will stay open for manual inspection.")
        print("Press Ctrl+C in terminal when done.")
        
        # Keep browser open for manual testing
        try:
            await asyncio.sleep(300)  # 5 minutes
        except:
            pass
        
        await browser.close()

if __name__ == "__main__":
    try:
        asyncio.run(test_charleston_rod())
    except KeyboardInterrupt:
        print("\nTest interrupted by user")
