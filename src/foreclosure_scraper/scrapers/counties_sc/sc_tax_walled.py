"""SC tax sites walled by Turnstile/CAPTCHA — Charleston, Dorchester, Georgetown.

sc-charleston.publicaccessnow.com — Cloudflare Turnstile
dorchestercountytaxesonline.com — Google CAPTCHA
georgetowncountytaxesonline.com — Cloudflare Turnstile / Google CAPTCHA

Strategy: Use Playwright + enrichment_waf_oss WAF solver for Turnstile,
or enrichment_recaptcha_audio for reCAPTCHA V2. Then parse delinquent tax lists.
"""
from __future__ import annotations

import re
from typing import Any

import structlog
from bs4 import BeautifulSoup

from ...base_scraper import BaseScraper, OUTCOME_OK
from ...models import Listing, ListingType, PropertyKind

log = structlog.get_logger()

_COUNTY_SITES = {
    "charleston": {
        "url": "https://sc-charleston.publicaccessnow.com",
        "state": "SC",
        "gate": "turnstile",
    },
    "dorchester": {
        "url": "https://www.dorchestercountytaxesonline.com",
        "state": "SC",
        "gate": "recaptcha",
    },
    "georgetown": {
        "url": "https://georgetowncountysctax.com",  # Updated 2026-12-15 (old domain dead)
        "state": "SC",
        "gate": "unknown",  # Need to check new site's protection
    },
}


