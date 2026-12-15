#!/usr/bin/env python3
"""Test script to explore secure.webtaxpay.com/Columbus structure."""
import asyncio
from scrapling.fetchers import StealthyFetcher


async def main():
    """Check the Columbus webtaxpay site structure."""
    base_url = "https://secure.webtaxpay.com/Columbus"
    
    result = {"content": "", "url": ""}
    
    async def explore(page):
        """Page action to explore the site."""
        try:
            await page.wait_for_load_state("networkidle", timeout=10000)
        except Exception:
            pass
        
        await asyncio.sleep(3)  # Give Turnstile time to auto-resolve
        
        # Get page info
        result["url"] = page.url
        title = await page.title()
        print(f"Title: {title}")
        print(f"URL: {result['url']}")
        
        # Check for Turnstile widget
        try:
            cf_widget = await page.query_selector("[id^='cf-chl-widget']")
            print(f"CF challenge widget: {cf_widget is not None}")
            if cf_widget:
                # Check if it's resolved
                response_val = await page.evaluate(
                    "() => { const el = document.querySelector(\"[id^='cf-chl-widget'][id$='_response']\"); "
                    "return el ? el.value : ''; }"
                )
                print(f"Turnstile response value present: {len(response_val) > 0}")
        except Exception as e:
            print(f"CF widget check error: {e}")
        
        # Check for cf-turnstile class
        try:
            turnstile = await page.query_selector(".cf-turnstile")
            print(f"Turnstile element (.cf-turnstile): {turnstile is not None}")
        except Exception as e:
            print(f"Turnstile check error: {e}")
        
        # Get body text
        try:
            body_text = await page.inner_text("body")
            print(f"\nBody text (first 800 chars):\n{body_text[:800]}")
        except Exception as e:
            print(f"Body text error: {e}")
        
        # Check forms
        try:
            forms = await page.query_selector_all("form")
            print(f"\nForms found: {len(forms)}")
            for i, form in enumerate(forms[:3]):
                action = await form.get_attribute("action") or ""
                method = await form.get_attribute("method") or ""
                form_id = await form.get_attribute("id") or ""
                print(f"  Form {i}: id={form_id}, action={action}, method={method}")
        except Exception as e:
            print(f"Forms check error: {e}")
        
        # Check input fields
        try:
            inputs = await page.query_selector_all("input[type='text'], input[type='search'], select")
            print(f"\nInput/select fields: {len(inputs)}")
            for i, inp in enumerate(inputs[:5]):
                name = await inp.get_attribute("name") or ""
                inp_id = await inp.get_attribute("id") or ""
                inp_type = await inp.get_attribute("type") or await inp.evaluate("el => el.tagName")
                print(f"  Input {i}: type={inp_type}, id={inp_id}, name={name}")
        except Exception as e:
            print(f"Inputs check error: {e}")
        
        # Screenshot for reference
        try:
            await page.screenshot(path="/Users/cashhigh/foreclosure-scraper/columbus_site.png")
            print("\nScreenshot saved to columbus_site.png")
        except Exception as e:
            print(f"Screenshot error: {e}")
        
        result["content"] = await page.content()
    
    print(f"Fetching {base_url}...")
    try:
        await StealthyFetcher.async_fetch(
            base_url,
            headless=False,
            network_idle=True,
            timeout=60000,
            page_action=explore,
        )
    except Exception as e:
        print(f"Fetch error: {e}")
        import traceback
        traceback.print_exc()


if __name__ == "__main__":
    asyncio.run(main())
