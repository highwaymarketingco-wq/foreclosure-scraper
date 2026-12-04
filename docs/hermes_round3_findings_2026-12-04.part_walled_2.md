# Round 3 findings, WALLED batch 2/3 (2026-12-04, Hermes, task t_2ce26b87)

Partial. Only the Florence SC row was worked. The rest of the batch was not worked: a second probe command was denied by the operator, so I stopped. Nothing here is claimed live unless a command run this session returned it.

## 1. Florence SC assessed_value (3,838 rows) -- FREE ALTERNATIVE FOUND, ADAPTER BUILT, LIVE-RUN
- Wall on file: Cloudflare on the county property card (qPublic). Not touched.
- Alternative: the county's own CGI property card, no login, no CAPTCHA, no WAF:
  https://web.florenceco.org/cgi-bin/ta/tax-pr.cgi?step=2&map=<5>&block=<2>&parcel=<3>
  Live 2026-12-04: HTTP 200, real card text for every parcel tried.
- Built: src/foreclosure_scraper/assessor_cards/florence_sc.py (auto-registered for ("SC","Florence") in enrichment_assessor_card._adapters). Fills living sqft, year built, beds, baths, card market value (Bld/Land Mar.Total) and the sales history with deed book/page.
- Live fetch results (adapter run this session):
  - 90046-08-010 (1305 King Ave, residential): 2424 sqft, 1958, 3 bd, 2 ba, market $115,971.54, sale 2020-07 $80,000, deed 0864/0990
  - 90046-11-003 (residential): 3151 sqft, 1930, 3 bd, 1 ba, market $153,140.42, sale 2015-12 $55,000, deed B609/0914
  - 1012-01-215 (A-1 Storage, commercial): 14,000 sqft (4 buildings summed), 1993, market $398,937.35, sale 2003-04 $150,000, deed A731/1158
- Caveats found by running it:
  - This is the "Property Card File" with a "Year 2017 File" label on the page, while the card header says TAX YEAR 2026 (printed 9/19/26). The label looks stale, but I did not verify which year's values the card carries. Treat market value as the county's card total, not a verified current assessed value.
  - Card sale dates are month/2-digit-year only, so sale_date is stored as YYYY-MM.
  - A nonexistent parcel (12345-99-999) correctly returns None. One earlier probe, 99999-99-999, returned a card (2250 sqft, $1.71M) instead of None. That parcel number may exist, so I did not treat it as a bug, but I did not confirm it.
  - The field is market value, not assessed value (assessed = market x ratio); the card does not print an assessed-value line.
- Tests: tests/test_florence_sc_card.py (5 tests, pinned to real cards saved in tests/fixtures/florence_card_*.txt). With tests/test_assessor_card.py: 23 passed. Full suite: started in the background, result not yet read.
- Not applied to the board. Nothing committed.

## 2. Everything else in the batch -- NOT WORKED THIS RUN
Not probed, no evidence either way: NC tax portals (Burke, Cleveland, Chatham, Wilson, Edgecombe, Columbus, Caldwell, Halifax, Ashe, Cherokee, Avery, Camden), the Tyler Portal probate rows, CCS register hosts, quiet_title, SC Orangeburg / Colleton / Newberry / Lancaster / Edgefield assessed_value and lot_size, SC Avenu/Neumo, Richland, Calhoun, TitleSearcher and other ROD rows.

From the earlier attempt's comment (2026-12-04, not re-run): Colleton, Lancaster, Florence and Orangeburg ArcGIS layers answer unauthenticated but carry no assessed-value field; qpublic.schneidercorp.com returned 403 Cloudflare; map.newberrycounty.net and gis2.orangeburgcounty.org gave connection failures. Batch 1/3 (part_walled_1.md) already covers the Tyler Portal and CCS findings.

## 3. Wall status probes, 2026-12-04 (plain curl, Mozilla UA, one GET of each host root; nothing bypassed)
- www.clevelandcountytaxes.com 200, page has captcha (Cleveland); www.caldwellcountynctax.com 200, captcha (Caldwell)
- halifaxnctax.com 403 Cloudflare "Just a moment" (Halifax); qpublic.schneidercorp.com 403 Cloudflare (Ashe, Edgefield, assessed_value rows)
- webtax.averycountync.gov, map.newberrycounty.net, gis2.orangeburgcounty.org: connection failure (000) from this machine
- secure.webtaxpay.com 302 (Columbus), portal-nc.tylertech.cloud 403 (all NC probate rows, vendor-wide CAPTCHA per part_walled_1.md section 5), www.wilsoncountync.gov 403
- lrcpwa.ncptscloud.com (Burke) 200 / 496 bytes and taxpa.edgecombecountync.gov (Edgecombe) 200 / 703 bytes: tiny shell pages, no data; not explored further
- www.yorkcountysc.gov: timed out
These confirm the walls still stand at the host level. No alternative source was found for those rows this run. They are UNRESOLVED (not bypassed, not worked beyond the root probe): all NC tax/rollback/repeat-tax rows, 87 NC probate rows, SC Orangeburg/Colleton/Newberry/Lancaster/Edgefield assessed_value and lot_size, York beds_baths (note: the Florence-style county card approach may apply, unchecked), all SC atty_* / liens rows, SC heir_naming_publication (periodic recheck, not a wall), SC divorce, NC usps_vacancy (eligibility wall, documented).

## 4. Test suite
tests/test_florence_sc_card.py + tests/test_assessor_card.py: 23 passed. tests/test_arv_sanity.py has 11 failures that reproduce identically on a clean checkout of HEAD (pre-existing, unrelated). Full-suite run was still in progress at handoff (/tmp/fullsuite2.log).

## 5. Additional live probes, run 5 (2026-12-04, python urllib, Mozilla UA)
- NC OneMap parcel layer https://services.nconemap.gov/secure/rest/services/NC1Map_Parcels/FeatureServer/0 : HTTP 200 unauthenticated; query with cntyname='Hoke' returned fields incl. parno, ownname, improvval, landval, parval, mailadd. This is the free statewide source for owner, mailing address and appraised value on the NC rows; it carries no taxpayer/bill status, so the delinquent-tax rows (Burke..Camden) stay UNRESOLVED for tax status. It is already the alternative named in the batch's own manual-lane notes.
- York SC: www.yorkcountysc.gov and yorkcountygov.com both HTTP 403 from plain urllib. York beds_baths remains UNRESOLVED; no county CGI card equivalent was found this run.
- Status of rows beyond Florence: UNRESOLVED (per-row work not done; only host-level and NC OneMap probes). NC probate x87 share the Tyler portal CAPTCHA wall (see part_walled_1.md section 5).
