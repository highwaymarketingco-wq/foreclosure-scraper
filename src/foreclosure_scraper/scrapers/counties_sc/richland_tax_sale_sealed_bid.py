"""Richland County SC delinquent-tax FLC sealed-bid listing (published .xlsx).

WHY THIS EXISTS (Round 3 walled batch, 2026-12-04)
    Richland's tax_sale / multi_year_delinquent_tax columns were marked walled
    (Cloudflare/WAF) on the county tax portal. A different, unauthenticated source
    exists: the county Treasurer's Tax-Sale page
        https://www.richlandcountysc.gov/Property-Business/Taxes/Delinquent-Taxes/Tax-Sale
    links the Forfeited Land Commission sealed-bid listing as a plain .xlsx, e.g.
        /files/assets/county/v/1/treasurer/documents/flc-sealed-bid-listing-nov-25-2026.xlsx
    Layout (live 2026-12-04): row 0 title, row 1 sale date ("November 25, 2026"),
    row 2 header TAX MAP | OWNER NAME | LOCATION | OPEN BID, then data rows
    (100 rows on 2026-12-04). The file link is discovered from the page each run
    because the filename changes every sale.

    counties_sc.richland_flc reads the separate Forfeited-Land-Available page; this
    scraper reads the Tax-Sale page. Same parcel key (tax map), so rows merge.

Free, no login, no CAPTCHA. Chrome TLS impersonation only (the host rejects plain clients).
Slug: counties_sc.richland_tax_sale_sealed_bid
"""
from __future__ import annotations

import re
from datetime import datetime
from typing import Iterable

import structlog
from tenacity import AsyncRetrying, retry_if_exception_type, stop_after_attempt, wait_exponential_jitter

from ...base_scraper import BaseScraper
from ...models import Listing, ListingType, PropertyKind
from .. import _xlsx_stdlib as xs
from .richland_flc import parse_flc_xlsx

log = structlog.get_logger()

PAGE_URL = "https://www.richlandcountysc.gov/Property-Business/Taxes/Delinquent-Taxes/Tax-Sale"
BASE = "https://www.richlandcountysc.gov"
_LINK = re.compile(r'href="([^"]*sealed-bid[^"]*\.xlsx)"', re.I)
_DATE = re.compile(r"[A-Z][a-z]+ \d{1,2}, \d{4}")


def find_xlsx_url(html: str) -> str | None:
    m = _LINK.search(html or "")
    if not m:
        return None
    u = m.group(1)
    return u if u.startswith("http") else BASE + u


def sale_date_from_rows(rows: list[list[str]]) -> datetime | None:
    for r in rows[:4]:
        for c in r:
            m = _DATE.fullmatch((c or "").strip())
            if m:
                try:
                    return datetime.strptime(m.group(0), "%B %d, %Y")
                except ValueError:
                    return None
    return None


class RichlandTaxSaleSealedBid(BaseScraper):
    slug = "counties_sc.richland_tax_sale_sealed_bid"
    name = "Richland County SC tax-sale sealed-bid listing"
    category = "county_tax"
    timeout_s = 90.0
    expected_min_count = 0
    optional = True

    async def fetch(self) -> Iterable[Listing]:
        from curl_cffi.requests import AsyncSession
        from curl_cffi.requests.exceptions import (
            ConnectionError as CCConnectionError, ConnectTimeout, ReadTimeout, Timeout,
        )

        out: list[Listing] = []
        async with AsyncSession() as s:
            # Same single-fetch-gates-everything shape as richland_flc.py's own fetch(), and
            # the same fix already applied there (and to arcgis_webmap.query_features,
            # the Column legal-notice API scraper, spartan_weekly_legals.py, bid4assets.py)
            # tonight -- a bare curl_cffi call has no retry of its own, so a single transient
            # ConnectTimeout/ReadTimeout silently reported an empty result, indistinguishable
            # from a genuine 0-row day. curl_cffi raises its own exception hierarchy, not
            # httpx's (confirmed in this project's venv, curl_cffi 0.13.0).
            async for attempt in AsyncRetrying(
                stop=stop_after_attempt(3),
                wait=wait_exponential_jitter(initial=1, max=8),
                retry=retry_if_exception_type((CCConnectionError, ConnectTimeout, ReadTimeout, Timeout)),
                reraise=True,
            ):
                with attempt:
                    r = await s.get(PAGE_URL, impersonate="chrome", timeout=40)
            if r.status_code != 200:
                log.warning("richland_sealed.page_fail", status=r.status_code)
                return out
            url = find_xlsx_url(r.text)
            if not url:
                log.warning("richland_sealed.no_xlsx_link")
                return out
            async for attempt in AsyncRetrying(
                stop=stop_after_attempt(3),
                wait=wait_exponential_jitter(initial=1, max=8),
                retry=retry_if_exception_type((CCConnectionError, ConnectTimeout, ReadTimeout, Timeout)),
                reraise=True,
            ):
                with attempt:
                    x = await s.get(url, impersonate="chrome", timeout=40)
            if x.status_code != 200 or x.content[:2] != b"PK":
                log.warning("richland_sealed.bad_download", status=x.status_code, n=len(x.content))
                return out
        data = x.content
        records = parse_flc_xlsx(data)
        sale = sale_date_from_rows(xs.read_rows(data))
        now = datetime.utcnow()
        for rec in records:
            out.append(Listing(
                source=self.slug,
                source_url=url,
                listing_type=ListingType.TAX_SALE,
                property_kind=PropertyKind.UNKNOWN,
                state="SC",
                county="Richland",
                parcel_id=rec["parcel"],
                owner_name=rec["owner"],
                defendant=rec["owner"],
                street_address=rec["location"],
                opening_bid=rec["opening_bid"],
                sale_date=sale,
                description=(f"Richland County delinquent-tax sealed-bid parcel {rec['parcel']} at "
                             f"{rec['location']}, open bid ${rec['opening_bid']:,.2f}"),
                first_seen=now,
                last_seen=now,
                raw={"richland_sealed_bid": {"open_bid": rec["opening_bid"]}},
            ))
        log.info("richland_sealed.done", count=len(out), sale=str(sale))
        return out
