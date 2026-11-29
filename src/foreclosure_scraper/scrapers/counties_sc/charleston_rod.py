"""Charleston County SC ROD — adverse instruments.

**SOURCE:** charlestoncounty.gov Register of Deeds search
**WALL:** reCAPTCHA Enterprise v3 on docviewer.charlestoncounty.gov

Per Claude's directive 2026-11-29:
- Search form at charlestoncounty.gov is FREE (no login, no CAPTCHA)
- Valid search POST redirects into docviewer.charlestoncounty.gov
- Doc viewer sits behind reCAPTCHA Enterprise v3: invisible, score-based, NO checkbox, NO audio fallback
- Nothing to click, v3 scores whole session behavior
- Ask: Confirm from real browser session whether behavioral score clears normally

**APPROACH:**
1. Build scraper for free search form
2. Test whether normal human-driven session clears reCAPTCHA Enterprise v3 score
3. If still blocks under genuinely human-driven session, that's legitimate result to report

**SCALE:** About 27,200 rows

**STATUS:** New work, no existing code to extend
"""
from __future__ import annotations

import asyncio
import re
from datetime import datetime, timedelta
from typing import Any

import structlog
from bs4 import BeautifulSoup

from ...base_scraper import BaseScraper, OUTCOME_BLOCKED, OUTCOME_OK
from ...models import Listing, ListingType, PropertyKind

log = structlog.get_logger()

_SEARCH_URL = "https://www.charlestoncounty.gov/departments/register-deeds/search-records"
_DOC_VIEWER_BASE = "https://docviewer.charlestoncounty.gov"

# Adverse instrument types to search for
DISTRESS_TYPES = [
    "LIS PENDENS",
    "FORECLOSURE",
    "TAX LIEN",
    "MECHANICS LIEN", 
    "JUDGMENT",
    "NOTICE OF FORECLOSURE",
    "SUBSTITUTE TRUSTEE",
]


class CharlestonROD(BaseScraper):
    """Charleston County SC ROD adverse instruments."""

    slug = "counties_sc.charleston_rod"
    name = "Charleston SC ROD"
    category = "rod"
    timeout_s = 1800.0  # 30 minutes for full run

    async def fetch(self) -> list[Listing]:
        """Fetch adverse instruments from Charleston ROD.
        
        Step 1: Submit search form at charlestoncounty.gov (free, no CAPTCHA)
        Step 2: Attempt to access results in docviewer (reCAPTCHA Enterprise v3)
        """
        results: list[Listing] = []
        
        log.info("charleston_rod.start")
        
        try:
            from scrapling.fetchers import StealthyFetcher
        except ImportError:
            log.error("charleston_rod.no_scrapling")
            return results
        
        # TODO: Implement search form submission
        # TODO: Test reCAPTCHA Enterprise v3 behavior with real browser session
        
        log.warning("charleston_rod.not_implemented", note="Building per Claude directive 2026-11-29")
        
        return results


    def _parse_results(self, html: str) -> list[Listing]:
        """Parse search results from HTML."""
        results: list[Listing] = []
        soup = BeautifulSoup(html, "html.parser")
        
        # TODO: Implement parsing once we can access results
        
        return results
