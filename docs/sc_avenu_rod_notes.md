# SC Avenu Insights ROD Scraper

## Overview

Scraper for Williamsburg, Kershaw, and Newberry counties in South Carolina.
All three counties use the same Avenu Insights/Neumo Records Management platform.

**Platform**: https://{county}sc.avenuinsights.com  
**Counties**: williamsburg, kershaw, newberry  
**Estimated rows**: 17,344 total (5,800 + 5,800 + 5,744)

## Authentication

Requires login credentials stored in (gitignored, values never committed):
- `.secrets/avenu_insights/email.txt`
- `.secrets/avenu_insights/password.txt`

**Login flow**:
1. GET `/Public/{county}sc/Account/Login` to extract `__RequestVerificationToken` CSRF token
2. POST credentials + token to same URL
3. Session cookies persist for subsequent requests

## Data Collection Strategy

RESOLVED 2026-11-29: there is no separate Kendo Grid "read" endpoint. A
single GET returns the data directly:

**GET** `/Public/{county}sc/InstrumentGrid/Search` with query params:
- `SearchCriteria=5` ("Recorded Date" in the platform's own UI dropdown)
- `SearchType=S`
- `StartDate` / `EndDate` (MM/DD/YYYY format)

Response JSON shape: `{"status": "Success", "search": {..., "Names": [...]}}`
— the instrument rows are `search.Names`, present in the SAME response as
the search submission itself. `IndexMultiSelect` is echoed back in the
response but does **not** narrow results server-side (confirmed live:
identical row count with/without it); every instrument kind in the date
window comes back, so index-type narrowing (DEED/MORTGAGE/JUDGEMENT/
TAXLIEN) is done client-side on each row's own `IndexID` field instead.

This is the exact GET-to-`/Search` pattern `cherokee_rod.py` already uses
live (confirmed working 2026-10-13) against this same Avenu/GRIDS platform
— the previous POST to a guessed `/InstrumentGrid` Kendo endpoint (tried
through commit 7004105f6, 2026-11-24) was a dead end that never existed.

## Instrument Index Types

We search these distress-related indices (from live platform data):

| ID | Name | Purpose |
|----|------|---------|
| 1 | DEED | Foreclosure deeds, sheriff deeds |
| 2 | MORTGAGE | LIS PENDENS may appear here |
| 4 | JUDGEMENT | Foreclosure judgments |
| 5 | TAXLIEN | Tax lien filings |

## Record Structure

Grid returns JSON with records containing:

| Field | Description |
|-------|-------------|
| `InstrumentID` | Unique identifier |
| `InstrumentDateAsString` | Recorded date (MM/DD/YYYY or /Date(ms)/) |
| `DirectName` | Grantor (party conveying) |
| `IndirectName` | Grantee (party receiving) |
| `Act` | Instrument number |
| `Kind` | Instrument type (e.g., "LIS PENDENS", "FORECLOSURE DEED") |
| `Description` | Additional details |
| `Book`, `Volume`, `Page` | Recording location |

## Distress Classification

Filters for instruments matching keywords:
- LIS PENDENS, FC, FORECLOSURE, SHERIFF, TAX
- JUDGMENT, DECREE, NOTICE OF SALE, MASTER IN EQUITY

Maps to ListingType:
- `LIS_PENDENS`: Lis pendens notices
- `FORECLOSURE_SALE`: Foreclosure-related deeds
- `SHERIFF_SALE`: Sheriff sales, master in equity sales
- `TAX_LIEN`: Tax lien filings
- `TAX_SALE`: Tax sale deeds

## Testing

### Unit Tests

```bash
cd /Users/cashhigh/foreclosure-scraper
.venv/bin/python -m pytest tests/test_sc_avenu_rod.py -v
```

Tests cover:
- Date parsing (`/Date(ms)/` and `MM/DD/YYYY` formats)
- Distress instrument detection
- Listing type classification

### Integration Test (Manual)

```bash
cd /Users/cashhigh/foreclosure-scraper
.venv/bin/python scripts/test_login_williamsburg.py
```

Create test script:
```python
import asyncio
from foreclosure_scraper.scrapers.counties_sc.sc_avenu_rod import ScAvenuRod

async def test():
    scraper = ScAvenuRod()
    listings = await scraper.fetch()
    print(f"Found {len(listings)} distress listings")
    if listings:
        print(f"Sample: {listings[0].source_url}")

asyncio.run(test())
```

### Live Run

```bash
.venv/bin/python -m foreclosure_scraper run counties_sc.sc_avenu_rod
```

## Known Gaps

1. ~~Grid data endpoint not fully confirmed~~ — RESOLVED 2026-11-29, see above.

2. **Pagination**: Not yet an observed problem — a single GET already returned
   every row in the (default 90-day) window with no `skip`/`take` sent at all
   (779 / 2814 / 1463 rows live for williamsburg/kershaw/newberry). Unknown
   whether the endpoint caps results on a much wider date range; untested
   beyond the scraper's default `_LOOKBACK_DAYS=90`.

3. **Session timeout**: Unknown session lifetime. May need refresh logic for long runs.

## Troubleshooting

### Login fails
- Verify credentials in `.secrets/avenu_insights/`
- Check CSRF token extraction (ASP.NET regenerates on each page load)
- Ensure httpx client `follow_redirects=True` is set

### No grid data returned
- Login succeeded but grid endpoint is wrong
- Use browser dev tools to capture actual grid read endpoint
- Search may need to be submitted before grid reads

### Empty results
- Distress filter may be too restrictive
- Check `_is_distress_instrument()` keyword list
- Verify date range has data (`_LOOKBACK_DAYS` environment variable)

## Future Enhancements

1. **Document links**: Platform has image viewer at `/Public/{county}sc/InstrumentGrid/Details?InstrumentID={id}`. Could extract PDFs.

2. **Property matching**: Records have `DirectName`/`IndirectName` but no addresses. Needs enrichment via name→property resolution or county GIS.

3. **Multi-page support**: Add pagination if row counts exceed single-page limit.

4. **Monitoring**: Add expected row counts per county for anomaly detection.
