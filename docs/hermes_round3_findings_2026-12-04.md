# Hermes Round 3 findings, merged (2026-12-04)

Merged from three part files (built-not-verified, sourced-not-built, no-source-known) for batch
scratch_csv_build/ai_batches/12_built-not-verified_no-source-known_sourced-not-built.txt.
Part entries below are preserved verbatim. No CAPTCHA/WAF-bypass code was written or modified for this merge.

## Summary

Batch rows (expanded from COUNTIES lists to county x column pairs): 526 total; built-not-verified 270, sourced-not-built 39, no-source-known 217.

Counts below are FINDING ENTRIES in each part file (one entry covers a county/column group), not rows.
Outcome labels were assigned by reading each entry's Outcome text; "fixed" and "needs login" had zero entries.

| outcome | built-not-verified | sourced-not-built | no-source-known | total |
|---|---|---|---|---|
| already built (no new work) | 0 | 6 | 2 | 8 |
| buildable, not built | 0 | 3 | 0 | 3 |
| dead/down | 4 | 3 | 0 | 7 |
| needs human CAPTCHA/WAF | 5 | 3 | 2 | 10 |
| none found | 0 | 0 | 10 | 10 |
| source live, row unconfirmed | 3 | 0 | 0 | 3 |
| verified | 14 | 0 | 1 | 15 |
| fixed | 0 | 0 | 0 | 0 |
| needs login | 0 | 0 | 0 | 0 |
| total entries | 26 | 15 | 15 | 56 |

## Needs human, CAPTCHA/WAF -- do not attempt

Every part-file line or entry flagged with "needs human" or marked walled (verbatim first lines):

### from built-not-verified

- [Broken / blocked] - probate_heir_spartan (Newberry SC, scportal.hostedbyspartan.com): TimeoutError in harness; curl returns 403 "Forbidden: Access is denied" from the Mac. Outcome: broken from this IP. needs human, CAPTCHA/WAF -- do not attempt.
- [Broken / blocked] - www.southcarolinaprobate.net (batch rows: Sumter, Marlboro, Florence, Aiken, Georgetown, Oconee, Charleston, York, Dorchester probate): plain GET returns 403 IIS "Access is denied" today, while the Charleston verifier (scprobatenet) returned a verdict via its own path. Root host is walled; per-county search path worked for one row. Outcome: partial; do not attempt bypass.
- [Broken / blocked] - avalon_tax Rutherford NC (d1ebsyxxbc7tep.cloudfront.net Wildfire/Records): HTTP 403 CloudFront "request could not be satisfied". Outcome: needs human, CAPTCHA/WAF -- do not attempt.
- [Broken / blocked] - tax_lien_paystar (Abbeville SC) and paystar_search (Berkeley SC, berkeleycountysc.paystar.io): HTTP 403, "circuit blocked". Outcome: needs human, CAPTCHA/WAF -- do not attempt.
- [Broken / blocked] - court_walls (SC Judicial Public Index, Spartanburg), divorce_sc_wall (Greenville), lien_registry_wall (Hampton, SCDOR/DEW): these verifiers return "wall" by design, never fetch. Outcome: needs human, CAPTCHA/WAF -- do not attempt.

### from sourced-not-built

