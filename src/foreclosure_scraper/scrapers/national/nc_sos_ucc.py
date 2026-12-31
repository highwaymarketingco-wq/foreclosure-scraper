"""NC Secretary of State UCC fixture-filing search.

RE-ENABLED 2026-12-27: The page at
/online_services/search/by_title/search_uniform_commercial_code is LIVE and
functional (filings through 12/20/2026). The original disable was based on
three bugs:
  1. Wrong URL (_u_cc instead of search_uniform_commercial_code)
  2. Wrong field name (SearchCriteria instead of Search)
  3. Wrong search type (STANDARD = exact match, returns 0 for broad queries;
     STARTING = prefix match, returns 29,687 for "a")

Scrapling StealthyFetcher solves the Cloudflare managed-challenge automatically.
The form submits via POST to /online_services/search/Uniform_Commercial_Code_results.
Results are accordion-style blocks with debtor name, address, filing number,
file date, lapse date, and a link to the filing chain detail page.

For fixture-filing filtering, the collateral description is on the filing chain
detail page (/online_services/search/uniform_commercial_code_filing_chain/{num}).
The results list does NOT include collateral text, so detail-page fetching is
required to filter for real-property fixture filings.

Free, no auth, public record. Scrapling stealth render solves Cloudflare.
"""
from __future__ import annotations

import asyncio
import os
import re
from datetime import datetime, timedelta, timezone
from typing import Iterable

import structlog

from ...base_scraper import BaseScraper, OUTCOME_BLOCKED
from ...models import Listing, ListingType, PropertyKind

log = structlog.get_logger()

_UCC_SEARCH_URL = (
    "https://www.sosnc.gov/online_services/search/by_title/"
    "search_uniform_commercial_code"
)
_UCC_RESULTS_PATH = "/online_services/search/Uniform_Commercial_Code_results"

# Reliability guards.
_CALL_TIMEOUT_S = float(os.environ.get("SOS_UCC_CALL_TIMEOUT_S", "120"))
_MAX_SECONDS = float(os.environ.get("SOS_UCC_MAX_SECONDS", "300"))
_BREAKER_FAILS = int(os.environ.get("SOS_UCC_BREAKER_FAILS", "3"))

# Fixture-filing keywords in the collateral description.
_FIXTURE_KEYWORDS = (
    "fixture", "real property", "real estate", "as-extracted collateral",
    "as extracted collateral", "mortgage", "deed of trust", "deed-of-trust",
    "immovable", "land", "premises", "building",
)

# NC counties in our core footprint.
_FOOTPRINT_COUNTIES = {
    "buncombe", "haywood", "henderson", "madison", "transylvania",
    "polk", "rutherford", "mcdowell", "yancey", "jackson",
    "macon", "swain", "graham", "cherokee", "clay",
}

_FILING_DATE_RE = re.compile(r"(\d{1,2}/\d{1,2}/\d{4})", re.I)
_FILING_NUM_RE = re.compile(r"(\d{4,}-?\d{4,})", re.I)


def _is_fixture(collateral: str) -> bool:
    """True if the collateral description mentions real-property fixtures."""
    if not collateral:
        return False
    low = collateral.lower()
    return any(k in low for k in _FIXTURE_KEYWORDS)


