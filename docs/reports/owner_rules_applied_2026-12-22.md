# Owner rules applied, 2026-12-22: tax 2+ years, prison/jail county, divorce after purchase

Rules read first: docs/DPA_LEAD_RULES.md 2.1, 2.8, Part 4, Part 6, Part 7 items 1, 2, 12, 14, and
its "Owner decisions, 2026-12-22" section. Source list: docs/reports/2026-12-22_tax_year_source_classification.md.
Code: commit 273fc3888 and the follow-up commit that carries this file.

## What was applied

| Rule | Where it lives | Applied |
|---|---|---|
| Tax lead needs 2 or more completed late years | tax_calendar.TAX_LEAD_MIN_COMPLETED_YEARS, distress_score.tax_years_standing, tax_ingest_guard.label_for, call_ready.tax_fact | Mac, VM3, VM1 |
| Bill not late yet: type tax_bill_not_due | scripts/tax_label_sync.py | Mac 261,312 rows, VM3 260,331, VM1 see below |
| One completed late year: type tax_one_year_late, no tax score | same | Mac 57,739 rows, VM3 57,763, VM1 see below |
| 5 or more years: same score as 2 to 4, caution on the row | distress_stack.tax_caution, tax_years_late | Mac 12,765 rows carry the caution |
| Prison or jail match needs the record's county | signal_freshness.incarceration_held_reason | all three; county lookups still running on VM3 |
| Divorce: after acquisition, within 5 years, never alone | distress_score._divorce_signal, _STORY_SIGNALS | all three |

The 2-year number is the owner's decision. How long NC and SC take from a late bill to
enforcement is not confirmed with counsel, and the code and the lead rules both say so.

## Tiers before and after

| Board | | unscored | COLD | WARM | HOT |
|---|---|---|---|---|---|
| Mac | before | 262,690 | 662,400 | 83,885 | 125 |
| Mac | after | 4 | 941,207 | 67,775 | 131 |
| VM3 | before | 261,458 | 641,432 | 82,225 | 129 |
| VM3 | after | 4 | 918,637 | 66,472 | 131 |
| VM1 | before | 262,770 | 646,485 | 80,854 | 124 |
| VM1 | after | VM1_AFTER |

