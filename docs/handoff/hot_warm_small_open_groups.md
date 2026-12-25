# Verifiers for the small open HOT/WARM groups (card t_356c00a9, 2026-12-24)

Counts only. Follows `hot_warm_no_checker.md` "Not done, next candidates". No board write, no ledger write
(the sweep was not run). Dry run: `scripts/small_open_groups_dryrun.py` (board.db cursor iteration, live
sources through the paced Fetcher, 65 requests, 0 errors). Tests: `tests/test_verification_small_open_groups.py`
(14 pass, recorded ArcGIS and a generated PDF through ReplayFetcher).

## Built (5 verifiers, 409 HOT/WARM rows)
| verifier | signal | rows | source (open, anonymous) | live dry-run verdicts |
|---|---|---|---|---|
| `blight_survey_rocky_mount` | vacant_structure | 141 | the 4 deteriorated / vacant-boarded layers of the 2025 Rocky Mount survey (condemned_rocky_mount owns the dilapidated ones; `applies` is disjoint, tested) | 141 confirmed |
| `buyout_applicant_hmgp` | buyout_applicant | 105 | Buncombe HMGP layer, 266 rows; only `ObjectID,Match_addr` requested (phone, email, owner columns never fetched) | 105 confirmed |
| `storm_damage_helene` | storm_damage | 46 | Asheville Helene Phase II layer, per-row query by the objectid the scraper wrote into source_url | 46 confirmed |
| `storm_damage_landslide` | storm_damage | 49 | Buncombe Landslides_With_Damage, 415 rows, keyed by location_id | 42 confirmed, 7 unconfirmed (row's arcgis_distress block is another layer's after a merge, no location_id) |
| `tax_sale_overage_york` | tax_sale_overage | 68 | York overage claim PDF, plain fetch 200, 96 claims, footer "UPDATED 12/04/26"; parsed with the scraper's own `parse_overage_pdf` | 57 confirmed, 7 stale (parcel no longer on the list), 4 unconfirmed (3 row has no amount, 1 amount changed) |

Guards against silent success: an incomplete or empty layer never reads as "dropped"; an ArcGIS `error` body, a
body without `features`, an HTML 200 in place of the PDF, a PDF with under 20 claims or no UPDATED stamp are all
`unconfirmed`. Helene: an objectid whose inspect_date differs from the row's is not read as the same structure.
Rocky Mount: a missing row is `stale` only if the layer was republished after the row's first_seen.
Evidence carries layer health, counts, ids, categories; no names, addresses or claimant data. None has GOVERNS, so
nothing leaves scoring until the owner decides. Identity is `case` for HMGP, landslide, Helene and York (one verdict
per listed address, location, placard, claim), `property` for Rocky Mount.

Notes for the owner
- 100% confirmed on four groups is expected: the rows were built from these same layers and the layers are
  small and mostly static (landslide layer last edited 2025-03). The value is the guard when they change.
- The 7 York `stale` rows are real removals from the county list since the scrape. They are the first actionable result.
- Landslide: 2,144 board rows (49 WARM) against a 415-row layer, so most rows are merge or duplicate artifacts of
  the producer. Not investigated here.

## Not built, and why
- **Union delinquent tax (106 WARM):** the county CMS is behind an Akamai block that the scraper beats only with
  Chrome TLS impersonation. That is a wall, out of scope under the card's rules.
- **Spartanburg city condemned (57 WARM):** the master list PDF now answers 200 with a proof-of-work "Just a moment"
  challenge page (live 2026-12-24, plain request). The scraper itself would get `not_a_pdf`. Walled, not touched.
  Worth checking that the producer has not silently gone empty.
- **Edgecombe/Nash blight:** the remaining non-condemned rows are built (above). Edgecombe/Nash dilapidated rows are
  already covered by `condemned_rocky_mount`.

## Follow-up for the owner
Run `scripts/verification_sweep.py` for signals vacant_structure (Rocky Mount), buyout_applicant, storm_damage,
tax_sale_overage to put real verdicts on the 409 rows. Ledger line not added (card said no ledger writes).
