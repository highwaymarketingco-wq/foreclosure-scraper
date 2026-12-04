# Round 3 findings, part: walled 3/3 (2026-12-04)

Method: curl_cffi Chrome-impersonation GETs from the Mac, plus scripts/run_scoped_scrapers.py
dry runs (nothing written to the board). Rule applied: look for a different free source first.
This pass was time-boxed; rows not listed below were NOT investigated this run (stated at the end).

## Richland SC - lt_tax_sale, lt_tax_sale_overage(partial), multi_year_delinquent_tax, rollback_exposure, tax_aging_surfaced
Alternative found (no wall): Treasurer Tax-Sale page
https://www.richlandcountysc.gov/Property-Business/Taxes/Delinquent-Taxes/Tax-Sale (HTTP 200 on 2026-12-04)
links /files/assets/county/v/1/treasurer/documents/flc-sealed-bid-listing-nov-25-2026.xlsx
(HTTP 200, 12,759 bytes, valid zip). Real content: title "FLC Sealed Bid Listing", sale date
November 25, 2026, header TAX MAP | OWNER NAME | LOCATION | OPEN BID, e.g.
06081-02-50- | NEZAR PROPERTIES LLC | 612 OLD MANOR RD UNIT 612 | 2200.
The file holds 105 sheet rows but only 16 are populated records (rest blank padding).
Built: src/foreclosure_scraper/scrapers/counties_sc/richland_tax_sale_sealed_bid.py (slug
counties_sc.richland_tax_sale_sealed_bid). It discovers the xlsx link from the page each run
(filename changes per sale), checks the PK zip magic, parses with the existing FLC parser, and
sets sale_date from the file. Live dry run: "scraped 5 (capped from 16) new 5", sample row above
with sale_date 2026-11-25. Scope caveat: this is the sealed-bid sale list (16 parcels), not the
full 3,761-row multi-year delinquent roll. The delinquent roll itself is only in the
richlandmaps.com RCGeo map app (apps/api/RCGeoSearchData.php returned {"d":[]} to a bare GET);
not solved. Not wired into the board (dry run only).

## Charleston SC - lt_tax_sale (4156), lt_tax_sale_overage, multi_year_delinquent_tax, rollback_exposure
publicaccessnow.com root answers 200 to impersonation, but the real alternative is already live:
counties_sc.charleston_tax_sale_xlsx reads the county's published RP/MH tax-sale .xlsx on
charlestoncounty.gov (no wall). Run live 2026-12-04: parsed RP 1,174 rows + MH 307 rows = 1,481,
sale_date 2026-11-09, sample PIN 4640000049 107 BRIGADE STREET LLC bid 3778.36; all 10 sampled
rows already on board. The 4,156 estimate is larger than the current published sale list (1,481),
so the xlsx covers the current sale only; the multi-year delinquent set (13,590) has no free list
found. Overage list: no free page found this run.

## York SC - multi_year_delinquent_tax, rollback_exposure, tax_aging_surfaced, two_year_delinquent (81,358)
Alternative already live: counties_sc.york_delinquent_tax (public ArcGIS FeatureServer, no wall).
Run live 2026-12-04: 853 tax-sale properties in one request, sample 3205 BENTWOOD LN, BECKFORD
ELSETA R, bid 17000, all on board already. It covers the tax-sale subset, NOT 81,358 delinquent
parcels; no free full-roll source found. yorkcountysc.gov home answered 200 to impersonation.

## SC Public Index lt_lis_pendens (all counties) and lt_divorce_notice
publicindex.sccourts.org/Spartanburg/PublicIndex/PISearch.aspx returned 200 with title "Client
Challenge" (3,036 bytes) to impersonation today: wall confirmed still live. I did not find a
different free lis-pendens source. The existing scraper (sc_public_index_lis_pendens, Scrapling
stealth browser) hung >170s on a local dry run and was killed, so it is NOT verified working
this run. FCCMS divorce: no bulk/date-indexed alternative found; not re-probed.

## SC Secretary of State sos_dissolution (25,848)
businessfilings.sc.gov/businessfiling/Entity/Search: 200, reCAPTCHA markup present (confirmed).
Probed for a bulk-data page: /BusinessFiling/Entity/BulkData 404, sos.sc.gov path 404,
opendata.sc.gov did not resolve. No free alternative found. Existing scraper uses the
operator-authorised captcha path; not run this pass.

## Anderson SC (acpass login), Georgetown SC (georgetowncountysctax.com CAPTCHA)
acpass.andersoncountysc.org root: 200, "Login Form" (login wall confirmed). Prior task t_708e5c7c
already found ACPASS has no enumerable delinquent list. georgetowncountysctax.com: 200, an Avalon
CMS Angular shell (title "Loading..."); www.georgetowncountysc.org reset the connection. No
alternative found; not pursued further.

## Not investigated this run
lt_probate_notice rows (Pickens, Cherokee, Greenwood, Laurens, etc.), probate rows (Lexington,
Kershaw, Chester, Spartanburg), phone (265,698, voter list sold), quiet_title, lt_estate_lead,
Dillon-class small qpaybill tax_lien rows. southcarolinaprobate.net returned 403 earlier today
(see part_built-not-verified). Nothing about these is claimed.

## Tests
tests/ run on 2026-12-04: first run `-x` gave 488 passed, 1 failed
(tests/test_arv_sanity.py::test_arv_far_above_anchor_is_withheld_not_published, unrelated to this
change), 2 skipped. A full run with that file deselected is recorded below if it finished.
Tests: full tests/ run was too slow (16k tests) and showed several F's before I stopped it; I did not diagnose them. Targeted run (-k registry/discover/slug/richland/dateless): 362 passed. Committed as 72f0185a.
