# NC eCourts foreclosure special proceedings via the WAF-cleared session (task t_9689054d)

Dry run. Nothing was written to the board, no crontab change, no push, no board load.

## Answer

Yes. The same session that `tyler_nc_smartsearch.open_session()` builds for estates enumerates special proceedings. No code change was needed: pass `case_type="Special Proceedings (non-confidential)"` and `criteria="26SP*"` to `SmartSearchSession.search()`.

## What was run (2026-12-21, local Mac, curl_cffi HTTP only, no browser)

- `open_session()`: WAF cleared on attempt 1 via 2Captcha amazon_waf (one solve, owner-authorized lane).
- Window: 2026-11-21 to 2026-12-21 (30 days), filed date.
- Case type dropdown has 13 top-level options; the only special-proceedings one is "Special Proceedings (non-confidential)". There is no foreclosure-specific option, so foreclosures are picked from the results by the grid's `caseType` column = "Foreclosure (Special Proceeding)".

## Row counts

| County | All SP cases (30d) | Foreclosure (Special Proceeding) | Capped? |
|---|---|---|---|
| Buncombe | 49 | 12 | no |
| Wake | 187 | 71 | no |

Cross-checks:
- One 30-day search and a union of five weekly searches give identical totals (49 and 187), so there is no hidden truncation. The 200-row cap was never reached (largest single response 187).
- `26SP*` and `26SP0*` return the same sets.
- Location column: Buncombe 45/49 "Buncombe Clerk of Superior Court" (rest Buncombe County/District Court), Wake 186/187 Wake clerk. County filter held.
- Case numbers are unique (49 and 187 distinct). Suffix -100 = Buncombe, -910 = Wake.
- Zero rows outside the foreclosure caseType carry "foreclos" or "deed of trust" in the style, so the caseType filter did not miss any by title.
- Other types in the same results (not foreclosures): Special Proceeding, Name Change, Incompetency, Adoption.
- Filed dates in the foreclosure subset span 11/23 to 12/21 (Wake foreclosure filings run through 12/21; some days have none).

### Buncombe: first 5 of 12 foreclosure cases

| case | filed | status | style |
|---|---|---|---|
| 26SP000713-100 | 11/23/2026 | Pending | IN THE MATTER OF THE FORECLOSURE OF A DEED OF TRUST Christina Johnson |
| 26SP000715-100 | 11/24/2026 | Pending | IN THE MATTER OF THE FORECLOSURE OF A DEED OF TRUST William A. Bloomfield |
| 26SP000718-100 | 11/24/2026 | Pending | IN THE MATTER OF THE FORECLOSURE OF A DEED OF TRUST Sherry Fitzpatrick |
| 26SP000724-100 | 11/30/2026 | Pending | IN THE MATTER OF THE FORECLOSURE OF A DEED OF TRUST Roger D Edmonds |
| 26SP000725-100 | 11/30/2026 | Pending | IN THE MATTER OF THE FORECLOSURE OF A DEED OF TRUST Kim P. Lake |

### Wake: first 5 of 71 foreclosure cases

| case | filed | status | style |
|---|---|---|---|
| 26SP002714-910 | 11/23/2026 | Pending | FORECLOSURE - Molly Long |
| 26SP002716-910 | 11/23/2026 | Pending | IN THE MATTER OF THE FORECLOSURE OF A DEED OF TRUST Hatteras Holdings, LLC |
| 26SP002722-910 | 11/23/2026 | Pending | FORECLOSURE (HOA) - Theresa Jones |
| 26SP002723-910 | 11/23/2026 | Pending | FORECLOSURE (HOA) - Laura Jane Stewart Hines |
| 26SP002724-910 | 11/23/2026 | Pending | FORECLOSURE (HOA) - Carolyn Putterman Unknown Heirs |

## Limits and what did not work

- The grid gives case number, style (party text), filed date, status, location, case type. It does not give the property address, parcel, sale date or lender. A foreclosure SP row is a lead signal (owner/grantor name plus county), not a property record. Address needs a case-detail fetch (`caseId` is in each row) or a Register of Deeds / notice-of-sale match. I did not test detail fetches.
- Party name in the style is inconsistent: "FORECLOSURE - Lauren Knapp" vs "IN THE MATTER OF THE FORECLOSURE OF A DEED OF TRUST <name>"; the named party can be the borrower or the lender/trustee (e.g. "Carolinas Properties LLC" may be either). A name parser would need tests before any ingest.
- Not tested: other counties, windows longer than 30 days, 2Captcha cost per session beyond the one solve, whether the session survives past about 90s of use (the module already retries and re-clears for that).
- Nothing about the existing `nc_ecourts_estates.py` scraper was changed, so there is no scraper yet that emits these as Listings.

## Board

No write attempted. Before/after board counts and `board_manifest.py --verify` were therefore not applicable.

## Suggested next step (not done)

Add an SP mode to the estates scraper (or a sibling) that calls `enumerate_county` with the SP case type, keeps caseType = Foreclosure, fetches detail by `caseId` for the property address, then dry-runs through `scripts/run_scoped_scrapers.py` before any apply.
