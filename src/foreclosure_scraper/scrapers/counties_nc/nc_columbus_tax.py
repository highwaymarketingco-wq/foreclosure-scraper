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

DERIVED TAX-DISTRESS COLUMNS (added 2026-12-14):
  multi_year_delinquent_tax — built when a parcel has >=2 unpaid tax years with at least one
      matured (past its NC Jan-6 delinquent date). Uses the shared contract shape from
      scrapers/counties_generic/multi_year_delinquent_tax.py and enrichment_ptscloud_multiyear_tax.py.
  two_year_delinquent — always written for every aggregated parcel, states whether >=2 matured
      years exist (is_two_year_plus) and the count of matured years.
  tax_aging_surfaced — written when years_delinquent >= 1, with status="delinquent", same shape
      tax_binding.py's enrich_tax_aging produces.

NOT DERIVABLE from this source (skipped, not fabricated):
  rollback_exposure — requires present-use-value / deferral data, which webtaxpay search results
      do not carry. See enrichment_hertford_rollback_exposure.py for that field's requirements.
  repeat_tax_loss — requires deed / tax-sale history join, which webtaxpay does not expose.
  atty_tax_verified_confirmed — requires a separate attorney verification sweep (a live re-check
      against the county tax site); this is a verifier output, not a scraper field. The
      verification sweep (verification/verifiers/tax_lien_pwa.py and friends) produces it.
