# Tax-year source classification (full-history vs. latest-year-only vs. unknown)

Owner rule, 2026-12-22: a tax lead needs 2+ COMPLETED delinquent years. A source that names only
one year per record can never support that rule -- its rows must read "years unknown," not "one
year." This file is the hand-checked answer for every source feeding 1,000+ tax-signal rows,
produced by code read plus a live/documented spot-check, cross-checked against
`distress_score.YEAR_ENUMERATING_SOURCES` and the fleet-audit session's own board-measured
candidate table. Canonical field/definition: `raw.tax_owed.years_delinquent` (+ siblings), read
everywhere through `enrichment_tax_owed.tax_year_status()`.

## FULL HISTORY (enumerates every unpaid year; the 2+ rule may apply)

| source | rows | known | 2+ | note |
|---|---|---|---|---|
| counties_sc.qpaybill_delinquent_roll | 39,046 | 37,655 | 7,920 | per parcel, every unpaid year |
| counties_nc.nc_ptscloud_delinquent_tax | 29,753 | 29,603 | 8,812 | multi-bill union by tax_year |
| counties_nc.nc_its_public_tax | 25,949 | 25,689 | 7,580 | queried per TaxYear, UnpaidBillsOnly |
| counties_nc.rowan_delinquent_tax | 2,678 | 2,678 | 956 | 35.7% at 2+ |
| counties_sc.greenwood_corebtpay_delinquent_tax | 40,756 | 40,756 | 382 | grouped by parcel prefix across tax-year suffix |
| counties_sc.pickens_delinquent_parcels | 1,781 | 1,132 | 1,106 | 97.7% at 2+ |
| counties.multi_year_delinquent_tax | 1,152 | 1,117 | 990 | 88.6% at 2+ |
| counties_sc.dorchester_billtrax_delinquent_tax | 1,329 | 1,081 | 124 | 11.5% at 2+ |
| counties_sc.berkeley_paystar_tax | 2,364 | 2,334 | 285 | 12.2% at 2+ |
| counties_sc.greenville_tax_distress | 1,090 | 860 | 410 | 47.7% at 2+ |
| counties_sc.greenville_delinquent_tax | 1,502 | 202 | 47 | 23.3% at 2+ |
| counties_sc.spartanburg_delinquent_tax | 1,749 | 260 | 52 | 20% at 2+ |
| counties_nc.nc_county_csv_delinquent_tax | 1,388 | 235 | 86 | 36.6% at 2+ |
| arcgis_distress.greenville_unpaid_tax_parcels | 220,842 | 161,108 | 60 | FULL HISTORY for its real delinquent subset; the single_year majority is the current, not-yet-due bill, already excluded by tax_ingest_guard, not a false "1 year" |
| counties_nc.polk_tax | 2,618 | 975→1,971 | 1 | fixed 2026-12-22 (commit 789b17b32) -- see below |

Adopted by fleet-audit (distress_score.YEAR_ENUMERATING_SOURCES), not independently re-confirmed
here: counties_sc.york (not listed above, below the 1,000-row cutoff at the time of this table).

## LATEST YEAR ONLY (one scalar year per record; a single stated year must stay "unknown")

| source | rows | note |
|---|---|---|
| counties_nc.mecklenburg_delinquent_tax | 20,098 | `tax_year = int(created[:4]) - 1`, one scalar per ad |
| counties_nc.nc_tax_lien_ads | 12,567 | always a single-tuple years list |
| counties_nc.albemarle_observer_tax_lists | 9,672 | 2.4% at 2+, behaves one-levy-at-a-time in practice despite code that *could* union |
| counties_nc.rutherford_tax | 9,143 | single regex-parsed scalar |
| counties_nc.nc_county_pdf_delinquent_tax | 8,647 | hardcoded single tax_year per county config/PDF |
| counties_nc.cumberland_delinquent_tax | 3,630 | labeled year_list but 0/3,630 ever show 2+ -- structurally always length-1 |
| counties_nc.iredell_delinquent_tax | 2,251 | same "year_list but always length 1" pattern, 0/2,251 at 2+ |
| counties_sc.charleston_tax_sale_xlsx | 2,396 | single scalar |
| counties_sc.charleston_delinquent_tax | 1,002 | single scalar |
| counties_sc.horry_delinquent_xlsx | 627 | adopted from fleet-audit, not independently code-read |
| counties_nc.rutherford_wildfire_tax | 84 | single scalar -- **SUPERSEDED, 2026-12-22 evening: stale, predates the same-day 944bd00be fix; see note below** |
| counties_sc.cherokee_delinquent_tax | 530 | below the 1,000-row cutoff. No year/balance field in its own code at all -- raw={sale_type, description, item_number} only. Its "known"/2+ rows on the board are a cross-reference artifact from an unrelated co-located source, not real Cherokee data. Excluded from YEAR_ENUMERATING_SOURCES correctly; fleet-audit confirmed it is being kept out. |

Total moving from "known, 1 year" to "years unknown": ~70,600 rows (the table above minus Polk,
which the 2026-12-22 fix moved the other direction).

**Note, 2026-12-22 evening:** the rutherford_wildfire_tax row above is stale -- it predates the
944bd00be fix, from the same day, that let `unpaid_levy_years()` see this source's own
`tax_years` block; the Mac board now shows real varying `tax_years_late` (2-9) and `tax_caution`
on 685/3,116 rows, so this source is really FULL HISTORY. It is held out of
`YEAR_ENUMERATING_SOURCES` for an unrelated reason (no live spot-check yet), not because of this
row's old framing.

## EXCLUDED (not property tax / not a year-count source)

national.nc_upset_bids, law_firms.kania, counties_nc.mecklenburg_tax_foreclosures,
oconee_flc_assignment, oconee_forfeited_land, arcgis_distress.spartanburg_city_tax_sale (event/sale
sources, no year field); counties_generic.liensnc, counties_sc.sc_dew_lien_registry,
counties_sc.sc_dor_tax_lien, counties_sc.sc_state_tax_lien, counties_nc.nc_ecourts_lis_pendens
(other-agency liens / court filings, never a property-tax levy year).

## UNKNOWN / not yet resolved

counties_sc.florence_delinquent_tax (1,828 rows, sample too thin at the time of this table --
being resolved as a follow-up).

## Polk fix (2026-12-22, commit 789b17b32)

polk_tax.py's search results name a `tax_year` per record under `raw.polk_tax_search`, which
`enrich_tax_owed()` never read (its own pass only fires on a positive balance match). Wired that
scalar into `tax_year_status()` the same way PTS Cloud's is, strictly after `to.get("year")` and
only when `raw.polk_tax_screen` (scripts/polk_tax_backfill.py's own re-fetch verdict, run
2026-12-21) has not already looked at the row. Verified on the live board and applied via
`scripts/backfill_tax_aging_surfaced.py --state NC --county Polk`: 996 rows moved from "unknown" to
"known" (all current-year, not-yet-late, years_delinquent=0 -- not new 2+ leads, a correctness fix,
not a yield fix). The pre-existing 975 known rows (from the Dec-21 backfill) are unchanged. 10 of
the 996 hand-checked against `cms.revize.com/revize/apps/polkcounty/taxdetail.php?id=<detail_id>`.