Most of the growth in COLD is the roughly 261,000 rows that had never been scored (Greenville's
current-year bills, left out of the earlier pass while the owner's decision was open). They are
now typed tax_bill_not_due and score COLD.

WARM fell by 16,110 on the Mac. Counted by rule on the first applied run: one-year tax rows
2,298 (rows still typed as tax rows), prison or jail 737, divorce 118. About 13,200 more
WARM to COLD moves were not attributed by the counter; they are rows already retyped
tax_one_year_late (the counter keyed on a reason the retyped rows no longer carry) and rows
whose verdict list changed. I did not split those two.

HOT: 4 Mac rows that would fall to COLD are still held as HOT because a paid or refuted tax
verdict on them expired without a re-check (the open 90-day decision). 8 rows became HOT, all
Rutherford tax rows with 4 to 9 late years and a tax sale on file, previously unwritable
because they share a key; they carry the 5+ caution where it applies.

## Tax: rows per source (Mac, 464,098 property-tax rows)

Totals: not due 261,577; one year 64,221; 2 to 4 years 19,586; 5 or more 11,868;
unknown 106,846. "One year" is counted only for the 11 sources hand-confirmed to list every
unpaid year, and only when the one unpaid year is the newest completed levy. Everything else
with one year showing is "unknown" and keeps its state: about 70,000 rows from sources that
publish one levy at a time, plus single old unpaid years (a 2015 or 2021 bill alone), plus
confirmed sources that state a count without the years.

Not relabelled although the year count says so: 6,482 one-year and 265 not-due rows where the
county check found the tax paid or not owed, or a sale date is still ahead.

| source | not due | one year | 2 to 4 | 5 or more | unknown |
|---|---|---|---|---|---|
| counties_generic.arcgis_distress.greenville_unpaid_tax_parcels | 220,007 | 0 | 27 | 33 | 775 |
| counties_sc.greenwood_corebtpay_delinquent_tax | 39,862 | 146 | 325 | 57 | 366 |
| counties_sc.qpaybill_delinquent_roll | 32 | 27,948 | 4,170 | 3,750 | 3,146 |
| counties_nc.nc_ptscloud_delinquent_tax | 16 | 17,368 | 4,735 | 4,077 | 3,557 |
| counties_nc.nc_its_public_tax | 0 | 14,526 | 5,454 | 2,126 | 3,843 |
| counties_nc.mecklenburg_delinquent_tax | 0 | 0 | 578 | 110 | 20,098 |
| counties_nc.nc_tax_lien_ads | 0 | 0 | 87 | 29 | 12,567 |
| counties_nc.albemarle_observer_tax_lists | 0 | 0 | 158 | 83 | 9,672 |
| counties_nc.nc_county_pdf_delinquent_tax | 0 | 0 | 24 | 21 | 9,128 |
| counties_nc.rutherford_tax | 0 | 0 | 0 | 0 | 9,172 |
| counties_nc.cumberland_delinquent_tax | 0 | 0 | 0 | 0 | 3,630 |
| counties_nc.rutherford_wildfire_tax | 0 | 0 | 0 | 0 | 3,116 |
| counties_sc.horry_delinquent_xlsx | 0 | 0 | 18 | 0 | 2,958 |
| counties_nc.rowan_delinquent_tax | 0 | 1,722 | 787 | 169 | 0 |
| counties_nc.polk_tax | 974 | 0 | 1 | 0 | 1,643 |
| counties_sc.charleston_tax_sale_xlsx | 0 | 0 | 0 | 0 | 2,397 |
| counties_sc.berkeley_paystar_tax | 0 | 1,396 | 237 | 48 | 683 |
| counties_nc.iredell_delinquent_tax | 0 | 0 | 0 | 0 | 2,251 |
| counties_sc.florence_delinquent_tax | 184 | 0 | 1 | 1 | 1,642 |
| counties_sc.pickens_delinquent_parcels | 0 | 0 | 1,104 | 2 | 675 |
| counties_sc.charleston_delinquent_tax | 0 | 0 | 0 | 0 | 1,757 |
| counties_sc.spartanburg_delinquent_tax | 0 | 0 | 21 | 31 | 1,697 |
| counties_sc.greenville_delinquent_tax | 0 | 0 | 37 | 10 | 1,455 |
| counties_nc.nc_county_csv_delinquent_tax | 0 | 0 | 55 | 31 | 1,302 |
| counties_sc.dorchester_billtrax_delinquent_tax | 0 | 926 | 69 | 55 | 279 |
| counties.multi_year_delinquent_tax | 1 | 81 | 957 | 33 | 80 |
| counties_sc.greenville_tax_distress | 82 | 0 | 77 | 333 | 598 |
| counties_nc.guilford_tax_foreclosures | 0 | 0 | 0 | 1 | 955 |
| counties_sc.sc_dor_tax_lien | 0 | 0 | 0 | 0 | 910 |
| counties_sc.york_delinquent_tax | 0 | 0 | 75 | 28 | 750 |
| counties_generic.arcgis_distress.buncombe_unpaid_bills | 0 | 105 | 192 | 44 | 511 |
| counties_sc.dillon_delinquent_tax | 0 | 0 | 0 | 0 | 838 |
| counties_nc.buncombe_delinquent_tax | 0 | 1 | 5 | 1 | 821 |
| counties_sc.oconee_flc_assignment | 0 | 0 | 1 | 369 | 180 |
| counties_sc.cherokee_delinquent_tax | 0 | 0 | 18 | 1 | 511 |
| counties_nc.nc_mitchell_tax | 419 | 0 | 16 | 3 | 32 |
| counties_nc.transylvania_delinquent_tax | 0 | 0 | 71 | 54 | 321 |
| counties_sc.georgetown_civicengage | 0 | 0 | 0 | 0 | 353 |
| counties_nc.mecklenburg_tax_foreclosures | 0 | 0 | 74 | 231 | 30 |
| counties_nc.union_delinquent_tax | 0 | 0 | 81 | 60 | 149 |
| counties_sc.oconee_forfeited_land | 0 | 1 | 16 | 6 | 263 |
| counties_sc.sc_rod_walled | 0 | 0 | 0 | 0 | 242 |
| law_firms.kania | 0 | 0 | 17 | 8 | 186 |
| counties_nc.johnston_delinquent_tax_crosswalk | 0 | 0 | 40 | 7 | 131 |
| counties_generic.arcgis_distress.spartanburg_city_tax_sale | 0 | 0 | 6 | 3 | 150 |
| counties_sc.sc_public_notices | 0 | 0 | 0 | 1 | 156 |
| counties_generic.arcgis_distress.buncombe_unpaid_bills_2024 | 0 | 0 | 19 | 3 | 85 |
| law_firms.zacchaeus | 0 | 0 | 1 | 13 | 81 |
| public_notices.nc_notices_counties | 0 | 0 | 0 | 0 | 94 |
| national.nc_upset_bids | 0 | 0 | 9 | 7 | 74 |
| counties_sc.orangeburg_scrod | 0 | 0 | 0 | 0 | 76 |
| counties_sc.sc_flc | 0 | 0 | 0 | 0 | 73 |
| national.distressed | 0 | 1 | 0 | 0 | 64 |
| counties_sc.sc_catalis_delinquent_roll | 0 | 0 | 13 | 25 | 26 |
| counties_sc.terry_howe_flc | 0 | 0 | 1 | 1 | 52 |
| counties_sc.sc_rod_acclaim | 0 | 0 | 0 | 0 | 53 |
| national.bid4assets | 0 | 0 | 0 | 0 | 34 |
| counties_sc.horry_flc | 0 | 0 | 7 | 2 | 14 |
| counties_nc.buncombe_tax | 0 | 0 | 0 | 0 | 23 |
| counties_sc.beaufort_flc | 0 | 0 | 0 | 0 | 22 |
| counties_nc.edgecombe_tax_foreclosure | 0 | 0 | 0 | 0 | 22 |
| counties_nc.henderson_foreclosure_parcels | 0 | 0 | 0 | 0 | 13 |
| counties_nc.haywood_tax_foreclosures | 0 | 0 | 0 | 0 | 11 |
| counties_nc.nc_county_tax_foreclosure | 0 | 0 | 0 | 0 | 6 |
| counties_sc.spartanburg_flc | 0 | 0 | 2 | 1 | 2 |
| counties_nc.nc_coastal_tax_foreclosure | 0 | 0 | 0 | 0 | 5 |
| counties_nc.wake_tax_foreclosure | 0 | 0 | 0 | 0 | 5 |
| counties.column_legal_notices | 0 | 0 | 0 | 0 | 5 |
| counties_sc.richland_flc | 0 | 0 | 0 | 0 | 4 |
| counties_sc.pickens_tax_sale | 0 | 0 | 0 | 0 | 4 |
| counties_nc.cumberland_tax_foreclosure | 0 | 0 | 0 | 0 | 3 |
| counties_generic.arcgis_distress.transylvania_damage_assessment | 0 | 0 | 0 | 0 | 3 |
| counties_nc.nc_rod_logan | 0 | 0 | 0 | 0 | 3 |
| counties_nc.nc_cchs_us4_rod | 0 | 0 | 0 | 0 | 3 |
| counties_nc.swain_tax_foreclosures | 0 | 0 | 0 | 0 | 2 |
| counties_nc.rutherford_foreclosure | 0 | 0 | 0 | 0 | 2 |
| counties_nc.stokes_delinquent_tax | 0 | 0 | 0 | 0 | 2 |
| counties_sc.york_tax_sale_parcels | 0 | 0 | 0 | 0 | 1 |
| counties_nc.transylvania_vacant | 0 | 0 | 0 | 0 | 1 |
| counties_nc.cleveland_tax | 0 | 0 | 0 | 0 | 1 |
| counties_sc.oconee_tax_sale | 0 | 0 | 0 | 0 | 1 |

## Prison and jail

What the sources return (live, 2026-12-22):

| Source | County | Also returned |
|---|---|---|
| NC DAC | County Of Conviction, one per sentence, on the offender page (a second request) | middle name, birth date, age, inmate status, admission date |
| SC DOC | offense county, in the detail PDF's offense table (a second request); null in the search result | middle name, age |
| Federal BOP | none | middle name, age, facility |

The lookups now store county (newest sentence), counties (all), middle name, birth year, age
and inmate status. Middle name, birth year and age are stored and not used for scoring.

Until a row has a stored county its match is held. On the Mac 28,101 rows lost the signal this
way (3,492 of them were WARM; 737 of those fell to COLD). 727 rows still carry it: jail
bookings in the property's county or with a middle name that agrees.

scripts/incarceration_county_backfill.py is re-asking both state sites for the 15,465 stored
names (27,741 rows) on VM3, one request a second. In its first 20 names: 20 counties read, 3
rows in the property's or owner's county, 20 in another county. It writes only the new fields;
a scoring pass after it finishes will bring back the rows whose county agrees. The Mac and VM1
need those fields copied over or the same run.

Federal: nothing in the BOP record can stand in for a county. The only field that could
corroborate identity is the middle name, which is the test the jail lane already uses. That
would be a new rule for the owner; until then federal matches stay held.

## Divorce

Mac, 36,005 rows with a court divorce match: 34,545 already failed the name, own-case or
5-year tests. Of the 1,460 that pass them: 893 were filed after the owner acquired the
property and can count; 429 were filed before; 138 have no acquisition date and are held, not
guessed. 7,105 rows lost a divorce signal because the parcel has no tax or title story (most
are divorce-notice rows that were already COLD).

## Hand-reads before applying

- Tax, not due: 20 of 20 right (a 2026 account number or a 2026-only year list).
- Tax, one year: 18 of 20 right. 2 had a single unpaid bill from an old year (2015, 2021). The
  rule was tightened to leave those alone and re-run before applying.
- Prison or jail: 20 of 20 are name-only matches with no county, correctly held.
- Divorce: 24 read across the four reasons; dates on the rows agree with the reason given.

## Found while applying

- After the first apply 89,595 Greenville rows came out WARM. Once retyped, the guard no
  longer read them as tax rows, so their 2026 bill counted as a recorded debt. Fixed
  (tax_ingest_guard.verdict), a test added that fails on the old behaviour, and the pass re-run
  on every board. Final WARM figures above are after the fix.
- The Mac's free disk fell to 7.2 GB during the run and the pass stopped itself at its 8 GB
  floor; free space was back to 36 GB and then 136 GB within half an hour. My own files there
  total under 0.4 GB. Something else on that disk writes and removes tens of GB.
- Many PTS Cloud rows in different counties show the same balance, ,105.95. Not looked into.

## Undo

Every write has an undo file on its own machine (git-ignored, they hold row contents):
data/undo/tax_label_sync_*.jsonl (row id, old type, old mark) and
data/undo/score_board_streaming_*.jsonl (old score per key or row id).
