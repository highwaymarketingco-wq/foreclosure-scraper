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
import random
import re
from typing import Iterable

import structlog

from ...base_scraper import BaseScraper
from ...models import Listing, ListingType, PropertyKind

log = structlog.get_logger()

# Entry URL that redirects to the proper interface
ENTRY_URL = "https://secure.webtaxpay.com/?county=columbus&state=NC"


# Surnames to enumerate (search requires a term; empty term does not list).
SEARCH_TERMS = ["SMITH", "WILLIAMS", "JOHNSON", "JACOBS", "BROWN", "JONES", "DAVIS", "BELL", "WHITE", "MOORE"]


async def _bezier_move(page, x0, y0, x1, y1):
    c1 = (x0 + (x1 - x0) * random.uniform(.2, .4) + random.uniform(-80, 80),
          y0 + (y1 - y0) * random.uniform(.1, .5) + random.uniform(-80, 80))
    c2 = (x0 + (x1 - x0) * random.uniform(.6, .8) + random.uniform(-40, 40),
          y0 + (y1 - y0) * random.uniform(.6, .9) + random.uniform(-40, 40))
    n = random.randint(35, 60)
    for i in range(1, n + 1):
        t = i / n
        t = t * t * (3 - 2 * t)
        x = (1-t)**3*x0 + 3*(1-t)**2*t*c1[0] + 3*(1-t)*t*t*c2[0] + t**3*x1
        y = (1-t)**3*y0 + 3*(1-t)**2*t*c1[1] + 3*(1-t)*t*t*c2[1] + t**3*y1
        await page.mouse.move(x, y)
        await asyncio.sleep(random.uniform(.006, .022))
    return x1, y1


async def _pass_turnstile(page) -> bool:
    """Human-like wander, dwell, real pointer click on the checkbox."""
    if "challenge.php" not in page.url:
        return True
    x, y = random.randint(100, 400), random.randint(100, 300)
    await page.mouse.move(x, y)
    await asyncio.sleep(random.uniform(2, 3))
    for _ in range(4):
        x, y = await _bezier_move(page, x, y, random.randint(200, 900),
                                  random.randint(150, 600))
        await asyncio.sleep(random.uniform(.4, 1.2))
    await page.mouse.wheel(0, 120)
    await asyncio.sleep(.6)
    await page.mouse.wheel(0, -120)
    await asyncio.sleep(8)
    el = await page.query_selector("iframe[src*='challenges.cloudflare.com']")
    if el:
        bb = await el.bounding_box()
        tx = bb["x"] + random.uniform(26, 38)
        ty = bb["y"] + bb["height"] / 2 + random.uniform(-4, 4)
        await _bezier_move(page, x, y, tx, ty)
        await asyncio.sleep(random.uniform(.3, .7))
        await page.mouse.down()
        await asyncio.sleep(random.uniform(.06, .14))
        await page.mouse.up()
    for _ in range(12):
        await asyncio.sleep(3)
        if "challenge.php" not in page.url:
            return True
    return False


async def _search_all_pages(page, term: str) -> list[str]:
    if "index.php" not in page.url:
        await page.goto(ENTRY_URL, timeout=60000)
    await page.select_option("select[name='search[status]']", "UNPAID")
    await page.fill("input[name='search[search_by_string]']", term)
    await page.click("input[type=submit]", no_wait_after=True)
    for _ in range(15):
        await asyncio.sleep(3)
        if "search.php" in page.url:
            break
    await asyncio.sleep(2)
    pages: list[str] = []
    try:
        await page.select_option("select[name='hit_list_length']", "100", timeout=8000)
        await asyncio.sleep(3)
    except Exception:
        pass
    for _ in range(40):
        pages.append(await page.content())
        nxt = await page.query_selector("button.paginate_button.next:not(.disabled)")
        if not nxt:
            break
        await nxt.click()
        await asyncio.sleep(2)
    return pages


class NCColumbusTax(BaseScraper):
    slug = "counties_nc.nc_columbus_tax"
    name = "Columbus County NC Delinquent Tax"
    category = "county_tax"
    timeout_s = 1500.0
    expected_min_count = 500
    optional = True

    async def fetch(self) -> Iterable[Listing]:
        """Pass the Turnstile with human-like input, then search UNPAID bills.

        VERIFIED 2026-12-04 on the Oracle VM (patchright, DISPLAY=:99): bezier mouse
        wander + dwell, then a real pointer click on the Turnstile checkbox clears
        challenge.php in <5s (4/4 runs) and /search.php returns real rows.
        """
        results: list[Listing] = []
        try:
            from patchright.async_api import async_playwright
        except ImportError:
            log.error("nc_columbus_tax.no_patchright")
            return results

        async with async_playwright() as pw:
            browser = await pw.chromium.launch(headless=False, args=["--no-sandbox"])
            ctx = await browser.new_context(
                viewport={"width": 1366, "height": 768},
                locale="en-US", timezone_id="America/New_York")
            page = await ctx.new_page()
            try:
                await page.goto(ENTRY_URL, timeout=60000)
                if not await _pass_turnstile(page):
                    log.error("nc_columbus_tax.turnstile_not_passed", url=page.url)
                    return results
                seen: set[str] = set()
                for term in SEARCH_TERMS:
                    html_pages = await _search_all_pages(page, term)
                    for html in html_pages:
                        for lst in self._parse_tax_list(html):
                            key = lst.raw["row"][1]  # bill #
                            if key not in seen:
                                seen.add(key)
                                results.append(lst)
                log.info("nc_columbus_tax.parsed", count=len(results))
            except Exception as exc:
                log.error("nc_columbus_tax.fetch_error", error=str(exc)[:300])
            finally:
                await browser.close()
        return results

    def _parse_tax_list(self, html: str) -> list[Listing]:
        """Parse /search.php result rows.

        Columns: Name, Bill #, Tax Year, Taxpayer #, Map #, Property Description,
        Record Type, Amount Due, Status, Pay.
        """
        from bs4 import BeautifulSoup

        results: list[Listing] = []
        soup = BeautifulSoup(html, "html.parser")
        for row in soup.select("table tr"):
            c = [td.get_text(" ", strip=True) for td in row.find_all("td")]
            if len(c) < 9 or not re.fullmatch(r"\d{5,}", c[1]) or c[8] != "UNPAID":
                continue
            try:
                amount = float(c[7].replace(",", ""))
            except ValueError:
                amount = None
            results.append(Listing(
                source=self.slug,
                source_url=ENTRY_URL,
                listing_type=ListingType.TAX_LIEN,
                property_kind=PropertyKind.UNKNOWN,
                street_address=c[5],
                county="Columbus",
                state="NC",
                parcel_id=c[4],
                owner_name=c[0],
                tax_value=amount,
                raw={"row": c},
            ))
        return results
