"""Anderson County SC delinquent tax via ACPASS login.

Anderson County SC provides delinquent tax data through ACPASS
(https://acpass.andersoncountysc.org), a free public portal that
requires account registration (confirmed free 2026-11-30).

Authentication: POST to /loginreg3/login.php with email and password.
Search: Navigate to delinquent tax list after login.

Credentials stored in .env as ACPASS_EMAIL and ACPASS_PASSWORD.

Estimated volume: ~3,388 properties.
"""
from __future__ import annotations

import os
import re
from datetime import datetime
from typing import Iterable

import httpx
import structlog
from bs4 import BeautifulSoup

from ...base_scraper import BaseScraper
from ...models import Listing, ListingType, PropertyKind

log = structlog.get_logger()

BASE = "https://acpass.andersoncountysc.org"
LOGIN_URL = f"{BASE}/loginreg3/login.php"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_5) AppleWebKit/605.1.15 "
        "(KHTML, like Gecko) Version/17.5 Safari/605.1.15"
    ),
}


async def _login(client: httpx.AsyncClient) -> bool:
    """Login to ACPASS and return session validity.
    
    Returns True if login succeeded, False otherwise.
    """
    email = os.environ.get("ACPASS_EMAIL")
    password = os.environ.get("ACPASS_PASSWORD")
    
    if not email or not password:
        log.error("ACPASS credentials not found in environment")
        return False
    
    try:
        # POST login
        resp = await client.post(
            LOGIN_URL,
            data={
                "email": email,
                "password": password,
                "login": "Login",
            },
            headers=HEADERS,
            follow_redirects=True,
            timeout=30.0,
        )
        
        # Check if login succeeded by looking for typical post-login indicators
        # Usually redirects to welcome.htm or similar
        if resp.status_code == 200:
            # Check for login failure indicators
            text = resp.text.lower()
            if "invalid" in text or "incorrect" in text or "login failed" in text:
                log.error("Login failed: invalid credentials")
                return False
            
            # Check for success indicators
            if "welcome" in text or "logout" in text or resp.url.path != "/loginreg3/login.php":
                log.info("Login successful", final_url=str(resp.url))
                return True
        
        log.error("Login failed", status=resp.status_code, url=str(resp.url))
        return False
        
    except Exception as e:
        log.error("Login error", error=str(e))
        return False


class AndersonACPASSDelinquentTax(BaseScraper):
    """Anderson County SC delinquent tax scraper via ACPASS."""
    
    slug = "anderson_acpass_tax"
    
    async def fetch(self):
        """Fetch delinquent tax listings from Anderson County ACPASS."""
        async with httpx.AsyncClient(
            headers=HEADERS,
            follow_redirects=True,
            timeout=30.0,
        ) as client:
            # Login first
            if not await _login(client):
                log.error("Failed to login to ACPASS")
                return
            
            # Navigate to delinquent tax list
            # Need to explore the actual structure after login
            # Common paths: /tax/, /delinquent/, /reports/
            
            # Try common delinquent tax URLs
            possible_paths = [
                "/tax/delinquent.php",
                "/tax/delinquent_list.php",
                "/reports/delinquent.php",
                "/delinquent/list.php",
                "/realproperty/delinquent.php",
                "/taxsearch/delinquent.php",
            ]
            
            # First, get the welcome page to find the actual delinquent link
            resp = await client.get(f"{BASE}/welcome.htm", headers=HEADERS)
            if resp.status_code == 200:
                soup = BeautifulSoup(resp.text, "html.parser")
                
                # Look for delinquent tax links in the page
                for link in soup.find_all("a", href=True):
                    href = link["href"]
                    text = link.get_text(strip=True).lower()
                    
                    if "delinquent" in text or "delinquent" in href.lower():
                        log.info("Found delinquent link", href=href, text=text)
                        
                        # Normalize URL
                        if href.startswith("/"):
                            url = f"{BASE}{href}"
                        elif href.startswith("http"):
                            url = href
                        else:
                            url = f"{BASE}/{href}"
                        
                        # Fetch the delinquent list
                        resp = await client.get(url, headers=HEADERS)
                        if resp.status_code == 200:
                            async for listing in self._parse_delinquent_page(resp.text, url):
                                yield listing
                            return
            
            # If we didn't find a link, try the common paths
            for path in possible_paths:
                url = f"{BASE}{path}"
                try:
                    resp = await client.get(url, headers=HEADERS)
                    if resp.status_code == 200 and len(resp.text) > 500:
                        log.info("Found delinquent page", path=path)
                        async for listing in self._parse_delinquent_page(resp.text, url):
                            yield listing
                        return
                except Exception as e:
                    log.debug("Path not found", path=path, error=str(e))
                    continue
            
            log.error("Could not find delinquent tax page")
    
    async def _parse_delinquent_page(self, html: str, page_url: str):
        """Parse a delinquent tax list page.
        
        This is a placeholder - actual parsing will depend on the HTML structure.
        """
        soup = BeautifulSoup(html, "html.parser")
        
        # Look for tables (most common structure for tax lists)
        tables = soup.find_all("table")
        if not tables:
            log.warning("No tables found on delinquent page")
            return
        
        count = 0
        for table in tables:
            rows = table.find_all("tr")
            if len(rows) < 2:  # Skip tables without data rows
                continue
            
            # Try to find header to understand column structure
            headers = []
            first_row = rows[0]
            for cell in first_row.find_all(["th", "td"]):
                headers.append(cell.get_text(strip=True).lower())
            
            # Skip if headers don't look like tax data
            if not any(h for h in headers if "tax" in h or "owner" in h or "amount" in h or "parcel" in h):
                continue
            
            log.info("Found tax table", headers=headers[:5], row_count=len(rows))
            
            # Parse data rows
            for row in rows[1:]:  # Skip header
                cells = row.find_all("td")
                if len(cells) < 3:  # Need at least a few columns
                    continue
                
                # Extract basic data
                row_data = [cell.get_text(strip=True) for cell in cells]
                
                # Try to extract key fields
                # This is a generic approach - adjust based on actual structure
                owner = None
                parcel = None
                amount = None
                address = None
                
                for i, cell_text in enumerate(row_data):
                    if i < len(headers):
                        header = headers[i]
                        
                        if "owner" in header or "name" in header:
                            owner = cell_text
                        elif "parcel" in header or "tax" in header and "id" in header:
                            parcel = cell_text
                        elif "amount" in header or "balance" in header or "owed" in header:
                            amount = cell_text
                        elif "address" in header or "location" in header:
                            address = cell_text
                
                # Create listing if we have minimum data
                if owner or parcel:
                    count += 1
                    yield Listing(
                        source=self.slug,
                        source_url=page_url,
                        listing_type=ListingType.TAX_LIEN,
                        property_kind=PropertyKind.UNKNOWN,
                        owner_name=owner,
                        parcel_id=parcel,
                        street_address=address or None,
                        city="Anderson",
                        state="SC",
                        county="Anderson",
                        raw={
                            "anderson_acpass": {
                                "amount": amount,
                                "all_columns": row_data,
                                "headers": headers,
                            }
                        },
                    )
        
        log.info("Parsed delinquent records", count=count)