- [Greene NC (atty_tax_verified_confirmed, beds_baths, sqft, multi_year_delinquent_tax, rollback_exposure, tax_ag] walled, needs human, CAPTCHA/WAF -- do not attempt. (I did not test whether the reCAPTCHA gates search; I stopped on seeing it.)
- [Brunswick NC (liens) - brunswick-live.inttek.net] walled, needs human, CAPTCHA/WAF -- do not attempt.
- [SC Chester, Aiken, Hampton (atty_tax_verified_confirmed, tax_aging_surfaced) - chestercountysctax.com / aikenc] walled, needs human, CAPTCHA/WAF -- do not attempt. The scraper already exists and is inert until the wall clears.

### from no-source-known

- [NC Haywood: atty_tax_verified_confirmed] walled-needs human CAPTCHA-WAF (do not attempt) for the tax search; none found otherwise. https://taxes.haywoodcountync.gov/ -> 703-byte IIS placeholder. County page https://www.haywoodcountync.gov/274/Tax-Collections (200) sends payers to https://secure.webtaxpay.com/index.php?site=full&county=haywood&state=NC which returns a "Verification Required" interstitial (1,590 bytes). No delinquent list link on the page.
- [NC Stanly, Northampton, Martin (atty_tax, multi_year, tax_aging, two_year)] walled-needs human CAPTCHA-WAF -- do not attempt. stanlytax.com serves a "Loading..." Angular shell (4,468 bytes); northamptonnctax.com (5,750) and tax.martincountyncgov.com (5,687) are the Catalis/Avalon shells; the home page loads Google reCAPTCHA and data sits behind avalon.sturgiswebservices.com, which returned 403 to a bare GET.

Also walled in other Round 3 lanes: see docs/hermes_round3_findings_2026-12-04.part_walled_*.md (not part of this merge).

# Section: BUILT-NOT-VERIFIED (verbatim from part_built-not-verified.md)

Method: the existing verifiers in src/foreclosure_scraper/verification/verifiers/ were run LIVE
from the Mac through verification.fetch.Fetcher (plain HTTP, per-host throttle, no solving, no
stealth, no login). Harness: for each verifier module, the first board row it applies to, taken
from docs/listings.json.gz (read-only; the board was NOT written, no board lock needed).
Run 2026-12-04 13:15-13:25 local; 53 verifiers, 1 row each. Raw output was in /tmp/r3/out.txt.
Plus plain curl liveness probes of named hosts (browser UA) at the same time.
No code was changed or committed, so there was nothing new to test. No CAPTCHA/WAF code written or run.

Caveat: this is one sampled row per verifier, not every county in the batch. A verdict of
"confirmed/stale/refuted" proves the SOURCE answers and parses; "unconfirmed" is not a source failure
unless the reason says so. The batch file's rows are listed by column; mapping below is by verifier/signal.

## Verified live (source up, parses, returned a decisive verdict on a real row)
- code_enforcement / Charleston SC (code_enforcement_charleston): confirmed, case BIS-05-26-03366, module CodeManagement.
- code_enforcement / Charlotte, Mecklenburg NC (city_open_data): confirmed, 2 open violations matched.
- code_enforcement / Gaston NC: confirmed (CEVEG20262170, CEPNU20253132 ...). Spartanburg SC: confirmed (parcel match, condition DL).
- code_enforcement / Henderson NC: REFUTED on the sampled row (case 3337, Zoning): source live, claim no longer true.
- condemned / Greenwood SC confirmed; Edgecombe NC (Rocky Mount layer) confirmed; York SC refuted (no_case_on_layer).
- elderly_disabled / York SC homestead flag confirmed live (HOMESTEAD present). Buncombe NC: refuted on sampled row (layer live).
- heir_roll / Chesterfield SC (heir_estate_wthgis): confirmed, roll still says heirs.
- jail_booking / Pickens SC: confirmed, Zuercher roster pickens-so-sc.zuercherportal.com live, 334 inmates, baseline 332.
  (jail_booking_new, jail_booking: the Zuercher vendor path works. Other vendors in the NC/SC county lists were not each sampled.)
- nc_ecourts_case / Currituck NC (divorce, 25CV000484-260): confirmed live. Covers the lt_divorce_notice and lt_lis_pendens NC rows' statewide source.
- bankruptcy_stay: Greenville SC and Anderson/Abbeville SC confirmed (open docket, scb); NC (ncwb 26-40239) answered stale (case closed). Source live.
- vacant_structure / Hendersonville NC layer live, confirmed. (Gaston/Lincoln "vacant" rows: no verifier sampled for those two counties; Lincoln code_enforcement_adl returned unconfirmed/no_identity.)
- tax_lien live and decisive: Gaston NC devnet confirmed; Chowan NC itsnet confirmed; Johnston NC crosswalk confirmed; Pasquotank NC confirmed;
  Polk NC confirmed; Mecklenburg NC pwa confirmed; Rowan NC confirmed; Wake NC confirmed; York SC confirmed.
  Source live but claim stale/paid: Alamance NC (paid_since_snapshot), Buncombe NC, Henderson NC (ptscloud), Watauga NC, Florence SC, Greenville SC, Greenwood SC corebtpay (not_yet_delinquent).
  Refuted: Spartanburg SC qpaybill.
  Outcome for lt_tax_sale/tax_lien SC Greenwood: corebtpay verifier live (greenwoodco.corebtpay.com answers 302 to its app, verifier returned a verdict).
- probate_heir: Greenville SC and Charleston SC (scprobatenet) answered stale/case_closed: sources live and parse.
- Beaufort SC treasurer www.beaufortcountytreasurer.com: 200, 434 KB page (title "Beaufort Treasurer") live. Aiken SC aikencountysctax.com: 200 (8.5 KB). Northampton NC www.northamptonnctax.com: 200 (5.7 KB). Liveness only; no per-row verifier for these three hosts exists in the verifiers list, so "built" is unconfirmed for them.

## Source live, row unconfirmed for a row-level reason (not a dead source)
- foreclosure_sale_list Gaston NC: sale_held_or_cancelled. heir_roll Rutherford NC: unconfirmed (roll live).
- tax_lien: Dorchester (billtrax), Transylvania (itspublic), New Hanover (munis), Perquimans: parcel_unresolvable. Pickens SC: not_on_current_list. Vance NC: detail_unreadable.
- foreclosure_rod_buncombe: no_property_identity. probate_heir_buncombe: no_decedent_name. sc_public_index_charleston: case_not_in_window. code_enforcement_adl Lincoln: no_identity.

## Broken / blocked
- probate_heir_spartan (Newberry SC, scportal.hostedbyspartan.com): TimeoutError in harness; curl returns 403 "Forbidden: Access is denied" from the Mac.
  Outcome: broken from this IP. needs human, CAPTCHA/WAF -- do not attempt.
- www.southcarolinaprobate.net (batch rows: Sumter, Marlboro, Florence, Aiken, Georgetown, Oconee, Charleston, York, Dorchester probate): plain GET returns 403 IIS "Access is denied"
  today, while the Charleston verifier (scprobatenet) returned a verdict via its own path. Root host is walled; per-county search path worked for one row. Outcome: partial; do not attempt bypass.
- avalon_tax Rutherford NC (d1ebsyxxbc7tep.cloudfront.net Wildfire/Records): HTTP 403 CloudFront "request could not be satisfied". Outcome: needs human, CAPTCHA/WAF -- do not attempt.
- tax_lien_paystar (Abbeville SC) and paystar_search (Berkeley SC, berkeleycountysc.paystar.io): HTTP 403, "circuit blocked". Outcome: needs human, CAPTCHA/WAF -- do not attempt.
- court_walls (SC Judicial Public Index, Spartanburg), divorce_sc_wall (Greenville), lien_registry_wall (Hampton, SCDOR/DEW): these verifiers return "wall" by design, never fetch. Outcome: needs human, CAPTCHA/WAF -- do not attempt.
- condemned/code_enforcement_adl York SC: Rock Hill GIS host rockhillgis.cityofrockhill.com returns 503 (62 bytes) and ConnectError on retries at 13:16 (curl 503 later). Outcome: source down today (transient?); re-check later.
- Tyrrell NC tyrrellcounty.egovpayments.com: 302 with a 22-byte body; no verifier exists and the redirect target was not followed. Unverified.
- Gates NC www.bttaxpayerportal.com: root is a 703-byte IIS placeholder (same as the sourced-not-built part finding). The vendor is CAMA-only, no tax data. Outcome: dead for lt_tax_lien/tax_aging_surfaced/two_year_delinquent claims.
- gis3.richmondnc.com (Richmond lt_tax_sale): connection fails (curl code 000). Outcome: down.

## Not checkable with an existing verifier
Comps (comps_tight, comps) and Guilford code_enforcement, Swain/Lenoir heir_estate, Alexander... jail_booking vendor mix, lt_* UNKNOWN county rows, SC probate counties without a verifier
(Cherokee, Marion, Jasper, McCormick, Darlington, Hampton, Orangeburg, Williamsburg, Edgefield, Abbeville, Clarendon, Pickens): the harness sampled only the first
row per verifier, so these were not individually exercised. They remain unverified for a later pass.
Disk note: the Mac data volume briefly hit 0 bytes free during this run (other jobs); no findings lost.

# Section: SOURCED-NOT-BUILT (verbatim from part_sourced-not-built.md)

Method: plain HTTP GET/POST from the Mac (urllib/curl, normal browser UA). No CAPTCHA, WAF or
bot-detection code was written or run. No code was built or committed and the board was not
touched, so the test suite was not re-run. Several rows were already investigated in earlier
sessions (module docstrings cited). This pass re-checked liveness and structure only.
Most rows are tax-roll attributions that earlier work already disproved or already wired.

## Johnston NC (atty_tax_verified_confirmed) - www.johnstonnc.gov
Live: 200, county home page only (checked 2026-12-04). No tax-roll app at this host. The
delinquent crosswalk scraper (scrapers/counties_nc/johnston_delinquent_tax_crosswalk.py) and
enrichment_johnston_two_year_delinquent.py already cover Johnston's per-year delinquent data.
Outcome: dead as a source (home page, not a roll). Existing builders cover the data.

## Person NC (atty_tax_verified_confirmed) and Surry NC (tax_aging_surfaced) - www.bttaxpayerportal.com
Live: root returns a 703-byte IIS placeholder, /Person and /Surry return 404 (tenant paths differ,
e.g. ITSPublicXX). enrichment_bt_parcel_info.py docstring (verified live 2026-10-16) says this
vendor is CAMA only: owner, deed, legal description, value. It carries no tax payment or
delinquency data. enrichment_bt_appraisal_card.py lists Surry (SU) as a dead tenant and notes a
Person/Martin mixup.
Outcome: dead for tax columns (CAMA only, no delinquency field; Surry tenant dead).

## Alamance NC (atty_tax_verified_confirmed) - property.spatialest.com
Live: root 404, but /nc/alamance-tax/ returns 200 (title "Alamance County NC, Tax Payment", Bootstrap
+ DataTables page). The getData.php endpoint answered with an empty body to a bare GET, so the query
params were not worked out. enrichment_alamance_tax_search.py already targets this tenant.
Outcome: live, already built (enrichment_alamance_tax_search.py). Nothing new.

## Craven NC (atty_tax_verified_confirmed) - gis.cravencountync.gov
Live: ArcGIS REST MapServer mMaps/Property answers. Layer 29 "TaxNotices" has 74,203 rows with
fields AccountNumber, BilledName, BillNumber, TaxRoll_ID, PID, FULLADD, FileName. It is a
PDF-filename index with no amount field. Layer 17 "TaxTable" holds real balances. Paging is
maxRecordCount 5000, JSON, no auth.
Outcome: already built (scrapers/counties_nc/craven_tax_table.py, layer 17). Nothing new.

## Dare NC (atty_tax_verified_confirmed, rollback_exposure, tax_aging_surfaced) - tax.darecountync.gov
Live: 200, taxcert.php page says "CONTACT TAX OFFICE ... FOR CERTIFICATION" (252.475.5952). My
probe of list.cfm?lastName=SMITH returned the generic Granicus home page, not results. The tax
lookup lives on other tenants, and enrichment_dare_tax_search.py already reads it.
Outcome: already built (enrichment_dare_tax_search.py). Nothing new.

## Montgomery NC (atty_tax_verified_confirmed, multi_year_delinquent_tax, tax_aging_surfaced, two_year_delinquent) - www.webgis.net
Live 2026-12-04: ArcGIS MapServer NC/Montgomery layer 1 "Parcels" returns 30,316 features, no auth.
Fields: PIN, Name_1..3, Addr_1..4, PhyAddress, DeedBook/Page, SalesAmt, TotASVCur, YearBuilt,
FinishedAr, Num_Bedrms, Num_Baths. There is NO tax-owed, bill or delinquency field.
Outcome: dead for tax-delinquency columns (assessment/CAMA only). Already used for CAMA via
enrichment_arcgis.py (NC_GIS Montgomery).

## Alexander NC (atty_tax_verified_confirmed, multi_year_delinquent_tax) - alexander.ustaxdata.com
Live, free, no login, no CAPTCHA (GET forms, ColdFusion).
 - Real property: GET /list.cfm?lastName=SMITH&... returns HTML, 15 rows/page, "Records 1 to 15 of 266",
   paged via PageNum_Recordset2=N. Columns: account, parcel, owner, situs, class, Tax Card link.
 - Tax bills: GET /taxlist.cfm?lastName=SMITH&firstName=&businessName=&lastName2=&firstName2=&streetNumber=&StreetName=&accountNum=&recpNum=&parcelNum=&Submit2=Search
   returns bill rows (year, account, bill no, owner, asset description, "Taxes Owed $"). First page
   sample 2026-12-04: 2026 bills, e.g. "SMITH FRANK JR ... 2885 CHURCH RD $0.00". The tax list
   mixes real property, vehicles and business personal property.
 - Caveats from enrichment_ustaxdata_tax_search.py: parcel search is rejected (name search only);
   taxbill.cfm detail has shown "Connection Timeout" pages (HTTP 200, not a bill).
Outcome: buildable-not-built as a per-owner name lookup (same vendor/shape as the
ustaxdata modules already in the repo). There is no enumerable delinquent list, so it needs a name
loop over board rows. Not built this pass.

## Greene NC (atty_tax_verified_confirmed, beds_baths, sqft, multi_year_delinquent_tax, rollback_exposure, tax_aging_surfaced, two_year_delinquent) - greenecounty.munisselfservice.com
Live: 200 but every page redirects to /common/Upgrade.aspx ("Upgrade Browser"), a Tyler Munis
self-service page that needs JS/cookies. /citizens/RealEstate/Default.aspx loads
google.com/recaptcha/api.js. Other Munis tenants (Nash, Sampson) are wired in the repo, but
this one carries reCAPTCHA on the page.
Outcome: walled, needs human, CAPTCHA/WAF -- do not attempt. (I did not test whether the
reCAPTCHA gates search; I stopped on seeing it.)

## Brunswick NC (liens) - brunswick-live.inttek.net
Live: 200, "Brunswick County, NC Register of Deeds". The login page says "Login and password no
longer required", but the entry form contains an image CAPTCHA (captcha_response field).
Outcome: walled, needs human, CAPTCHA/WAF -- do not attempt.

## Yancey NC (multi_year_delinquent_tax, two_year_delinquent) - yancey.ias-clt.com
Live: /parcel.list.php answers 200 (assessor database, owner/street/parcel search). Python urllib
fails TLS verification (missing intermediate cert); curl works. enrichment_yancey_cama.py
(verified 2026-11-29) says there is no delinquent/balance/bill field on the detail page.
Outcome: dead for tax columns (assessor data only). CAMA already built.

## Watauga NC (rollback_exposure, tax_aging_surfaced) - wataugacounty.org
Live: /App_Pages/Dept/Tax/searchbills.aspx is an ASP.NET WebForms bill search (fields txtName,
txtLocation, txtStreet, txtParcel, txtAcct, txtBill, txtYear, btnSearch; VIEWSTATE/EVENTVALIDATION).
The page gave no reCAPTCHA marker. enrichment_watauga_tax_search.py already reads it.
Outcome: already built. Nothing new.

## Davie NC (tax_aging_surfaced) - maps.daviecountync.gov
Live: root returns 403, but /itsnet/TaxBill.aspx returns 200. enrichment_davie_tax_search.py
(live-verified 2026-12-03 per its docstring) notes no CAPTCHA/login/EVENTVALIDATION.
Outcome: already built. Nothing new.

## SC Chester, Aiken, Hampton (atty_tax_verified_confirmed, tax_aging_surfaced) - chestercountysctax.com / aikencountysctax.com / hamptoncountytax.org
Live: all three return a 4-8 KB JS shell (Catalis SPA, loads recaptcha/api.js). Data comes from
POST https://d1ebsyxxbc7tep.cloudfront.net/data/<GUID>/Records. Tested 2026-12-04 with Origin
and Referer set: HTTP 403 from CloudFront for all three counties (GET and POST). The repo's own
sc_catalis_delinquent_roll.py already records this as a project-wide CloudFront WAF wall.
Outcome: walled, needs human, CAPTCHA/WAF -- do not attempt. The scraper already exists and is
inert until the wall clears.

## SC McCormick (lt_tax_lien) - mccormicktreasurer.qpaybill.com
Live: /Taxes/TaxesDefaultType4.aspx returns 200 (qPayBill "Online Tax Payment Center", 21 KB,
no CAPTCHA marker). Not probed beyond the landing page; per-bill search needs an owner or
parcel query. Existing repo notes use qPayBill for Florence.
Outcome: live; buildable-not-built (4 rows affected, low value). Not built.

## SC vacant_lot parcel_cache layers
Union (services8.arcgis.com/7YUdLQ8pDBKU1XYI .../Parcels/FeatureServer/4): live, 118,059 features.
 The 100 fields include LAND_CODE, LAND_TYPE, FMV_LAND, FMV_IMPRV, STRUCTTYPE, YEARBLT. The repo's
 PARCEL_LAYERS["Union"] maps owner/value/sqft but not land use or improvement value.
 Outcome: buildable-not-built (map LAND_TYPE/FMV_IMPRV into parcel_cache; not done, needs
 sampled value domains first).
Chester (services8 .../7uCc8YS9s04rg0sr/.../Parcels_10_7_24/FeatureServer/0): live, 22,300 features.
 The only use-like field is "Buildings". Already in parcel_cache.
Hampton (services8 .../6eabNhFouHU5vuYk/.../Parcels_Published_view/FeatureServer/1): live, 14,871
 features. It has Class1..Class5 and Exempt_Class. Already in parcel_cache.
Calhoun (gis.aecomonline.net): the web page returns 200 but /arcgis/rest/services timed out
 (curl exit 28) again on 2026-12-04, matching earlier 2026-11-16 and 2026-11-29 notes. Outcome: dead (host down).
Marion (marionsc.wthgis.com): the viewer page loads (200, "Marion County, SC Map"). parcel_cache
 records it as a WTH "tgis" viewer with no REST layer. Outcome: dead for parcel_cache.

## Summary
 built this pass: 0. Commits: 0. Walled (CAPTCHA/WAF): Greene, Brunswick, Chester/Aiken/Hampton
 Catalis. Buildable-not-built: Alexander (name loop), McCormick, Union vacant_lot mapping.
 Dead or already built: everything else listed above.

# Section: NO SOURCE KNOWN (verbatim from part_no-source-known.md)

Method: plain HTTP GETs (urllib/curl, normal browser UA) only. No CAPTCHA solving, WAF bypass,
stealth or login. Probes made during runs 22/27/28 on 2026-12-04. Anything that returned a
403/verification page is recorded as a wall and not pursued.

In-scope rows (status NO SOURCE KNOWN, 33 row groups): NC atty_tax_verified_confirmed
(Stanly, Haywood, Currituck, Vance, Macon, Lenoir, Northampton, Martin); NC jail_booking;
NC jail_booking_new; NC multi_year_delinquent_tax (Stanly, Martin, Lenoir, Currituck,
Northampton); NC Wayne rollback_exposure; NC storm_damage; NC tax_aging_surfaced (Stanly,
Martin, Lenoir, Currituck, Northampton, Macon); NC two_year_delinquent (Stanly, Martin, Lenoir,
Northampton); SC Dorchester assessed_value; SC Marion atty_tax_verified_confirmed; SC
jail_booking; SC jail_booking_new; SC Marion multi_year_delinquent_tax; SC Aiken parcel_id;
SC Marion parcel_id; SC Hampton parcel_id; SC Marion rollback_exposure; SC storm_damage; SC
Marion tax_aging_surfaced; SC Marion two_year_delinquent.

## SC Marion: atty_tax_verified_confirmed, multi_year_delinquent_tax, tax_aging_surfaced, two_year_delinquent, rollback_exposure
Outcome: **built** (delinquent-tax columns). rollback_exposure: none found.

Sources tried:
- https://www.marionsc.org/departments/tax_collector/index.php (200). Link list has
  "Tax Sale Information", "FLC List 2022", "Third Week 2026 Tax Sale List", "Pg 2", "Pg 3".
- https://www.marionsc.org/real adv (1).txt (200, 35,233 bytes, 362 lines): header
  `PRINT-DATE: 11/01/2026 MARION COUNTY ADVERTISEMENT LIST FOR TAX YEAR-2025`, columns
  NAME / TAX-MAP-NUMBER / ACRES / LOTS / BLDG / TOTAL DUE. Sample row:
  `000062 ADAMS ERICA 104-01-00-043-000 lots=1 bldg=1 1,468.59`.
- https://www.marionsc.org/mh adv (3).txt (200, 15,110 bytes): unpaid mobile homes,
  e.g. `000144 ALFANCO MIRIAM EST& ERNEST EST 046-00-00-049-001 1,509.34 '73 & '71 MH 12X60`.
- Plain static files, no login, no CAPTCHA. Free and public, no existing scraper (grep of
  src/ found only an assessor FLC URL in sc_flc.py, not these lists).

Live build run: `MarionTaxSaleAdvertisement().fetch()` returned 505 listings
(real 362 minus header rows, mh the rest; earlier run 496 before fixing a regex that dropped
4 long-name rows with one space before the TMS; fixed and covered by a test). 0 rows without an
amount, parcel_id = dashed 13-digit TMS on every row, one dedupe key per row.
Code: src/foreclosure_scraper/scrapers/counties_sc/marion_tax_sale_advertisement.py,
registered dateless in main.DATELESS_OK_SOURCES, tests/test_marion_tax_sale_advertisement.py (7 tests).
Limits: owner + TMS + amount only, no situs address, no per-year history (one tax year, 2025),
so it supports multi_year/two_year only where the board already holds an older year for the
same TMS. The list is an advertisement, so it covers only parcels the county advertises.
rollback_exposure: nothing on these lists; no free rollback source found for Marion
(the tax collector page carries no rollback data).
Other Marion probes: marionsc.wthgis.com/ root (200, "Marion County, SC Map", proprietary
tgis viewer); marionsc.wthgis.com/tgis/ -> 403. Already documented in
docs/county_breadth_research_2026-09-21.md as having no REST endpoint.

## SC Marion parcel_id
Outcome: none found (new). marionsc.wthgis.com root loads but is the proprietary "tgis" JS
viewer, `/tgis/` returns 403. No ArcGIS REST. Marion's TMS values do now arrive on the board
via the tax-ad build above (parcel_id populated on 505 rows) which fills the column for
those rows.

## SC Hampton parcel_id
Outcome: new source verified (already wired, not new code).
URL: https://services8.arcgis.com/6eabNhFouHU5vuYk/arcgis/rest/services/Parcels_Published_view/FeatureServer/1/query
Query: `where=1=1&outFields=*&resultRecordCount=1&f=json` returned a real parcel
(Map_Number `009-00-00-001.`, Name1 `GROTON LAND COMPANY, INC`, Tot_Market_Appr 4,229,310);
`returnCountOnly=true` -> 14,871. Open, no token. This is the layer already registered in
parcel_cache.PARCEL_LAYERS["Hampton"], so the gap is not a missing source but zero Hampton
board rows to resolve (per the code comment). The bare `services8.arcgis.com/` root returns
400 Invalid URL, which is the reason earlier probes looked dead.

## SC Aiken parcel_id
Outcome: new source verified (already wired, not new code).
URL: https://gis.cityofaikensc.gov/arcgis/rest/services/PublicGIS/MapServer/13/query
Query: `where=1=1&outFields=*&resultRecordCount=2&f=json` returned OwnerName `FRED WILLIAMS`,
PARC_NO `00 161 1 06 006`, LandValue 34300, TotalMarketValue 39710;
`returnCountOnly=true` -> {"count":103424}. Services root
`/arcgis/rest/services?f=json` is ArcGIS 11.4 and open. Already in parcel_cache.PARCEL_LAYERS["Aiken"]
(PARCEL_ASR dashed TMS + PARC_NO). Nothing new to build; remaining gap is board rows lacking a
matched address, not a source.

## SC Dorchester assessed_value
Outcome: none found. gisportal.dorchestercounty.net: connection timed out again (urllib, 25 s,
and curl HTTP 000 earlier). maps.dorchestercounty.net/arcgis/rest/services/Parcel_PUBLIC/FeatureServer/0 -> 404 on the
guessed path (the repo notes the real path exists but its 40-field schema has no value field).
No free assessed-value layer found.

## NC Haywood: atty_tax_verified_confirmed
Outcome: walled-needs human CAPTCHA-WAF (do not attempt) for the tax search; none found otherwise.
https://taxes.haywoodcountync.gov/ -> 703-byte IIS placeholder. County page
https://www.haywoodcountync.gov/274/Tax-Collections (200) sends payers to
https://secure.webtaxpay.com/index.php?site=full&county=haywood&state=NC which returns a
"Verification Required" interstitial (1,590 bytes). No delinquent list link on the page.

## NC Stanly, Northampton, Martin (atty_tax, multi_year, tax_aging, two_year)
Outcome: walled-needs human CAPTCHA-WAF -- do not attempt.
stanlytax.com serves a "Loading..." Angular shell (4,468 bytes); northamptonnctax.com (5,750) and
tax.martincountyncgov.com (5,687) are the Catalis/Avalon shells; the home page loads Google
reCAPTCHA and data sits behind avalon.sturgiswebservices.com, which returned 403 to a bare GET.

## NC Lenoir (atty_tax, multi_year, tax_aging, two_year)
Outcome: none found. lenoircountytaxes.com -> 403 (CloudFront). Not pursued.

## NC Currituck (atty_tax, multi_year, tax_aging)
Outcome: none found. https://currituckcountync.gov/tax/ (200, 177 KB) has no delinquent
list, search or tax-sale link (link grep for delinq/lien/tax-sale/advertis: only a marriage
certificate vendor link).

## NC Macon (atty_tax, tax_aging)
Outcome: none found. https://www.maconnc.org/294/Tax-Department (200) has no delinquent
list link; /departments/tax_collector/ is 404.

## NC Vance (atty_tax)
Outcome: none found. ustaxdata.com/nc/vance/ -> 404 (root loads but no Vance path found).

## NC Wayne rollback_exposure
Outcome: none found. www.ccpaymentservice.com (200) is a payment-vendor landing page
(Voice Data Solutions) with no data; waynegov.com/165/Tax-Administration -> 404.

## jail_booking / jail_booking_new (NC 47 counties, SC 17 counties)
Outcome: none found (new). Re-probed Marion SC: detention center page
https://www.marionsc.org/departments/detention_center/index.php (200) links only services
(commissary, phone, mail, visitation, tablet), no roster. Robeson sheriff host: DNS fail.
Rockingham NC, Onslow NC, Orangeburg SC: 403. jail_bookings.py's own header records four
prior rounds (8, 12, 13, 15) of the same dry result and a vendor-domain sweep of 1,620 guesses
with 0 hits; I found nothing to overturn that. Not walled-by-CAPTCHA, simply no published roster found.

## storm_damage (NC 32 counties, SC 27 counties)
Outcome: none found. NOAA NCEI Storm Events CSV index
https://www.ncei.noaa.gov/pub/data/swdi/stormevents/csvfiles/ (200) and the OpenFEMA
DisasterDeclarationsSummaries API (200, JSON) are live and free, but both are
event/county level, not per-parcel damage; they cannot populate a parcel column. No free
per-parcel damage assessment source found.

## Coverage
All 33 in-scope row groups have an entry above (Marion rows grouped; Stanly/Northampton/Martin
grouped; NC/SC jail and storm grouped). Built: 1 (Marion tax-sale advertisement). Existing
sources re-verified live: Aiken, Hampton parcel layers.

# Row cross-check (526 batch rows)

Rows in batch file after expansion: 526. Unique (status, county, column): 526.
Duplicate rows: none.
Missing rows (in batch, absent from this document's per-row manifest): none (manifest below is generated from the batch file).

EVIDENCE CAVEAT: 224 rows have both county and column named in their part file. 302 rows are covered only at class level (the part file addresses the column or vendor generically, not that county by name):
- built-not-verified / atty_heir_candidates: 4 rows (county not named; see class-level text in that part)
- built-not-verified / atty_probate_case: 14 rows (county not named; see class-level text in that part)
- built-not-verified / comps: 66 rows (county not named; see class-level text in that part)
- built-not-verified / comps_tight: 26 rows (county not named; see class-level text in that part)
- built-not-verified / jail_booking: 6 rows (county not named; see class-level text in that part)
- built-not-verified / jail_booking_new: 15 rows (county not named; see class-level text in that part)
- built-not-verified / lt_bankruptcy: 3 rows (county not named; see class-level text in that part)
- built-not-verified / lt_estate_lead: 1 rows (county not named; see class-level text in that part)
- built-not-verified / lt_foreclosure_sale: 3 rows (county not named; see class-level text in that part)
- built-not-verified / lt_lis_pendens: 4 rows (county not named; see class-level text in that part)
- built-not-verified / lt_probate_notice: 12 rows (county not named; see class-level text in that part)
- built-not-verified / lt_tax_sale: 1 rows (county not named; see class-level text in that part)
- built-not-verified / probate: 1 rows (county not named; see class-level text in that part)
- no-source-known / jail_booking: 49 rows (county not named; see class-level text in that part)
- no-source-known / jail_booking_new: 46 rows (county not named; see class-level text in that part)
- no-source-known / storm_damage: 51 rows (county not named; see class-level text in that part)

These rows are NOT individually verified. Notably comps/comps_tight (no free per-sale price outside Buncombe), jail_booking(_new) vendor mix, storm_damage (NOAA index, none found) and several probate/lis_pendens counties.

## Per-row manifest (status | state | county | column | named in part file)

built-not-verified | Guilford | code_enforcement | yes
built-not-verified | Alamance | comps | yes
built-not-verified | Alexander | comps | yes
built-not-verified | Anson | comps | class-level
built-not-verified | Ashe | comps | class-level
built-not-verified | Avery | comps | class-level
built-not-verified | Beaufort | comps | yes
built-not-verified | Bertie | comps | class-level
built-not-verified | Bladen | comps | class-level
built-not-verified | Brunswick | comps | class-level
built-not-verified | Cabarrus | comps | class-level
built-not-verified | Caldwell | comps | class-level
built-not-verified | Carteret | comps | class-level
built-not-verified | Catawba | comps | class-level
built-not-verified | Chatham | comps | class-level
built-not-verified | Cherokee | comps | yes
built-not-verified | Chowan | comps | yes
built-not-verified | Clay | comps | class-level
built-not-verified | Cleveland | comps | class-level
built-not-verified | Craven | comps | class-level
built-not-verified | Cumberland | comps | class-level
built-not-verified | Currituck | comps | yes
built-not-verified | Dare | comps | class-level
built-not-verified | Davidson | comps | class-level
built-not-verified | Duplin | comps | class-level
built-not-verified | Durham | comps | class-level
built-not-verified | Edgecombe | comps | yes
built-not-verified | Forsyth | comps | class-level
built-not-verified | Franklin | comps | class-level
built-not-verified | Gates | comps | yes
built-not-verified | Graham | comps | class-level
built-not-verified | Granville | comps | class-level
built-not-verified | Greene | comps | class-level
built-not-verified | Guilford | comps | yes
built-not-verified | Halifax | comps | class-level
built-not-verified | Harnett | comps | class-level
built-not-verified | Haywood | comps | class-level
built-not-verified | Hertford | comps | class-level
built-not-verified | Hyde | comps | class-level
built-not-verified | Iredell | comps | class-level
built-not-verified | Jackson | comps | class-level
built-not-verified | Johnston | comps | yes
built-not-verified | Lee | comps | class-level
built-not-verified | Lenoir | comps | yes
built-not-verified | Macon | comps | class-level
built-not-verified | Madison | comps | class-level
built-not-verified | Mitchell | comps | class-level
built-not-verified | Montgomery | comps | class-level
built-not-verified | Moore | comps | class-level
built-not-verified | Nash | comps | class-level
built-not-verified | Northampton | comps | yes
built-not-verified | Onslow | comps | class-level
built-not-verified | Orange | comps | yes
built-not-verified | Pender | comps | class-level
built-not-verified | Perquimans | comps | yes
built-not-verified | Person | comps | class-level
built-not-verified | Pitt | comps | class-level
built-not-verified | Polk | comps | yes
built-not-verified | Randolph | comps | class-level
built-not-verified | Richmond | comps | yes
built-not-verified | Robeson | comps | class-level
built-not-verified | Rockingham | comps | class-level
built-not-verified | Rowan | comps | yes
built-not-verified | Scotland | comps | class-level
built-not-verified | Stanly | comps | class-level
built-not-verified | Stokes | comps | class-level
built-not-verified | Swain | comps | yes
built-not-verified | Transylvania | comps | yes
built-not-verified | Union | comps | class-level
built-not-verified | Vance | comps | yes
built-not-verified | Warren | comps | class-level
built-not-verified | Washington | comps | class-level
built-not-verified | Watauga | comps | yes
built-not-verified | Wayne | comps | class-level
built-not-verified | Wilson | comps | class-level
built-not-verified | Yadkin | comps | class-level
built-not-verified | Yancey | comps | class-level
built-not-verified | Brunswick | comps_tight | class-level
built-not-verified | Burke | comps_tight | class-level
built-not-verified | Cabarrus | comps_tight | class-level
built-not-verified | Carteret | comps_tight | class-level
built-not-verified | Catawba | comps_tight | class-level
built-not-verified | Cleveland | comps_tight | class-level
built-not-verified | Craven | comps_tight | class-level
built-not-verified | Cumberland | comps_tight | class-level
built-not-verified | Currituck | comps_tight | yes
built-not-verified | Dare | comps_tight | class-level
built-not-verified | Durham | comps_tight | class-level
built-not-verified | Forsyth | comps_tight | class-level
built-not-verified | Granville | comps_tight | class-level
built-not-verified | Guilford | comps_tight | yes
built-not-verified | Iredell | comps_tight | class-level
built-not-verified | Jackson | comps_tight | class-level
built-not-verified | Johnston | comps_tight | yes
built-not-verified | Madison | comps_tight | class-level
built-not-verified | McDowell | comps_tight | class-level
built-not-verified | Mitchell | comps_tight | class-level
built-not-verified | Onslow | comps_tight | class-level
built-not-verified | Pender | comps_tight | class-level
built-not-verified | Pitt | comps_tight | class-level
built-not-verified | Polk | comps_tight | yes
built-not-verified | Transylvania | comps_tight | yes
built-not-verified | Swain | heir_estate | yes
built-not-verified | Lenoir | heir_estate | yes
built-not-verified | Alexander | jail_booking | yes
built-not-verified | Edgecombe | jail_booking | yes
built-not-verified | Greene | jail_booking | class-level
built-not-verified | Johnston | jail_booking | yes
built-not-verified | Polk | jail_booking | yes
built-not-verified | Sampson | jail_booking | class-level
built-not-verified | Scotland | jail_booking | class-level
built-not-verified | Surry | jail_booking | class-level
built-not-verified | Transylvania | jail_booking | yes
built-not-verified | Yancey | jail_booking | class-level
built-not-verified | Alamance | jail_booking_new | yes
built-not-verified | Beaufort | jail_booking_new | yes
built-not-verified | Brunswick | jail_booking_new | class-level
built-not-verified | Buncombe | jail_booking_new | yes
built-not-verified | Cabarrus | jail_booking_new | class-level
built-not-verified | Caswell | jail_booking_new | class-level
built-not-verified | Cumberland | jail_booking_new | class-level
built-not-verified | Davidson | jail_booking_new | class-level
built-not-verified | Duplin | jail_booking_new | class-level
built-not-verified | Forsyth | jail_booking_new | class-level
built-not-verified | Gaston | jail_booking_new | yes
built-not-verified | Harnett | jail_booking_new | class-level
built-not-verified | Henderson | jail_booking_new | yes
built-not-verified | Hoke | jail_booking_new | class-level
built-not-verified | Iredell | jail_booking_new | class-level
built-not-verified | Lincoln | jail_booking_new | yes
built-not-verified | Madison | jail_booking_new | class-level
built-not-verified | Mecklenburg | jail_booking_new | yes
built-not-verified | New Hanover | jail_booking_new | yes
built-not-verified | Orange | jail_booking_new | yes
built-not-verified | Pitt | jail_booking_new | class-level
built-not-verified | Polk | jail_booking_new | yes
built-not-verified | Rowan | jail_booking_new | yes
built-not-verified | Rutherford | jail_booking_new | yes
built-not-verified | Wake | jail_booking_new | yes
built-not-verified | McDowell | lt_bankruptcy | class-level
built-not-verified | Mitchell | lt_bankruptcy | class-level
built-not-verified | Transylvania | lt_bankruptcy | class-level
built-not-verified | UNKNOWN | lt_divorce_notice | yes
built-not-verified | UNKNOWN | lt_lis_pendens | yes
built-not-verified | Alexander | lt_lis_pendens | yes
built-not-verified | Currituck | lt_lis_pendens | yes
built-not-verified | Lee | lt_lis_pendens | class-level
built-not-verified | Nash | lt_lis_pendens | class-level
built-not-verified | Orange | lt_lis_pendens | yes
built-not-verified | Richmond | lt_lis_pendens | yes
built-not-verified | Rockingham | lt_lis_pendens | class-level
built-not-verified | Warren | lt_lis_pendens | class-level
built-not-verified | Gates | lt_tax_lien | yes
built-not-verified | Tyrrell | lt_tax_lien | yes
built-not-verified | UNKNOWN | lt_tax_lien | yes
built-not-verified | Richmond | lt_tax_sale | yes
built-not-verified | Durham | lt_tax_sale | class-level
built-not-verified | Northampton | lt_tax_sale | yes
built-not-verified | Gates | tax_aging_surfaced | yes
built-not-verified | Gates | two_year_delinquent | yes
built-not-verified | Gaston | vacant | yes
built-not-verified | Lincoln | vacant | yes
built-not-verified | Cherokee | atty_heir_candidates | class-level
built-not-verified | Abbeville | atty_heir_candidates | class-level
built-not-verified | Edgefield | atty_heir_candidates | class-level
built-not-verified | Newberry | atty_heir_candidates | class-level
built-not-verified | Cherokee | atty_probate_case | class-level
built-not-verified | Beaufort | atty_probate_case | class-level
built-not-verified | Sumter | atty_probate_case | class-level
built-not-verified | Marlboro | atty_probate_case | class-level
built-not-verified | Marion | atty_probate_case | class-level
built-not-verified | Jasper | atty_probate_case | class-level
built-not-verified | McCormick | atty_probate_case | class-level
built-not-verified | Darlington | atty_probate_case | class-level
built-not-verified | Florence | atty_probate_case | class-level
built-not-verified | Hampton | atty_probate_case | class-level
built-not-verified | Aiken | atty_probate_case | class-level
built-not-verified | Georgetown | atty_probate_case | class-level
built-not-verified | Oconee | atty_probate_case | class-level
built-not-verified | Richland | atty_probate_case | class-level
built-not-verified | Aiken | comps | yes
built-not-verified | Allendale | comps | class-level
built-not-verified | Barnwell | comps | class-level
built-not-verified | Beaufort | comps | yes
built-not-verified | Calhoun | comps | class-level
built-not-verified | Charleston | comps | yes
built-not-verified | Chesterfield | comps | yes
built-not-verified | Clarendon | comps | yes
built-not-verified | Colleton | comps | class-level
built-not-verified | Darlington | comps | yes
built-not-verified | Dillon | comps | class-level
built-not-verified | Dorchester | comps | yes
built-not-verified | Edgefield | comps | yes
built-not-verified | Florence | comps | yes
built-not-verified | Georgetown | comps | yes
built-not-verified | Greenwood | comps | yes
built-not-verified | Hampton | comps | yes
built-not-verified | Horry | comps | class-level
built-not-verified | Jasper | comps | yes
built-not-verified | Lancaster | comps | class-level
built-not-verified | Lee | comps | class-level
built-not-verified | Lexington | comps | class-level
built-not-verified | Marion | comps | yes
built-not-verified | Marlboro | comps | yes
built-not-verified | McCormick | comps | yes
built-not-verified | Newberry | comps | yes
built-not-verified | Orangeburg | comps | yes
built-not-verified | Richland | comps | class-level
built-not-verified | Saluda | comps | class-level
built-not-verified | Sumter | comps | yes
built-not-verified | York | comps | yes
built-not-verified | Allendale | comps_tight | class-level
built-not-verified | Anderson | comps_tight | yes
built-not-verified | Beaufort | comps_tight | yes
built-not-verified | Charleston | comps_tight | yes
built-not-verified | Cherokee | comps_tight | yes
built-not-verified | Colleton | comps_tight | class-level
built-not-verified | Dillon | comps_tight | class-level
built-not-verified | Florence | comps_tight | yes
built-not-verified | Georgetown | comps_tight | yes
built-not-verified | Greenville | comps_tight | yes
built-not-verified | Greenwood | comps_tight | yes
built-not-verified | Horry | comps_tight | class-level
built-not-verified | Lancaster | comps_tight | class-level
built-not-verified | Oconee | comps_tight | yes
built-not-verified | Pickens | comps_tight | yes
built-not-verified | Spartanburg | comps_tight | yes
built-not-verified | Union | comps_tight | class-level
built-not-verified | Aiken | jail_booking | yes
built-not-verified | Dorchester | jail_booking | yes
built-not-verified | Horry | jail_booking | class-level
built-not-verified | Allendale | jail_booking_new | class-level
built-not-verified | Anderson | jail_booking_new | yes
built-not-verified | Cherokee | jail_booking_new | yes
built-not-verified | Kershaw | jail_booking_new | class-level
built-not-verified | Lexington | jail_booking_new | class-level
built-not-verified | Newberry | jail_booking_new | yes
built-not-verified | Oconee | jail_booking_new | yes
built-not-verified | Spartanburg | jail_booking_new | yes
built-not-verified | UNKNOWN | lt_estate_lead | class-level
built-not-verified | Beaufort | lt_foreclosure_sale | class-level
built-not-verified | Georgetown | lt_foreclosure_sale | class-level
built-not-verified | UNKNOWN | lt_foreclosure_sale | class-level
built-not-verified | Marlboro | lt_probate_notice | class-level
built-not-verified | Marion | lt_probate_notice | class-level
built-not-verified | Orangeburg | lt_probate_notice | class-level
built-not-verified | Williamsburg | lt_probate_notice | class-level
built-not-verified | Jasper | lt_probate_notice | class-level
built-not-verified | McCormick | lt_probate_notice | class-level
built-not-verified | Darlington | lt_probate_notice | class-level
built-not-verified | Florence | lt_probate_notice | class-level
built-not-verified | Edgefield | lt_probate_notice | class-level
built-not-verified | Hampton | lt_probate_notice | class-level
built-not-verified | Abbeville | lt_probate_notice | class-level
built-not-verified | Clarendon | lt_probate_notice | class-level
built-not-verified | Beaufort | lt_tax_sale | yes
built-not-verified | Aiken | lt_tax_sale | yes
built-not-verified | Greenwood | lt_tax_sale | yes
built-not-verified | UNKNOWN | lt_tax_sale | yes
built-not-verified | Marion | lt_tax_sale | yes
built-not-verified | Sumter | probate | yes
built-not-verified | Pickens | probate | yes
built-not-verified | Charleston | probate | yes
built-not-verified | York | probate | yes
built-not-verified | Aiken | probate | yes
built-not-verified | Beaufort | probate | yes
built-not-verified | Cherokee | probate | yes
built-not-verified | Dorchester | probate | yes
built-not-verified | Oconee | probate | yes
built-not-verified | Richland | probate | class-level
no-source-known | Stanly | atty_tax_verified_confirmed | yes
no-source-known | Haywood | atty_tax_verified_confirmed | yes
no-source-known | Currituck | atty_tax_verified_confirmed | yes
no-source-known | Vance | atty_tax_verified_confirmed | yes
no-source-known | Macon | atty_tax_verified_confirmed | yes
no-source-known | Lenoir | atty_tax_verified_confirmed | yes
no-source-known | Northampton | atty_tax_verified_confirmed | yes
no-source-known | Martin | atty_tax_verified_confirmed | yes
no-source-known | Alleghany | jail_booking | class-level
no-source-known | Ashe | jail_booking | yes
no-source-known | Avery | jail_booking | class-level
no-source-known | Bertie | jail_booking | class-level
no-source-known | Bladen | jail_booking | class-level
no-source-known | Caldwell | jail_booking | class-level
no-source-known | Camden | jail_booking | class-level
no-source-known | Caswell | jail_booking | class-level
no-source-known | Chatham | jail_booking | class-level
no-source-known | Chowan | jail_booking | class-level
no-source-known | Clay | jail_booking | class-level
no-source-known | Columbus | jail_booking | class-level
no-source-known | Currituck | jail_booking | yes
no-source-known | Dare | jail_booking | class-level
no-source-known | Franklin | jail_booking | class-level
no-source-known | Gates | jail_booking | class-level
no-source-known | Graham | jail_booking | class-level
no-source-known | Granville | jail_booking | class-level
no-source-known | Halifax | jail_booking | class-level
no-source-known | Haywood | jail_booking | yes
no-source-known | Hertford | jail_booking | class-level
no-source-known | Hyde | jail_booking | class-level
no-source-known | Jackson | jail_booking | class-level
no-source-known | Jones | jail_booking | class-level
no-source-known | Lenoir | jail_booking | yes
no-source-known | Macon | jail_booking | yes
no-source-known | Madison | jail_booking | class-level
no-source-known | McDowell | jail_booking | class-level
no-source-known | Mitchell | jail_booking | class-level
no-source-known | Montgomery | jail_booking | class-level
no-source-known | Northampton | jail_booking | yes
no-source-known | Onslow | jail_booking | yes
no-source-known | Pamlico | jail_booking | class-level
no-source-known | Person | jail_booking | class-level
no-source-known | Richmond | jail_booking | class-level
no-source-known | Robeson | jail_booking | yes
no-source-known | Rockingham | jail_booking | yes
no-source-known | Swain | jail_booking | class-level
no-source-known | Tyrrell | jail_booking | class-level
no-source-known | Vance | jail_booking | yes
no-source-known | Warren | jail_booking | class-level
no-source-known | Washington | jail_booking | class-level
no-source-known | Watauga | jail_booking | class-level
no-source-known | Wayne | jail_booking | yes
no-source-known | Wilkes | jail_booking | class-level
no-source-known | Wilson | jail_booking | class-level
no-source-known | Yadkin | jail_booking | class-level
no-source-known | Alleghany | jail_booking_new | class-level
no-source-known | Ashe | jail_booking_new | yes
no-source-known | Avery | jail_booking_new | class-level
no-source-known | Bertie | jail_booking_new | class-level
no-source-known | Bladen | jail_booking_new | class-level
no-source-known | Caldwell | jail_booking_new | class-level
no-source-known | Camden | jail_booking_new | class-level
no-source-known | Chatham | jail_booking_new | class-level
no-source-known | Chowan | jail_booking_new | class-level
no-source-known | Clay | jail_booking_new | class-level
no-source-known | Columbus | jail_booking_new | class-level
no-source-known | Currituck | jail_booking_new | yes
no-source-known | Dare | jail_booking_new | class-level
no-source-known | Franklin | jail_booking_new | class-level
no-source-known | Gates | jail_booking_new | class-level
no-source-known | Graham | jail_booking_new | class-level
no-source-known | Granville | jail_booking_new | class-level
no-source-known | Halifax | jail_booking_new | class-level
no-source-known | Haywood | jail_booking_new | yes
no-source-known | Hertford | jail_booking_new | class-level
no-source-known | Hyde | jail_booking_new | class-level
no-source-known | Jackson | jail_booking_new | class-level
no-source-known | Jones | jail_booking_new | class-level
no-source-known | Lenoir | jail_booking_new | yes
no-source-known | Macon | jail_booking_new | yes
no-source-known | McDowell | jail_booking_new | class-level
no-source-known | Mitchell | jail_booking_new | class-level
no-source-known | Montgomery | jail_booking_new | class-level
no-source-known | Northampton | jail_booking_new | yes
no-source-known | Onslow | jail_booking_new | yes
no-source-known | Pamlico | jail_booking_new | class-level
no-source-known | Person | jail_booking_new | class-level
no-source-known | Richmond | jail_booking_new | class-level
no-source-known | Robeson | jail_booking_new | yes
no-source-known | Rockingham | jail_booking_new | yes
no-source-known | Swain | jail_booking_new | class-level
no-source-known | Tyrrell | jail_booking_new | class-level
no-source-known | Vance | jail_booking_new | yes
no-source-known | Warren | jail_booking_new | class-level
no-source-known | Washington | jail_booking_new | class-level
no-source-known | Watauga | jail_booking_new | class-level
no-source-known | Wayne | jail_booking_new | yes
no-source-known | Wilkes | jail_booking_new | class-level
no-source-known | Wilson | jail_booking_new | class-level
no-source-known | Yadkin | jail_booking_new | class-level
no-source-known | Stanly | multi_year_delinquent_tax | yes
no-source-known | Martin | multi_year_delinquent_tax | yes
no-source-known | Lenoir | multi_year_delinquent_tax | yes
no-source-known | Currituck | multi_year_delinquent_tax | yes
no-source-known | Northampton | multi_year_delinquent_tax | yes
no-source-known | Wayne | rollback_exposure | yes
no-source-known | Alexander | storm_damage | class-level
no-source-known | Alleghany | storm_damage | class-level
no-source-known | Ashe | storm_damage | yes
no-source-known | Avery | storm_damage | class-level
no-source-known | Burke | storm_damage | class-level
no-source-known | Caldwell | storm_damage | class-level
no-source-known | Catawba | storm_damage | class-level
no-source-known | Cherokee | storm_damage | class-level
no-source-known | Clay | storm_damage | class-level
no-source-known | Cleveland | storm_damage | class-level
no-source-known | Graham | storm_damage | class-level
no-source-known | Haywood | storm_damage | yes
no-source-known | Henderson | storm_damage | class-level
no-source-known | Iredell | storm_damage | class-level
no-source-known | Jackson | storm_damage | class-level
no-source-known | Lee | storm_damage | class-level
no-source-known | Macon | storm_damage | yes
no-source-known | Madison | storm_damage | class-level
no-source-known | McDowell | storm_damage | class-level
no-source-known | Mitchell | storm_damage | class-level
no-source-known | Nash | storm_damage | class-level
no-source-known | Polk | storm_damage | class-level
no-source-known | Rowan | storm_damage | class-level
no-source-known | Rutherford | storm_damage | class-level
no-source-known | Stanly | storm_damage | yes
no-source-known | Surry | storm_damage | class-level
no-source-known | Swain | storm_damage | class-level
no-source-known | Transylvania | storm_damage | class-level
no-source-known | Watauga | storm_damage | class-level
no-source-known | Wilkes | storm_damage | class-level
no-source-known | Yadkin | storm_damage | class-level
no-source-known | Yancey | storm_damage | class-level
no-source-known | Stanly | tax_aging_surfaced | yes
no-source-known | Martin | tax_aging_surfaced | yes
no-source-known | Lenoir | tax_aging_surfaced | yes
no-source-known | Currituck | tax_aging_surfaced | yes
no-source-known | Northampton | tax_aging_surfaced | yes
no-source-known | Macon | tax_aging_surfaced | yes
no-source-known | Stanly | two_year_delinquent | yes
no-source-known | Martin | two_year_delinquent | yes
no-source-known | Lenoir | two_year_delinquent | yes
no-source-known | Northampton | two_year_delinquent | yes
no-source-known | Dorchester | assessed_value | yes
no-source-known | Marion | atty_tax_verified_confirmed | yes
no-source-known | Abbeville | jail_booking | class-level
no-source-known | Allendale | jail_booking | class-level
no-source-known | Bamberg | jail_booking | class-level
no-source-known | Barnwell | jail_booking | class-level
no-source-known | Calhoun | jail_booking | class-level
no-source-known | Chester | jail_booking | yes
no-source-known | Clarendon | jail_booking | class-level
no-source-known | Dillon | jail_booking | class-level
no-source-known | Edgefield | jail_booking | class-level
no-source-known | Fairfield | jail_booking | class-level
no-source-known | Hampton | jail_booking | yes
no-source-known | Marion | jail_booking | yes
no-source-known | Marlboro | jail_booking | class-level
no-source-known | McCormick | jail_booking | class-level
no-source-known | Orangeburg | jail_booking | yes
no-source-known | Saluda | jail_booking | class-level
no-source-known | Williamsburg | jail_booking | class-level
no-source-known | Abbeville | jail_booking_new | class-level
no-source-known | Bamberg | jail_booking_new | class-level
no-source-known | Barnwell | jail_booking_new | class-level
no-source-known | Calhoun | jail_booking_new | class-level
no-source-known | Chester | jail_booking_new | yes
no-source-known | Clarendon | jail_booking_new | class-level
no-source-known | Dillon | jail_booking_new | class-level
no-source-known | Edgefield | jail_booking_new | class-level
no-source-known | Fairfield | jail_booking_new | class-level
no-source-known | Hampton | jail_booking_new | yes
no-source-known | Marion | jail_booking_new | yes
no-source-known | Marlboro | jail_booking_new | class-level
no-source-known | McCormick | jail_booking_new | class-level
no-source-known | Orangeburg | jail_booking_new | yes
no-source-known | Saluda | jail_booking_new | class-level
no-source-known | Williamsburg | jail_booking_new | class-level
no-source-known | Marion | multi_year_delinquent_tax | yes
no-source-known | Aiken | parcel_id | yes
no-source-known | Marion | parcel_id | yes
no-source-known | Hampton | parcel_id | yes
no-source-known | Marion | rollback_exposure | yes
no-source-known | Abbeville | storm_damage | class-level
no-source-known | Aiken | storm_damage | yes
no-source-known | Allendale | storm_damage | class-level
no-source-known | Anderson | storm_damage | class-level
no-source-known | Bamberg | storm_damage | class-level
no-source-known | Barnwell | storm_damage | class-level
no-source-known | Beaufort | storm_damage | class-level
no-source-known | Cherokee | storm_damage | class-level
no-source-known | Chester | storm_damage | yes
no-source-known | Edgefield | storm_damage | class-level
no-source-known | Fairfield | storm_damage | class-level
no-source-known | Greenville | storm_damage | class-level
no-source-known | Greenwood | storm_damage | class-level
no-source-known | Hampton | storm_damage | yes
no-source-known | Jasper | storm_damage | class-level
no-source-known | Kershaw | storm_damage | class-level
no-source-known | Laurens | storm_damage | class-level
no-source-known | Lexington | storm_damage | class-level
no-source-known | McCormick | storm_damage | class-level
no-source-known | Newberry | storm_damage | class-level
no-source-known | Oconee | storm_damage | class-level
no-source-known | Orangeburg | storm_damage | yes
no-source-known | Pickens | storm_damage | class-level
no-source-known | Richland | storm_damage | class-level
no-source-known | Saluda | storm_damage | class-level
no-source-known | Union | storm_damage | class-level
no-source-known | York | storm_damage | class-level
no-source-known | Marion | tax_aging_surfaced | yes
no-source-known | Marion | two_year_delinquent | yes
sourced-not-built | Johnston | atty_tax_verified_confirmed | yes
sourced-not-built | Person | atty_tax_verified_confirmed | yes
sourced-not-built | Alamance | atty_tax_verified_confirmed | yes
sourced-not-built | Craven | atty_tax_verified_confirmed | yes
sourced-not-built | Dare | atty_tax_verified_confirmed | yes
sourced-not-built | Montgomery | atty_tax_verified_confirmed | yes
sourced-not-built | Alexander | atty_tax_verified_confirmed | yes
sourced-not-built | Greene | atty_tax_verified_confirmed | yes
sourced-not-built | Greene | beds_baths | yes
sourced-not-built | Brunswick | liens | yes
sourced-not-built | Montgomery | multi_year_delinquent_tax | yes
sourced-not-built | Greene | multi_year_delinquent_tax | yes
sourced-not-built | Yancey | multi_year_delinquent_tax | yes
sourced-not-built | Alexander | multi_year_delinquent_tax | yes
sourced-not-built | Watauga | rollback_exposure | yes
sourced-not-built | Dare | rollback_exposure | yes
sourced-not-built | Greene | rollback_exposure | yes
sourced-not-built | Greene | sqft | yes
sourced-not-built | Surry | tax_aging_surfaced | yes
sourced-not-built | Watauga | tax_aging_surfaced | yes
sourced-not-built | Dare | tax_aging_surfaced | yes
sourced-not-built | Montgomery | tax_aging_surfaced | yes
sourced-not-built | Davie | tax_aging_surfaced | yes
sourced-not-built | Greene | tax_aging_surfaced | yes
sourced-not-built | Montgomery | two_year_delinquent | yes
sourced-not-built | Greene | two_year_delinquent | yes
sourced-not-built | Yancey | two_year_delinquent | yes
sourced-not-built | Chester | atty_tax_verified_confirmed | yes
sourced-not-built | Aiken | atty_tax_verified_confirmed | yes
sourced-not-built | Hampton | atty_tax_verified_confirmed | yes
sourced-not-built | McCormick | lt_tax_lien | yes
sourced-not-built | Aiken | tax_aging_surfaced | yes
sourced-not-built | Chester | tax_aging_surfaced | yes
sourced-not-built | Hampton | tax_aging_surfaced | yes
sourced-not-built | Union | vacant_lot | yes
sourced-not-built | Calhoun | vacant_lot | yes
sourced-not-built | Chester | vacant_lot | yes
sourced-not-built | Hampton | vacant_lot | yes
sourced-not-built | Marion | vacant_lot | yes
