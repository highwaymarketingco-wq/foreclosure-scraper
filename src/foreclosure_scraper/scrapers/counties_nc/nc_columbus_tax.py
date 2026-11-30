"""Columbus County NC — Delinquent Tax properties via webtaxpay.com.

Columbus County posts its delinquent tax list on webtaxpay.com behind a
Cloudflare Turnstile challenge. The entry point redirects:
  columbus.webtaxpay.com
  → secure.webtaxpay.com/?county=columbus&state=NC
  → challenge.php (Turnstile)
  → main interface

Same platform as Bertie County NC (albemarle_observer_tax_lists.py covers Bertie
via a free newspaper substitute), but Columbus has NO free substitute, so this
is genuine standalone work.

Strategy: Use patchright (stealth browser) to handle Turnstile auto-resolution,
then navigate to and parse the delinquent tax list.

Roughly 1,079 properties (2026-11-30 estimate from directive).

Free, public, no login (behind Turnstile challenge only).

Slug: counties_nc.nc_columbus_tax
Category: county_tax
ListingType: TAX_LIEN
"""
from __future__ import annotations

import asyncio
import re
from typing import Iterable

import structlog

from ...base_scraper import BaseScraper
from ...models import Listing, ListingType, PropertyKind

log = structlog.get_logger()

# Entry URL that redirects to the proper interface
ENTRY_URL = "https://secure.webtaxpay.com/?county=columbus&state=NC"


class NCColumbusTax(BaseScraper):
    slug = "counties_nc.nc_columbus_tax"
    name = "Columbus County NC Delinquent Tax"
    category = "county_tax"
    timeout_s = 600.0
    expected_min_count = 500
    optional = True

    async def fetch(self) -> Iterable[Listing]:
        """Fetch delinquent tax listings via patchright + Turnstile."""
        results: list[Listing] = []

        try:
            from patchright.async_api import async_playwright
        except ImportError:
            log.error("nc_columbus_tax.no_patchright",
                      msg="patchright not available - install with: python -m patchright install chromium")
            return results

        async with async_playwright() as pw:
            browser = await pw.chromium.launch(
                headless=False,  # Turnstile detection can be stricter in headless
                args=[
                    "--no-sandbox",
                    "--disable-gpu",
                    "--disable-blink-features=AutomationControlled",
                ],
            )
            ctx = await browser.new_context(
                user_agent=(
                    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
                ),
                viewport={"width": 1280, "height": 800},
            )
            page = await ctx.new_page()

            try:
                log.info("nc_columbus_tax.loading", url=ENTRY_URL)
                await page.goto(ENTRY_URL, timeout=60000)

                # Wait for page to settle and Turnstile to auto-resolve
                log.info("nc_columbus_tax.waiting_turnstile")
                await asyncio.sleep(15)

                # Check if we're past the challenge
                current_url = page.url
                log.info("nc_columbus_tax.current_url", url=current_url)

                # Wait for the main interface to load
                await page.wait_for_load_state("networkidle", timeout=30000)
                await asyncio.sleep(5)

                # Look for delinquent tax list link/button
                # Common patterns: "Delinquent", "Tax List", "Search"
                content = await page.content()
                
                # Try to find and click delinquent tax list link
                delinquent_link = None
                for selector in [
                    "a:has-text('Delinquent')",
                    "a:has-text('Tax List')",
                    "a:has-text('Delinquent Tax')",
                    "button:has-text('Delinquent')",
                    "button:has-text('Tax List')",
                ]:
                    try:
                        delinquent_link = await page.query_selector(selector)
                        if delinquent_link:
                            link_text = await delinquent_link.inner_text()
                            log.info("nc_columbus_tax.found_link",
                                     selector=selector, text=link_text)
                            break
                    except Exception:
                        pass

                if delinquent_link:
                    log.info("nc_columbus_tax.clicking_delinquent_link")
                    await delinquent_link.click()
                    await page.wait_for_load_state("networkidle", timeout=30000)
                    await asyncio.sleep(3)
                else:
                    # Try to find it in the page content
                    links = await page.query_selector_all("a")
                    for link in links:
                        try:
                            text = await link.inner_text()
                            if text and ("delinquent" in text.lower() or 
                                       "tax list" in text.lower()):
                                log.info("nc_columbus_tax.found_text_link", text=text)
                                await link.click()
                                await page.wait_for_load_state("networkidle", timeout=30000)
                                await asyncio.sleep(3)
                                break
                        except Exception:
                            pass

                # Now parse the delinquent tax list
                html = await page.content()
                results = self._parse_tax_list(html)
                log.info("nc_columbus_tax.parsed", count=len(results))

            except Exception as exc:
                log.error("nc_columbus_tax.fetch_error",
                         error=str(exc)[:300], exc_info=True)
            finally:
                await browser.close()

        return results

    def _parse_tax_list(self, html: str) -> list[Listing]:
        """Parse delinquent tax list HTML to extract property records."""
        from bs4 import BeautifulSoup
        
        results: list[Listing] = []
        soup = BeautifulSoup(html, "html.parser")

        # Look for data tables - common patterns
        tables = soup.select(
            "table.delinquent, table.tax-list, table.data-table, "
            "table.results, table[class*='table'], table"
        )

        for table in tables:
            rows = table.find_all("tr")
            if len(rows) < 2:  # Need at least header + 1 data row
                continue

            # Try to identify columns
            headers = []
            first_row = rows[0]
            header_cells = first_row.find_all(["th", "td"])
            for cell in header_cells:
                text = cell.get_text(strip=True).lower()
                headers.append(text)

            # Skip if doesn't look like a property table
            if not any(h in " ".join(headers) for h in 
                      ["owner", "name", "parcel", "account", "tax", "amount", "balance"]):
                continue

            # Parse data rows
            for row in rows[1:]:
                cells = row.find_all("td")
                if len(cells) < 3:
                    continue

                # Extract text from each cell
                cell_texts = [c.get_text(strip=True) for c in cells]

                # Try to identify key fields
                owner = None
                parcel = None
                address = None
                amount = None

                # Heuristic parsing - adjust based on actual structure
                for i, text in enumerate(cell_texts):
                    # Owner name usually first or second column, has letters
                    if not owner and text and re.search(r"[A-Z]{2,}", text):
                        # Not a parcel ID format
                        if not re.match(r"^[0-9\\-\\.]+$", text):
                            owner = text

                    # Parcel/Account ID - digits with possible separators
                    if not parcel and re.match(r"^[0-9A-Za-z\\-\\.]{4,}$", text):
                        parcel = text

                    # Address - has digits + street name
                    if not address and re.search(r"\\d+\\s+[A-Za-z]", text):
                        address = text

                    # Amount - dollar sign or decimal number
                    if not amount:
                        m = re.search(r"\\$?([\\d,.]+)", text)
                        if m:
                            try:
                                amount = float(m.group(1).replace(",", ""))
                            except ValueError:
                                pass

                # Need at least owner or parcel to create a listing
                if not owner and not parcel:
                    continue

                results.append(Listing(
                    source=self.slug,
                    source_url=ENTRY_URL,
                    listing_type=ListingType.TAX_LIEN,
                    property_kind=PropertyKind.UNKNOWN,
                    street_address=address or "",
                    county="Columbus",
                    state="NC",
                    parcel_id=parcel or "",
                    owner_name=owner or "",
                    tax_value=amount,
                    raw={
                        "row": cell_texts,
                    },
                ))

        return results
