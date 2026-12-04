# Round 3 findings, part: no-source-known (2026-12-04)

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