def _parse_date(s: str) -> datetime | None:
    """Parse NC SOS date formats (M/D/YYYY)."""
    if not s:
        return None
    s = s.strip()
    for fmt in ("%m/%d/%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(s, fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


async def _fetch_ucc_search(
    prefix: str = "a",
    days_back: int = 90,
) -> str:
    """Stealth-render the NC SOS UCC search page, fill the form, submit,
    and return the results-page HTML.

    Uses Scrapling StealthyFetcher with solve_cloudflare=True.
    Submits via native form.submit() because the external JS
    (SubmitUccSearch) may not have loaded by the time we act.
    """
    try:
        from scrapling.fetchers import StealthyFetcher
    except ImportError:
        log.warning("nc_sos_ucc.no_scrapling")
        return ""

    cutoff = (datetime.now(timezone.utc) - timedelta(days=days_back)).strftime("%m/%d/%Y")

    async def page_action(page):
        try:
            await page.wait_for_selector("form#SearchForm", timeout=20000)
        except Exception:
            log.warning("nc_sos_ucc.form_not_found")
            return

        # Set search type to Starting With (prefix match)
        try:
            await page.select_option("select[name='UccSearchType']", "STARTING")
        except Exception:
            pass

        # Set entity type to Organization
        try:
            await page.select_option("select[name='EntityType']", "ORGANIZATION")
        except Exception:
            pass

        # Fill the Search field (organization name prefix)
        try:
            await page.fill("input[name='Search']", prefix)
        except Exception:
            log.warning("nc_sos_ucc.search_field_not_found")
            return

        # Set date range (start date only — filings since cutoff)
        try:
            await page.fill("input[name='StartDate']", cutoff)
        except Exception:
            pass

        # Wait for networkidle so external JS loads
        try:
            await page.wait_for_load_state("networkidle", timeout=15000)
        except Exception:
            pass
        await asyncio.sleep(2)

        # Try SubmitUccSearch() first, fall back to native form.submit()
        try:
            is_defined = await page.evaluate(
                "typeof SubmitUccSearch !== 'undefined'"
            )
            if is_defined:
                await page.evaluate("SubmitUccSearch()")
                log.info("nc_sos_ucc.submitted_via_js")
            else:
                raise RuntimeError("SubmitUccSearch not defined")
        except Exception:
            # Native form submit
            await page.evaluate(
                "document.getElementById('SearchForm').submit()"
            )
            log.info("nc_sos_ucc.submitted_via_native")

        # Wait for results page to load
        await asyncio.sleep(5)
        try:
            await page.wait_for_load_state("networkidle", timeout=30000)
        except Exception:
            pass

    try:
        coro = StealthyFetcher.async_fetch(
            _UCC_SEARCH_URL,
            headless=True,
            network_idle=True,
            timeout=90000,
            page_action=page_action,
            solve_cloudflare=True,
        )
        result = await asyncio.wait_for(coro, timeout=_CALL_TIMEOUT_S)
    except asyncio.TimeoutError:
        log.warning("nc_sos_ucc.render_timeout")
        return ""
    except Exception as exc:
        log.warning("nc_sos_ucc.render_error", error=str(exc)[:200])
        return ""

    body = getattr(result, "body", b"")
    html = body.decode("utf-8", errors="replace") if isinstance(body, bytes) else str(body or "")
    return html


def _parse_results(html: str) -> list[dict]:
    """Parse UCC search results from the rendered HTML.

    The results page uses accordion-style blocks. Each filing entry has:
    - Organization/debtor name (in <div class="para-small">)
    - Address
    - Filing number (in filing chain link href)
    - File Date (in <span> with boldSpan label)
    - Lapse Date

    The collateral description is NOT on the results page — it's on the
    filing chain detail page. We extract what's available and flag entries
    with NC addresses in our footprint for follow-up.
    """
    results: list[dict] = []
    if not html:
        return results

    # Check for Cloudflare challenge
    if "just a moment" in html.lower() or "challenge-platform" in html:
        log.warning("nc_sos_ucc.cloudflare_blocked")
        return results

    # Check for "Records Found" count (handles &nbsp; entities)
    count_match = re.search(
        r"Records.*?Found.*?(\d+)", html, re.I | re.S,
    )
    total_count = int(count_match.group(1)) if count_match else 0
    log.info("nc_sos_ucc.results_count", total=total_count)

    if total_count == 0:
        return results

    # Split HTML by filing chain links to get per-entry chunks
    # re.split with one capturing group returns: [preamble, filing_num, chunk, filing_num, chunk, ...]
    parts = re.split(
        r'a class="searchResultsLink"[^>]*href="[^"]*filing_chain/(\w+)"',
        html,
    )

    # parts[0] is preamble; then pairs of (filing_num, chunk)
    for i in range(1, len(parts), 2):
        filing_number = parts[i]
        chunk = parts[i + 1] if i + 1 < len(parts) else ""

        # Extract para-small divs from the chunk.
        # Non-boldSpan divs = debtor name + address (split on <br>).
        # boldSpan divs = File Date / Lapse Date metadata (skip for names).
        paras = re.findall(
            r'<div class="para-small">(.*?)(?:</div>|<div)', chunk, re.S | re.I,
        )
        names: list[str] = []
        addresses: list[str] = []
        for para in paras:
            # Skip metadata divs (File Date / Lapse Date contain boldSpan)
            if "boldSpan" in para or "File Date" in para or "Lapse Date" in para:
                continue
            # Split on <br> to separate name from address
            br_parts = re.split(r"<br\s*/?>", para, flags=re.I)
            # First part before <br> is the name
            if br_parts:
                name_text = re.sub(r"<[^>]+>", "", br_parts[0])
                name_text = re.sub(r"&nbsp;", " ", name_text)
                name_text = re.sub(r"&amp;", "&", name_text)
                name_text = re.sub(r"\s+", " ", name_text).strip()
                if name_text:
                    names.append(name_text)
            # Rest is the address
            if len(br_parts) > 1:
                addr_text = " ".join(br_parts[1:])
                addr_text = re.sub(r"<[^>]+>", " ", addr_text)
                addr_text = re.sub(r"&nbsp;", " ", addr_text)
                addr_text = re.sub(r"&amp;", "&", addr_text)
                addr_text = re.sub(r"\s+", " ", addr_text).strip()
                if addr_text:
                    addresses.append(addr_text)

        # Extract File Date and Lapse Date from the chunk.
        # The HTML has <span class="boldSpan">File Date:</span></span>&nbsp;&nbsp;M/D/YYYY
        # so we use .*? to skip HTML tags between the label and the date.
        file_date = ""
        lapse_date = ""
        fd_match = re.search(
            r"File Date:.*?(\d{1,2}/\d{1,2}/\d{4})", chunk, re.I | re.S,
        )
        if fd_match:
            file_date = fd_match.group(1)
        ld_match = re.search(
            r"Lapse Date:.*?(\d{1,2}/\d{1,2}/\d{4})", chunk, re.I | re.S,
        )
        if ld_match:
            lapse_date = ld_match.group(1)

        entry = {
            "filing_number": filing_number,
            "debtor": names[0] if names else "",
            # Secured party is NOT on the results page — only on the filing
            # chain detail page. Additional names here are co-debtors.
            "secured_party": "",
            "address": addresses[0] if addresses else "",
            "file_date": file_date,
            "lapse_date": lapse_date,
            "source": "nc_sos_ucc",
        }
        results.append(entry)

    log.info("nc_sos_ucc.parsed", entries=len(results), total_reported=total_count)
    return results


class NcSosUccScraper(BaseScraper):
    """NC SOS UCC fixture-filing search via Scrapling stealth render."""

    slug = "national.nc_sos_ucc"
    name = "NC SOS UCC Fixture Filings"
    category = "national_aggregator"
    expected_min_count = 0
    optional = True
    timeout_s = 300.0
    # RE-ENABLED 2026-12-27: page is live, Cloudflare solvable via Scrapling.
    disabled = False
    disabled_reason = ""

    async def fetch(self) -> list[Listing]:
        """Fetch UCC filings via Scrapling stealth render.

        Sweeps alphabet prefixes (a-z) with Starting With search type.
        Each prefix returns up to ~30K filings; we take the first page
        (~100 entries) per prefix for a broad sample.

        The collateral description is on the filing chain detail page,
        not the results list. Without fetching detail pages, we cannot
        filter for fixture filings. This scraper returns ALL UCC filings
        found; fixture filtering is done in enrichment.
        """
        out: list[Listing] = []
        breaker = 0

        prefixes = list("abcdefghijklmnopqrstuvwxyz")

        for prefix in prefixes:
            if breaker >= _BREAKER_FAILS:
                log.warning("nc_sos_ucc.breaker_tripped", fails=breaker)
                break

            html = await _fetch_ucc_search(prefix=prefix, days_back=90)
            if not html:
                breaker += 1
                log.warning("nc_sos_ucc.empty_html", prefix=prefix)
                continue

            if "just a moment" in html.lower():
                breaker += 1
                log.warning("nc_sos_ucc.cloudflare_blocked", prefix=prefix)
                continue

            rows = _parse_results(html)
            if not rows:
                breaker += 1
                log.info("nc_sos_ucc.no_results", prefix=prefix)
                continue

            breaker = 0  # reset on success

            for r in rows:
                filing_date = _parse_date(r.get("file_date", ""))

                # Check if address is in our NC footprint
                addr = r.get("address", "").lower()
                in_footprint = any(c in addr for c in _FOOTPRINT_COUNTIES)

                li = Listing(
                    source=self.slug,
                    source_url=_UCC_SEARCH_URL,
                    listing_type=ListingType.DISTRESSED,
                    property_kind=PropertyKind.UNKNOWN,
                    state="NC",
                    defendant=r.get("debtor", ""),
                    plaintiff=r.get("secured_party", ""),
                    case_number=r.get("filing_number"),
                    sale_date=filing_date,
                    description=(
                        f"UCC filing: {r.get('debtor', '')} / "
                        f"{r.get('secured_party', '')}"
                    ) if r.get("debtor") else None,
                    raw={
                        "filing_number": r.get("filing_number"),
                        "debtor": r.get("debtor"),
                        "secured_party": r.get("secured_party"),
                        "filing_date": r.get("filing_date"),
                        "lapse_date": r.get("lapse_date"),
                        "address": r.get("address"),
                        "in_footprint": in_footprint,
                        "source": "nc_sos_ucc",
                    },
                )
                out.append(li)

            log.info("nc_sos_ucc.prefix_done",
                     prefix=prefix, entries=len(rows), total=len(out))

        log.info("nc_sos_ucc.done", total_listings=len(out))
        return out

    async def _disabled_fetch(self) -> Iterable[Listing]:
        return []
