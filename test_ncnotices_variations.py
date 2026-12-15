#!/usr/bin/env python
"""Test variations to work around the ncnotices.com ASP.NET error."""
import asyncio
import re
from scrapling.fetchers import StealthyFetcher

async def test_variation_1(detail_url: str):
    """Variation 1: Wait longer before clicking (let page fully settle)."""
    print("\n=== VARIATION 1: Longer wait before clicking ===")
    revealed = {"html": ""}
    
    async def reveal(page):
        await page.wait_for_load_state("networkidle", timeout=20000)
        
        # Wait much longer for Turnstile
        for i in range(15):
            try:
                pending = await page.evaluate(
                    "() => { const el = document.querySelector("
                    "\"[id^='cf-chl-widget'][id$='_response']\"); "
                    "return !(el && el.value && el.value.length > 0); }"
                )
                if not pending:
                    print(f"Turnstile resolved at iteration {i+1}")
                    break
                await page.wait_for_timeout(1000)
            except Exception:
                break
        
        # Extra wait to let page fully settle
        print("Waiting extra 5 seconds for page to settle...")
        await page.wait_for_timeout(5000)
        
        # Click
        try:
            await page.click("#ctl00_ContentPlaceHolder1_PublicNoticeDetailsBody1_btnViewNotice", timeout=5000)
            print("Button clicked")
        except Exception as e:
            print(f"Click failed: {e}")
            revealed["html"] = ""
            return
        
        await page.wait_for_load_state("networkidle", timeout=15000)
        await page.wait_for_timeout(2000)
        revealed["html"] = await page.content()
    
    try:
        await StealthyFetcher.async_fetch(
            detail_url, headless=True, network_idle=True, timeout=90000,
            page_action=reveal,
        )
    except Exception as exc:
        print(f"Exception: {exc}")
        return None
    
    text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", revealed["html"])).strip()
    if "sorry, there was a problem loading" in text.lower():
        print("✗ Still got ASP.NET error")
        return None
    if len(text) > 2000 and "lblContentText" in revealed["html"]:
        print(f"✓ Possibly succeeded! Text length: {len(text)}")
        return text
    print(f"? Unclear result, text length: {len(text)}")
    return None

async def test_variation_2(detail_url: str):
    """Variation 2: Don't wait for Turnstile, just click immediately."""
    print("\n=== VARIATION 2: Click immediately (no Turnstile wait) ===")
    revealed = {"html": ""}
    
    async def reveal(page):
        await page.wait_for_load_state("networkidle", timeout=15000)
        
        # Click immediately without waiting for Turnstile
        try:
            await page.click("#ctl00_ContentPlaceHolder1_PublicNoticeDetailsBody1_btnViewNotice", timeout=5000)
            print("Button clicked immediately")
        except Exception as e:
            print(f"Click failed: {e}")
            revealed["html"] = ""
            return
        
        await page.wait_for_load_state("networkidle", timeout=15000)
        await page.wait_for_timeout(2000)
        revealed["html"] = await page.content()
    
    try:
        await StealthyFetcher.async_fetch(
            detail_url, headless=True, network_idle=True, timeout=60000,
            page_action=reveal,
        )
    except Exception as exc:
        print(f"Exception: {exc}")
        return None
    
    text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", revealed["html"])).strip()
    if "sorry, there was a problem loading" in text.lower():
        print("✗ Still got ASP.NET error")
        return None
    if len(text) > 2000:
        print(f"✓ Possibly succeeded! Text length: {len(text)}")
        return text
    print(f"? Unclear result, text length: {len(text)}")
    return None

async def test_variation_3(detail_url: str):
    """Variation 3: Multiple detail URLs to see if it's URL-specific."""
    print("\n=== VARIATION 3: Try multiple notice IDs ===")
    test_ids = ["11732766", "11732765", "11732764", "11732763"]
    
    for notice_id in test_ids:
        url = f"https://www.ncnotices.com/Details.aspx?ID={notice_id}"
        print(f"\nTrying {notice_id}...")
        
        revealed = {"html": ""}
        
        async def reveal(page):
            await page.wait_for_load_state("networkidle", timeout=15000)
            
            # Standard wait
            for i in range(8):
                try:
                    pending = await page.evaluate(
                        "() => { const el = document.querySelector("
                        "\"[id^='cf-chl-widget'][id$='_response']\"); "
                        "return !(el && el.value && el.value.length > 0); }"
                    )
                    if not pending:
                        break
                    await page.wait_for_timeout(1000)
                except Exception:
                    break
            
            try:
                await page.click("#ctl00_ContentPlaceHolder1_PublicNoticeDetailsBody1_btnViewNotice", timeout=5000)
            except Exception:
                pass
            
            await page.wait_for_load_state("networkidle", timeout=10000)
            await page.wait_for_timeout(1200)
            revealed["html"] = await page.content()
        
        try:
            await StealthyFetcher.async_fetch(
                url, headless=True, network_idle=True, timeout=60000,
                page_action=reveal,
            )
        except Exception:
            continue
        
        text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", revealed["html"])).strip()
        if "sorry, there was a problem loading" not in text.lower() and len(text) > 2000:
            print(f"  ✓ SUCCESS on {notice_id}! Text length: {len(text)}")
            return text
        else:
            print(f"  ✗ Failed on {notice_id}")
    
    return None

if __name__ == "__main__":
    url = "https://www.ncnotices.com/Details.aspx?ID=11732766"
    
    asyncio.run(test_variation_1(url))
    asyncio.run(test_variation_2(url))
    asyncio.run(test_variation_3(url))
    
    print("\n" + "="*60)
    print("CONCLUSION: Testing complete")