"""
from __future__ import annotations

import asyncio
import random
import re
from collections import defaultdict
from typing import Iterable

import structlog

from ... import tax_calendar
from ...base_scraper import BaseScraper
from ...models import Listing, ListingType, PropertyKind
from ..counties_generic.multi_year_delinquent_tax import _longest_run, _trend

log = structlog.get_logger()

# Entry URL that redirects to the proper interface
ENTRY_URL = "https://secure.webtaxpay.com/?county=columbus&state=NC"

# Minimum years for multi_year_delinquent_tax (must have at least one matured too)
MIN_YEARS = 2


# Surnames to enumerate (search requires a term; empty term does not list).
SEARCH_TERMS = ["SMITH", "WILLIAMS", "JOHNSON", "JACOBS", "BROWN", "JONES", "DAVIS", "BELL", "WHITE", "MOORE"]


# ---------------------------------------------------------------------------
# Tax-distress derivation helpers — same contract shapes as the established
# producers (enrichment_ptscloud_multiyear_tax.py, nc_ptscloud_delinquent_tax.py,
# enrichment_dorchester_two_year_delinquent.py, tax_binding.py's enrich_tax_aging).
# ---------------------------------------------------------------------------

def _build_multi_year_block(parcel_id: str, by_year: list[dict], county: str = "Columbus") -> dict | None:
    """raw['multi_year_delinquent_tax'] or None when the parcel doesn't clear the gate.

    Gate: at least MIN_YEARS distinct unpaid tax years AND at least one matured year
    (past its NC Jan-6 delinquent date). A parcel whose only unpaid year is the
    current not-yet-due bill does not qualify.
    """
    per_year: dict[int, float] = {}
    for entry in by_year:
        y = tax_calendar.levy_year(entry.get("tax_year"))
        amt = entry.get("amount_due")
        if y is None or not isinstance(amt, (int, float)) or amt <= 0:
            continue
        # Same-year duplicates (corrected/supplemental bills): keep the larger
        per_year[y] = max(per_year.get(y, 0.0), float(amt))

    years = sorted(per_year)
    if len(years) < MIN_YEARS:
        return None

    matured = tax_calendar.completed_delinquent_years(years, "NC", county)
    if not matured:
        return None

    current = [y for y in years if y not in matured]
    total_owed = round(sum(per_year.values()), 2) or None
    matured_owed = round(sum(per_year[y] for y in matured), 2) or None
    county_latest_year = years[-1]

    # Cast for _trend which expects dict[int, float | None]
    per_year_for_trend: dict[int, float | None] = {k: v for k, v in per_year.items()}

    return {
        "parcel_key": parcel_id,
        "years": years,
        "per_year": {str(y): round(per_year[y], 2) for y in years},
        "years_delinquent": len(matured),
        "unpaid_bill_years": len(years),
        "matured_years": matured,
        "matured_years_delinquent": len(matured),
        "consecutive_years": _longest_run(years),
        "first_year": years[0],
        "latest_year": years[-1],
        "latest_matured_year": max(matured),
        "county_latest_year": county_latest_year,
        "current_levy_year": (current[-1] if current else None),
        "in_current_levy": bool(current),
        "total_due": total_owed,
        "total_owed": total_owed,
        "matured_owed": matured_owed,
        "year": years[-1],
        "trend": _trend(per_year_for_trend, matured),
        "still_accruing": bool(current),
        "amount_basis": "annual_bill",
        "layers": ["nc_columbus_webtaxpay"],
        "source": "counties_nc.nc_columbus_tax",
    }


def _build_two_year_block(by_year: list[dict], county: str = "Columbus") -> dict:
    """raw['two_year_delinquent'] — always written for every aggregated parcel.

    'years' is a COUNT of matured years (not a list), same shape as
    sc_catalis_delinquent_roll.py and enrichment_dorchester_two_year_delinquent.py.
    """
    years_set: set[int] = set()
    for entry in by_year:
        y = tax_calendar.levy_year(entry.get("tax_year"))
        if y is not None and (entry.get("amount_due") or 0) > 0:
            years_set.add(y)

    years = sorted(years_set)
    matured = tax_calendar.completed_delinquent_years(years, "NC", county)

    return {
        "is_two_year_plus": len(matured) >= 2,
        "years": len(matured),
        "oldest_year": years[0] if years else None,
        "source": "counties_nc.nc_columbus_tax",
    }


def _build_tax_aging_surfaced(by_year: list[dict], county: str = "Columbus") -> dict | None:
    """raw['tax_aging_surfaced'] or None when years_delinquent < 1.

    Same shape tax_binding.py's enrich_tax_aging produces:
    {tax_year, years_delinquent, status, source, basis, unpaid_bill_years}.
    """
    years_set: set[int] = set()
    for entry in by_year:
        y = tax_calendar.levy_year(entry.get("tax_year"))
        if y is not None and (entry.get("amount_due") or 0) > 0:
            years_set.add(y)

    years = sorted(years_set)
    matured = tax_calendar.completed_delinquent_years(years, "NC", county)
    not_yet_late = tax_calendar.not_yet_late_years(years, "NC", county)

    n = len(matured)
    if n < 1:
        return None

    surf = {
        "tax_year": years[-1] if years else None,
        "years_delinquent": n,
        "status": "delinquent",
        "source": "counties_nc.nc_columbus_tax",
        "basis": "year_list",
        "unpaid_bill_years": matured,
    }
    if not_yet_late:
        surf["not_yet_late_years"] = not_yet_late
    return surf


# ---------------------------------------------------------------------------
# Turnstile bypass helpers — DO NOT MODIFY (commit f028ce54 confirms working)
# ---------------------------------------------------------------------------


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


async def _search_all_pages(page, term: str, entry_url: str = ENTRY_URL) -> list[str]:
    if "index.php" not in page.url:
        await page.goto(entry_url, timeout=60000)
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
    ENTRY_URL = ENTRY_URL
    SEARCH_TERMS = SEARCH_TERMS
    COUNTY = "Columbus"
    RAW_KEY = "nc_columbus_tax"

    async def fetch(self) -> Iterable[Listing]:
        """Pass the Turnstile with human-like input, then search UNPAID bills.

        VERIFIED 2026-12-04 on the Oracle VM (patchright, DISPLAY=:99): bezier mouse
        wander + dwell, then a real pointer click on the Turnstile checkbox clears
        challenge.php in <5s (4/4 runs) and /search.php returns real rows.
        """
        try:
            from patchright.async_api import async_playwright
        except ImportError:
            log.error("nc_columbus_tax.no_patchright")
            return []

        # Collect all bill rows, dedupe by bill #
        all_bills: dict[str, dict] = {}  # bill_number -> bill dict

        async with async_playwright() as pw:
            browser = await pw.chromium.launch(headless=False, args=["--no-sandbox"])
            ctx = await browser.new_context(
                viewport={"width": 1366, "height": 768},
                locale="en-US", timezone_id="America/New_York")
            page = await ctx.new_page()
            try:
                await page.goto(self.ENTRY_URL, timeout=60000)
                if not await _pass_turnstile(page):
                    log.error("nc_columbus_tax.turnstile_not_passed", url=page.url)
                    return []
                for term in self.SEARCH_TERMS:
                    html_pages = await _search_all_pages(page, term, self.ENTRY_URL)
                    for html in html_pages:
                        for bill in self._parse_bill_rows(html):
                            bill_num = bill["bill_number"]
                            if bill_num not in all_bills:
                                all_bills[bill_num] = bill
                log.info("nc_columbus_tax.bills_collected", count=len(all_bills))
            except Exception as exc:
                log.error("nc_columbus_tax.fetch_error", error=str(exc)[:300])
            finally:
                await browser.close()

        # Aggregate bills by parcel_id -> one Listing per parcel with derived columns
        results = self._aggregate_by_parcel(list(all_bills.values()))
        log.info("nc_columbus_tax.final", parcels=len(results),
                 bills=len(all_bills))
        return results

    def _parse_bill_rows(self, html: str) -> list[dict]:
        """Parse /search.php result rows into bill dicts.

        Columns: Name, Bill #, Tax Year, Taxpayer #, Map #, Property Description,
        Record Type, Amount Due, Status, Pay.

        Returns one dict per bill row (NOT aggregated yet).
        """
        from bs4 import BeautifulSoup

        bills: list[dict] = []
        soup = BeautifulSoup(html, "html.parser")
        for row in soup.select("table tr"):
            c = [td.get_text(" ", strip=True) for td in row.find_all("td")]
            if len(c) < 9 or not re.fullmatch(r"\d{5,}", c[1]) or c[8] != "UNPAID":
                continue
            try:
                amount = float(c[7].replace(",", ""))
            except ValueError:
                amount = None
            # Extract tax year from column 2
            tax_year = tax_calendar.levy_year(c[2])
            bills.append({
                "owner_name": c[0],
                "bill_number": c[1],
                "tax_year": tax_year,
                "taxpayer_number": c[3],
                "parcel_id": c[4],  # Map #
                "address": c[5],
                "record_type": c[6],
                "amount_due": amount,
                "status": c[8],
                "row": c,  # Keep original row for debugging
            })
        return bills

    def _aggregate_by_parcel(self, bills: list[dict]) -> list[Listing]:
        """Group bills by parcel_id and build one Listing per parcel with derived columns.

        Each parcel gets:
        - raw['nc_columbus_tax'] with by_year breakdown and summary stats
        - raw['multi_year_delinquent_tax'] when >= MIN_YEARS with at least one matured
        - raw['two_year_delinquent'] always (states the truth)
        - raw['tax_aging_surfaced'] when years_delinquent >= 1
        """
        # Group by parcel_id
        by_parcel: dict[str, list[dict]] = defaultdict(list)
        for bill in bills:
            pid = bill.get("parcel_id")
            if pid:
                by_parcel[pid].append(bill)

        results: list[Listing] = []
        stats = {"multi_year": 0, "two_year_plus": 0, "aging_surfaced": 0}

        for parcel_id, parcel_bills in by_parcel.items():
            # Build by_year list from all bills for this parcel
            by_year: list[dict] = []
            for b in parcel_bills:
                by_year.append({
                    "tax_year": b["tax_year"],
                    "amount_due": b["amount_due"],
                    "bill_number": b["bill_number"],
                    "record_type": b.get("record_type"),  # R real estate, P personal property
                })

            # Calculate summary stats
            years_set = {b["tax_year"] for b in by_year if b["tax_year"] is not None}
            years = sorted(years_set)
            matured = tax_calendar.completed_delinquent_years(years, "NC", self.COUNTY)
            total_due = round(sum(b["amount_due"] or 0 for b in parcel_bills), 2)

            # Build the source-specific raw block
            source_block = {
                "by_year": sorted(by_year, key=lambda x: x.get("tax_year") or 0, reverse=True),
                "years_unpaid": years or None,
                "years_delinquent": len(matured),
                "unpaid_bill_years": len(years),
                "oldest_year": years[0] if years else None,
                "total_due": total_due if total_due else None,
                "is_two_year_plus": len(matured) >= 2,
                "record_types": sorted({(b.get("record_type") or "?") for b in parcel_bills}),
            }

            # Build derived columns
            raw: dict = {self.RAW_KEY: source_block}

            # multi_year_delinquent_tax
            multi_year = _build_multi_year_block(parcel_id, by_year, self.COUNTY)
            if multi_year:
                raw["multi_year_delinquent_tax"] = multi_year
                stats["multi_year"] += 1

            # two_year_delinquent (always written)
            two_year = _build_two_year_block(by_year, self.COUNTY)
            raw["two_year_delinquent"] = two_year
            if two_year.get("is_two_year_plus"):
                stats["two_year_plus"] += 1

            # tax_aging_surfaced
            aging = _build_tax_aging_surfaced(by_year, self.COUNTY)
            if aging:
                raw["tax_aging_surfaced"] = aging
                stats["aging_surfaced"] += 1

            # Use most recent bill for the Listing's surface fields
            latest_bill = max(parcel_bills, key=lambda b: b.get("tax_year") or 0)

            results.append(Listing(
                source=self.slug,
                source_url=self.ENTRY_URL,
                listing_type=ListingType.TAX_LIEN,
                property_kind=PropertyKind.UNKNOWN,
                street_address=latest_bill.get("address"),
                county=self.COUNTY,
                state="NC",
                parcel_id=parcel_id,
                owner_name=latest_bill.get("owner_name"),
                tax_value=total_due if total_due else None,
                raw=raw,
            ))

        log.info("nc_columbus_tax.derived_stats", **stats)
        return results
