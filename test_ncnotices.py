#!/usr/bin/env python
"""Test ncnotices.com detail fetch to diagnose the ASP.NET error."""
import asyncio
import re
from scrapling.fetchers import StealthyFetcher

DETAIL_GATE_TOKENS = (
    "complete the captcha",
    "complete the recaptcha",
    "must complete the",
    "i agree, view notice",
    "sorry, there was a problem loading",
)

async def test_detail_fetch(detail_url: str):
    """Attempt to fetch a detail page and report what happens."""
    revealed = {"html": ""}
    
    async def reveal(page):
        print("Page loaded, waiting for network idle...")
        try:
            await page.wait_for_load_state("networkidle", timeout=15000)
        except Exception as e:
            print(f"Network idle timeout: {e}")
        
        # Check for Turnstile widget and wait for it to resolve
        for i in range(8):
            try:
                pending = await page.evaluate(
                    "() => { const el = document.querySelector("
                    "\"[id^='cf-chl-widget'][id$='_response']\"); "
                    "return !(el && el.value && el.value.length > 0); }"
                )
                print(f"Iteration {i+1}: Turnstile pending = {pending}")
            except Exception as e:
                print(f"Iteration {i+1}: Error checking Turnstile: {e}")
                break
            
            if not pending:
                print("Turnstile resolved!")
                break
            
            try:
                await page.wait_for_timeout(1000)
            except Exception:
                break
        
        # Try to click the "View Notice" button
        for sel in (
            "#ctl00_ContentPlaceHolder1_PublicNoticeDetailsBody1_btnViewNotice",
            "input[id$='btnViewNotice']",
        ):
            try:
                print(f"Attempting to click: {sel}")
                await page.click(sel, timeout=5000)
                print(f"Clicked: {sel}")
                break
            except Exception as e:
                print(f"Could not click {sel}: {e}")
                continue
        
        # Wait for the postback
        try:
            await page.wait_for_load_state("networkidle", timeout=10000)
        except Exception as e:
            print(f"Postback network idle timeout: {e}")
        
        try:
            await page.wait_for_timeout(1200)
        except Exception:
            pass
        
        # Capture the HTML
        try:
            revealed["html"] = await page.content()
            print(f"Captured HTML length: {len(revealed['html'])}")
        except Exception as e:
            print(f"Error capturing HTML: {e}")
            revealed["html"] = ""
    
    try:
        await StealthyFetcher.async_fetch(
            detail_url, headless=True, network_idle=True, timeout=60000,
            page_action=reveal,
        )
    except Exception as exc:
        print(f"Fetch exception: {exc}")
        return None
    
    html = revealed["html"]
    if not html:
        print("No HTML captured")
        return None
    
    # Strip tags and check for gate tokens
    text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html)).strip()
    low = text.lower()
    
    print(f"\nText length: {len(text)}")
    print(f"First 500 chars: {text[:500]}")
    
    for tok in DETAIL_GATE_TOKENS:
        if tok in low:
            print(f"\n!!! GATE TOKEN FOUND: '{tok}'")
            return None
    
    # Look for the actual notice content
    if "lblContentText" in html:
        print("\nFound lblContentText in HTML")
        # Try to extract the content
        match = re.search(r'id="[^"]*lblContentText[^"]*"[^>]*>(.*?)</span>', html, re.DOTALL | re.IGNORECASE)
        if match:
            content = match.group(1).strip()
            if content and len(content) > 50:
                print(f"SUCCESS: Extracted content ({len(content)} chars)")
                print(f"Content sample: {content[:300]}")
                return content
            else:
                print(f"Content span exists but is empty or too short: {content}")
        else:
            print("Could not regex match lblContentText content")
    else:
        print("lblContentText not found in HTML")
    
    return None

if __name__ == "__main__":
    # Test with a recent notice ID
    url = "https://www.ncnotices.com/Details.aspx?ID=11732766"
    print(f"Testing: {url}\n")
    result = asyncio.run(test_detail_fetch(url))
    if result:
        print(f"\n✓ SUCCESS: Retrieved {len(result)} chars of notice text")
    else:
        print("\n✗ FAILED: Could not retrieve notice text")