class ScTaxWalledScraper(BaseScraper):
    """SC tax sites behind Turnstile/reCAPTCHA via Playwright + solver."""

    slug = "counties_sc.sc_tax_walled"
    name = "SC Tax Walled Sites"
    category = "tax"
    timeout_s = 600.0

    async def fetch(self) -> list[Listing]:
        results: list[Listing] = []

        try:
            from playwright.async_api import async_playwright
        except ImportError:
            log.error("sc_tax_walled.no_playwright")
            return results

        async with async_playwright() as p:
            browser = await p.chromium.launch(
                headless=True,
                args=["--no-sandbox", "--disable-gpu"],
            )

            for county, cfg in _COUNTY_SITES.items():
                page = await browser.new_page()
                try:
                    base_url = cfg["url"]
                    gate = cfg.get("gate", "turnstile")
                    html = ""

                    # Try delinquent list paths
                    for path in [
                        "/List/Delinquent", "/delinquent", "/taxsale",
                        "/List/TaxSale", "/search/delinquent", "/",
                    ]:
                        url = f"{base_url}{path}"
                        try:
                            log.info("sc_tax_walled.fetching", county=county, path=path)
                            await page.goto(url, timeout=30000)
                            await page.wait_for_load_state("networkidle", timeout=10000)

                            # Check if we hit a WAF/CAPTCHA
                            content = await page.content()

                            # Solve Turnstile via 2Captcha first (most reliable), fallback to WAF solver
                            if gate == "turnstile" or "turnstile" in content.lower() or "cf-turnstile" in content.lower():
                                gate_cleared = False
                                try:
                                    import os
                                    from ...enrichment_2captcha import solve_turnstile as solve_2captcha_turnstile
                                    
                                    has_2captcha = bool(os.environ.get("TWOCAPTCHA_API_KEY") or 
                                                      os.path.exists(os.path.expanduser("~/.secrets/2captcha_api_key.txt")) or
                                                      os.path.exists(".secrets/2captcha_api_key.txt"))
                                    
                                    if has_2captcha:
                                        log.info("sc_tax_walled.trying_2captcha_turnstile", county=county)
                                        # Extract Turnstile site key
                                        site_key = await page.evaluate("""() => {
                                            const el = document.querySelector('[data-sitekey], .cf-turnstile[data-sitekey]');
                                            if (el) return el.getAttribute('data-sitekey');
                                            // Also check script-based rendering
                                            const scripts = document.querySelectorAll('script');
                                            for (const s of scripts) {
                                                const m = s.textContent && s.textContent.match(/sitekey['":\s]+['"]([0-9a-zA-Z_-]+)['"]/);
                                                if (m) return m[1];
                                            }
                                            return null;
                                        }""")
                                        
                                        if site_key:
                                            current_url = page.url
                                            log.info("sc_tax_walled.turnstile_sitekey_found", county=county, site_key=site_key[:20])
                                            token = await solve_2captcha_turnstile(site_key, current_url)
                                            
                                            if token:
                                                # Inject token (Turnstile uses cf-turnstile-response)
                                                await page.evaluate(f'''
                                                    const resp = document.querySelector('[name="cf-turnstile-response"]');
                                                    if (resp) resp.value = "{token}";
                                                    const callback = window.turnstileCallback || window.onTurnstileSuccess;
                                                    if (typeof callback === 'function') callback("{token}");
                                                ''')
                                                await page.wait_for_timeout(2000)
                                                content = await page.content()
                                                if "turnstile" not in content.lower():
                                                    log.info("sc_tax_walled.turnstile_2captcha_success", county=county)
                                                    gate_cleared = True
                                        else:
                                            log.warning("sc_tax_walled.turnstile_no_sitekey", county=county)
                                except Exception as exc:
                                    log.warning("sc_tax_walled.turnstile_2captcha_failed", 
                                                county=county, error=str(exc)[:120])
                                
                                # Fallback to WAF browser solver
                                if not gate_cleared:
                                    try:
                                        from ...enrichment_waf_oss import solve_waf_via_browser
                                        solved = await solve_waf_via_browser(page)
                                        if solved:
                                            await page.wait_for_load_state("networkidle", timeout=15000)
                                            content = await page.content()
                                    except Exception as exc:
                                        log.warning("sc_tax_walled.waf_failed",
                                                    county=county, error=str(exc)[:120])

                            # Solve reCAPTCHA V2 via 2Captcha first (reliable), fallback to audio
                            if gate == "recaptcha" or "g-recaptcha" in content.lower():
                                gate_cleared = False
                                try:
                                    import os
                                    from ...enrichment_2captcha import solve_recaptcha_v2 as solve_2captcha
                                    
                                    has_2captcha = bool(os.environ.get("TWOCAPTCHA_API_KEY") or 
                                                      os.path.exists(os.path.expanduser("~/.secrets/2captcha_api_key.txt")) or
                                                      os.path.exists(".secrets/2captcha_api_key.txt"))
                                    
                                    if has_2captcha:
                                        log.info("sc_tax_walled.trying_2captcha", county=county)
                                        # Extract site key
                                        site_key = await page.evaluate("""() => {
                                            const el = document.querySelector('[data-sitekey]');
                                            return el ? el.getAttribute('data-sitekey') : null;
                                        }""")
                                        
                                        if site_key:
                                            current_url = page.url
                                            token = await solve_2captcha(site_key, current_url)
                                            
                                            if token:
                                                # Inject token
                                                await page.evaluate(f'''
                                                    document.getElementById("g-recaptcha-response").innerHTML = "{token}";
                                                    if (typeof grecaptcha !== 'undefined') {{
                                                        grecaptcha.getResponse = function() {{ return "{token}"; }};
                                                    }}
                                                ''')
                                                # Try callback
                                                try:
                                                    await page.evaluate(
                                                        "(t) => { if (typeof onCaptchaCompleted === 'function') onCaptchaCompleted(t); }",
                                                        token)
                                                except Exception:
                                                    pass
                                                log.info("sc_tax_walled.2captcha_success", county=county)
                                                gate_cleared = True
                                                await page.wait_for_load_state("networkidle", timeout=15000)
                                                content = await page.content()
                                            else:
                                                log.warning("sc_tax_walled.2captcha_no_token", county=county)
                                        else:
                                            log.warning("sc_tax_walled.no_sitekey", county=county)
                                    
                                    # Fallback to audio solver
                                    if not gate_cleared:
                                        log.info("sc_tax_walled.trying_audio", county=county)
                                        from ...enrichment_recaptcha_audio import solve_recaptcha_v2
                                        solved = await solve_recaptcha_v2(page)
                                        if solved:
                                            await page.wait_for_load_state("networkidle", timeout=15000)
                                            content = await page.content()
                                except Exception as exc:
                                    log.warning("sc_tax_walled.recaptcha_failed",
                                                county=county, error=str(exc)[:120])

                            if content and len(content) > 500:
                                html = content
                                break

                        except Exception as exc:
                            log.warning("sc_tax_walled.path_error",
                                        county=county, path=path, error=str(exc)[:120])
                            continue

                    if not html or len(html) < 500:
                        log.warning("sc_tax_walled.empty", county=county)
                        continue

                    # Parse delinquent tax list
                    soup = BeautifulSoup(html, "html.parser")
                    rows = soup.select(
                        "table tr, .data-table tr, .delinquent-list .item, "
                        ".search-results tr, .grid-view tr"
                    )

                    county_results: list[Listing] = []
                    for row in rows[1:]:
                        cells = row.find_all("td")
                        if len(cells) < 3:
                            continue

                        parcel_id = cells[0].get_text(strip=True)
                        owner = cells[1].get_text(strip=True) if len(cells) > 1 else ""
                        addr = cells[2].get_text(strip=True) if len(cells) > 2 else ""
                        amount = cells[3].get_text(strip=True) if len(cells) > 3 else ""

                        amount_val = None
                        if amount:
                            m = re.search(r"[\$]([\d,.]+)", amount)
                            if m:
                                amount_val = float(m.group(1).replace(",", ""))

                        if not parcel_id and not addr:
                            continue

                        county_results.append(Listing(
                            source=self.slug,
                            source_url=base_url,
                            listing_type=ListingType.TAX_LIEN,
                            property_kind=PropertyKind.UNKNOWN,
                            street_address=addr,
                            county=county.title(),
                            state=cfg["state"],
                            parcel_id=parcel_id,
                            owner_name=owner,
                            tax_value=amount_val,
                            raw={"county": county, "amount_due": amount},
                        ))

                    results.extend(county_results)
                    log.info("sc_tax_walled.county_done",
                             county=county, found=len(county_results))

                except Exception as exc:
                    log.warning("sc_tax_walled.county_error",
                                county=county, error=str(exc)[:200])
                finally:
                    await page.close()

            await browser.close()

        return results
