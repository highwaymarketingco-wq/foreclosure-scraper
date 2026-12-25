# WARM accuracy audit: 300 random rows (2026-12-24, task t_4086aa5b)

Read-only. `board.db` opened `mode=ro`; rows drawn by random primary-key probes, keep the ones whose `distress_stack.tier` is WARM (seed 20261224). Nothing written to the board. No names or addresses here; per-row results with names stay in the Mac scratch dir. Script: `scripts/warm_accuracy_audit.py` (`draw`, `check`).

## Method and limits
- Simple random draw, not stratified, so big families dominate: heir-estate 89, qpaybill 41, ptscloud 30, ITS 20, Albemarle observer 16, Rutherford 13, Berkeley PayStar 8.
- Parcel, owner and address: NC rows (live) against the NC OneMap statewide parcel layer, one request per 2.5 s (open, no login). SC rows, and NC rows the layer could not find, against `data/parcel_cache/*.sqlite` (snapshots of open county layers, Dec 2026 mostly Dec 20). 157 rows checked live, 88 by cache, 55 not checkable (25 no parcel id, 27 id not found, 3 no cache).
- No bill pages, portals or walled sources were fetched. Walled-source counties (Columbus, Bertie, McDowell, Burke, Cleveland) were checked against the open layer only.
- Owner match = token overlap after dropping suffixes (JR, LLC, ESTATE, HEIRS). Address match = house number equal and 70% token overlap after suffix and zero-pad normalisation.
- **Distress claim:** not re-fetched. I tabulated the verdicts the existing verifiers already stamped on each row (`raw.verification`), per row: any `stale` wins, else `confirmed`, else `unconfirmed`, else `wall`, else none. Rows with only comps verdicts count as none. This measures verifier coverage and known-stale claims, not an independent re-check.
- A layer that disagrees with the board is not proof the board was wrong on the day it was scraped: the layer is newer (rows last seen Sept to Oct). "Different" below means different now.

## Error rates by field
| field | checked | agree | disagree | not usable |
|---|---|---|---|---|
| parcel id | 275 with an id | 245 found (89.1%) | 27 not found (9.8%) | 3 no layer |
| parcel id present | 300 | 275 | 25 rows have none (8.3%) | |
| owner | 245 found, 245 with owner | 235 match (95.9%) | 8 different (3.3%), 2 partial (0.8%) | |
| address | 245 found | 213 match | 8 different (3.3%) | 17 board blank (6.9%), 7 layer blank or junk (2.9%) |
| distress claim (verifier verdicts) | 300 | 181 confirmed (60.3%) | 14 stale (4.7%) | 50 unconfirmed, 3 wall, 52 no verifier |

Other row-level findings: 45 of 300 WARM rows carry `auction_status = presumed_withdrawn` (15%). 5 rows are Horry County, which is excluded (user rule 2026-08-24): 4 `horry_delinquent_xlsx`, 1 qpaybill. 278 of 300 were last seen more than 30 days ago; 28 more than 90.

## By county (counties with 5+ rows; parcel not found / no id, owner different or partial, address different, stale verdict)
| county | rows | parcel not found or no id | owner diff or partial | address diff | stale |
|---|---|---|---|---|---|
| NC Rutherford | 18 | 0 | 5 | 0 | 0 |
| SC Spartanburg | 17 | 0 | 0 | 2 | 1 |
| NC Bertie | 15 | 0 | 0 | 0 | 0 (11 no verifier) |
| NC Columbus | 13 | 1 | 0 | 0 | 0 (10 no verifier) |
| NC Forsyth | 10 | 8 | 0 | 0 | 0 |
| SC Williamsburg | 8 | 3 | 0 | 0 | 1 |
| SC Berkeley | 8 | 0 | 1 | 0 | 0 (all 8 unconfirmed, all presumed_withdrawn) |
| NC Guilford | 7 | 7 | 0 | 0 | 0 |
| NC Duplin | 7 | 7 | 0 | 0 | 0 |
| NC Beaufort | 7 | 7 | 0 | 0 | 0 |
| NC Randolph | 6 | 0 | 1 | 0 | 3 |
| NC Hyde | 6 | 5 | 0 | 0 | 0 |
| SC Kershaw | 6 | 2 | 0 | 1 | 0 |
| SC Horry (excluded) | 5 | 0 | 0 | 0 | 2 |
| SC Pickens | 5 | 1 | 0 | 1 | 0 |
Colleton, Sumter, Wake, Harnett, York, Scotland, Charleston: 0 owner differences, 0 to 1 address differences or blanks, no id problems. Other 40-odd counties have 1 to 4 rows each; too few for a rate.

## By source (3+ rows)
| source | rows | parcel not found or none | owner diff or partial | address diff | stale |
|---|---|---|---|---|---|
| nc_heir_estate_parcels | 89 | 0 | 2 | 1 | 5 |
| qpaybill_delinquent_roll | 41 | 8 | 0 | 3 | 1 |
| nc_ptscloud_delinquent_tax | 30 | 26 (16 no id, 10 not found) | 0 | 0 | 0 |
| nc_its_public_tax | 20 | 7 | 0 | 0 | 0 |
| albemarle_observer_tax_lists | 16 | 5 | 0 | 0 | 0 |
| rutherford_tax | 13 | 0 | 5 | 0 | 0 |
| nc_tax_lien_ads | 9 | 0 | 2 | 0 | 3 |
| nc_columbus_tax | 9 | 1 | 0 | 0 | 0 |
| berkeley_paystar_tax | 8 | 0 | 1 | 0 | 0 |
| nc_county_pdf_delinquent_tax | 3 | 1 | 0 | 2 | 0 |
| horry_delinquent_xlsx | 4 | 0 | 0 | 0 | 2 |
Clean in this sample (0 disagreements): sc_heir_estate_parcel_cache 8, charleston_tax_sale_xlsx 5 (3 address blanks), york_delinquent_tax 5, pickens 4 (1 address), sc_dew_lien_registry 3, charlotte_open_data 3, rutherford_wildfire_tax 3.

