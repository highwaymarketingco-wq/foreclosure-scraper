# SC owner-mailing source: Abbeville, Chester, Hampton, Bamberg (t_d201c596)

Dry run only. Nothing written to the board. No names or addresses below.

## Result by county
| County | Open source found | Mailing | Status |
|---|---|---|---|
| Hampton | County's own ArcGIS Online layer (14,871 parcels, no token) | Address1/Address2/ZIP_Code | Built (`SC:Hampton` in `COUNTY_GIS`). Dry run: 322 of 329 targets resolved, 322 with mailing, 43 absentee, 30 out of state. Tier before 335 COLD, after 292 COLD + **43 WARM** (all estate_lead + absentee). |
| Chester | County's own ArcGIS Online layer (22,300 parcels, no token) | Mailing_Ad/Mailing__1/Zip_Code | Built (`SC:Chester`). Dry run: 297 of 311 resolved, 295 with mailing, 20 out of state. **0 absentee, 0 promoted**: the layer has no situs and the heir-estate rows carry no street address, so absentee cannot be computed. |
| Abbeville | None | n/a | Only qPublic (Schneider) plus the token-walled SCDOT host. The county's old GIS host does not answer. Not built. |
| Bamberg | None | n/a | Only qPublic.net and the token-walled SCDOT host. The one AGOL view found (Bamberg/Colleton affected parcels) has 86 parcels and no owner or mailing columns. Not built. |

Abbeville and Bamberg are also dominated by presumed-withdrawn qpaybill rows (see withdrawn_recheck.md), so a mailing alone would not make them leads.

## What changed
- `enrichment_owner_mailing.py`: two `COUNTY_GIS` entries and a `pid_groups` spec key. Board ids are undashed (Chester 13 digits, Hampton 10) while both layers store dashed ids, so the LIKE query never matched; `_dashed_variants` adds the dashed form. The existing `_pid_exact` still confirms equality, so a substring hit is not accepted.
- `tests/test_sc_chester_hampton_mailing.py`: 4 tests (spec shape and open host, dashed variants, wrong-length guard, exact-match guard). Passed with the related owner-mailing and dry-run tests (10 passed).
- Dry run: `scripts/county_gap_mailing_dryrun.py SC:Chester SC:Hampton`, board.db read-only, one county at a time.

## Follow-ups
- Chester: if the owner wants out-of-state mailing to count as absentee when there is no situs, that is a scoring decision (not changed). 20 rows would be affected.
- Abbeville and Bamberg remain walled/qPublic. Not touched, per the rules.
- Real fill for Hampton (43 rows to WARM) needs a board-lock run of the owner-mailing enricher; not done here.