## Distress claim: independent check against the open layer (added after review)
Re-using verifier verdicts is not an independent check, so for the 157 rows with a live NC OneMap record I tested the claim itself against the layer:
- **Estate leads (89 live rows):** the claim is "owner is a decedent's estate or heirs". The layer still shows an estate or heirs form owner on 85 (95.5%). 2 now show a named living owner (title already passed to an heir, claim moot or moving), and 2 were never in estate form on either side (claim rests on the source's probate link, not the deed owner).
- **Tax rows (63 live rows with a record date):** the layer's transfer-date field is later than the row's first_seen for 15 (24%). That field is a county record-update date as often as a sale date (an older sale date sits beside a 2026 value on the same record), so this is a flag to re-check, not proof of a sale. Combined with the 10 owner changes above, it puts about 10 to 15 of 63 tax claims (16 to 24%) at risk of being moot; the remaining 48 show no change since first seen.
- Not re-checked from bill pages: whether the bill is still unpaid. That needs the county bill pages, which are walled for Columbus, Bertie, McDowell, Burke, Cleveland and Lincoln, or already covered by the verifier lane (qpaybill, ptscloud, ITS), so it was left to them under the no-repeat rule.

## Error classes and likely causes
1. **Parcel not found (27) or missing (25), 52 rows, concentrated in ptscloud, ITS, Forsyth, Duplin, Guilford, Beaufort, Hyde.** The stored "parcel id" is shaped like a tax account or bill number, not a PIN (5-digit bill numbers in Catawba, Madison, Beaufort; 10-digit in Guilford; truncated ITS ids ending in dashes in Duplin; Forsyth ids in a shape the layer does not use). The layer returns zero for them, so the id is not a parcel key. Same family as the Hyde/Gates and no-parcel cards (t_b93a950c, t_1a698712). Fix is at the source reader (keep the real PIN or bridge account to PIN), not a lookup. Williamsburg, Kershaw and Lancaster qpaybill ids with a suffix (`.A`, `-xxx`) are absent from the snapshot; likely a suffix variant, not wrong ids.
2. **Owner different (8) and partial (2): ownership changed after the list was scraped.** Rutherford (5 of 13) and Onslow, Lee, Berkeley, Randolph, Alleghany are all same-address, new-name pairs, or an estate whose parcel now sits in an heir's name. In those rows the tax-delinquent or heir claim names a person who no longer owns the parcel. Cause: board owner is frozen at scrape time (Sept to Oct), no owner refresh against the layer. Rutherford's 5 are all `avalon_tax` unconfirmed, so the current-owner problem is invisible to the verifier. A transfer is also a signal (the debt may have been paid or the property sold), so these rows should be re-tiered, not just re-owned.
3. **Address different (8):** house number off by 2 (Spartanburg x2, New Hanover, Durham), unit letter (Kershaw), a different street entirely on a parcel with several situs addresses (Pickens, McDowell x2). Cause: the source list carries the mailing or a sibling situs on multi-structure parcels, or a bill-page address typo. Address-by-situs joins will mis-bind on these.
4. **Address blank on the board (17) and blank or junk in the layer (7).** One layer value was HTML junk (`&nbsp;`), a source-side defect. Board blanks are mostly Randolph and Charleston and Williamsburg lists that print no street.
5. **Stale distress verdict (14 rows, 4.7%):** Randolph, Williamsburg, Horry, Spartanburg and 5 heir rows; verifiers found the tax paid or the case closed. Rows stay WARM after the verdict. Cause: the scorer does not drop or downgrade on a `stale` verdict.
6. **Unverified claims.** 50 unconfirmed (Rutherford 13 of 13, Berkeley 8 of 8, Pickens 4 of 4, ITS 8) and 52 with no verifier (Bertie 11, Columbus 10, Albemarle observer 12, ptscloud 8). These are not shown wrong, only unchecked; 34% of WARM rows rest on an unconfirmed or unchecked claim.
7. **Staleness.** 45 rows `presumed_withdrawn` still WARM (Berkeley 8 of 8, Spartanburg 13, qpaybill 19 total). 5 Horry rows violate the exclusion. 93% not seen in 30+ days.

## Not covered
- Distress claims were not independently re-fetched from bill pages; the numbers above reuse verifier verdicts.
- Walled sources (Columbus, Bertie, McDowell, Burke, Cleveland, Lincoln bill pages) and the sources in the other agent's "not actually blocked" lane were not touched.
- Owner agreement uses the layer's current owner. NC OneMap lags the counties by weeks to months; some "different" owners may be layer-ahead or layer-behind.
- Rates are from n=300 with heavy family clustering; per-county and per-source rates under 10 rows are indicative only.
