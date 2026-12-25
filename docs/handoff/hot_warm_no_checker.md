# HOT/WARM rows with no applicable verifier (card t_f1a316f8, 2026-12-24)

Counts only. Survey: `scripts/hot_warm_no_checker_survey.py` (read-only iterate of board.db via `board_db.iter_records`, never loads the board, no writes).

## Size
Board 1,023,283 rows; HOT/WARM 70674; with no applicable verifier **8649** (card said about 6,900; the registry has grown and tier is read as `core.tier_of` does). 248 state/county/source/type/tier groups. By listing type: tax_lien 6,091, distressed 1,541, estate_lead 248, unknown 247, foreclosure_sale 131, lis_pendens 80, tax_sale 75, tax_sale_overage 69, auction 69, probate_notice 67, reo 29, bankruptcy 1.

## Largest groups and what stops a checker
| rows | county | source | open source for a checker? |
|---|---|---|---|
| 2,188 | Columbus NC | nc_columbus_tax | No. webtaxpay behind Cloudflare Turnstile (ledger: CLOSED, wall). Out of scope. |
| 1,102 | Mecklenburg NC | charlotte_open_data | **Yes. Built, see below.** |
| 920 | Burke NC | burke_wildfire_tax | No. Catalis Avalon/Wildfire data host on CloudFront refuses our addresses; Burke ROD is a Cloudflare 403 wall (docs/handoff/us5_burke_cleveland_403_wall_2026-12-23.md). |
| 749 / 330 / 119 | Bertie / Gates / Tyrrell NC | albemarle_observer_tax_lists | No. Newspaper lists; the county tax portal is webtaxpay (Turnstile). |
| 665 | McDowell NC | nc_county_pdf_delinquent_tax | No. mcdowellnctax.com is Avalon/Wildfire (same CloudFront refusal). The ad PDF is the claim's own source, so re-reading it proves nothing. |
| 573 | Cleveland NC | cleveland_wildfire_tax | No. Same Avalon/Wildfire platform. |
| 415 | Lincoln NC | nc_county_pdf_delinquent_tax | No. lincolncountytax.com is Avalon/Wildfire too. |
Together these walled groups are about 5,900 of the 8649 rows. Not repeated: VM proxy lane on Avalon (t_fe95726f), Columbus/Bertie/Brunswick walled-source cards.

## Built: `code_enforcement_charlotte` (1,102 WARM rows)
- `src/foreclosure_scraper/verification/verifiers/code_enforcement_charlotte.py`, tests `tests/test_verification_code_enforcement_charlotte.py` (8 pass; all 2,032 verification tests pass, one speed test file excluded because it fails at collection before and independent of this change).
- Source: Charlotte HNS/CodeEnforcementCasesAll MapServer (anonymous, no login or CAPTCHA), the layer the scraper reads. Each row is one case: queried by exact CaseNumber, not by address.
- Verdicts: confirmed (case still Open), stale (case on layer, now Closed), refuted (well-formed answer, case absent), unconfirmed (no case number, unreachable, or body without a `features` list; an error body is never read as "no records").
- IDENTITY=case, so a parcel with several cases gets one verdict each. Evidence is case number, status and close date only. No GOVERNS: nothing is removed from scoring until the owner decides.
- Live check against the real service on 17 sampled rows of the group: 17 of 17 stale (case already closed). The rows' own `code_enforcement` block already says has_open false. Small sample; the sweep will give the real split. Not run through the sweep (that writes ledger files).
- Overlap: skips `raw.condemned` rows (condemned_charlotte) and rows code_enforcement_city_open_data already takes.

## Not done, next candidates (open sources, small)
Union delinquent tax (106), York overage claims (68), Buncombe HMGP buyout (100), Edgecombe/Nash blight survey (138), Buncombe landslide and Helene layers (88), Spartanburg city condemned (50): all ArcGIS or county pages, not probed this card.

## Follow-up for the owner
Run `scripts/verification_sweep.py` for signal code_enforcement, WARM tier, to put real verdicts on the 1,102 rows. If most come back stale, the producer's WARM scoring of closed cases is the bug to fix.

## Accounting of all 8649 rows
- Walled groups above: 5959
- Charlotte (built): 1102
- Everything else: 1588 rows in 83 source/type groups, each at most 138 rows; none has a verifier and none was probed this card. Top 25 by size (source, type, rows): rocky_mount_blight_survey_2025/distressed 138; mcdowell_probate/estate_lead 135; union_delinquent_tax/tax_lien 106; lincoln_vacant/unknown 101; buncombe_hmgp_buyout/distressed 100; nc_heir_estate_parcels/estate_lead 94; york_overage_claims/tax_sale_overage 68; liensnc/unknown 64; foreclosure_dot_com/foreclosure_sale 62; sc_rod_acclaim/probate_notice 56; terry_howe_auctions/auction 56; distressed/lis_pendens 54; spartanburg_city_condemned/unknown 50; asheville_helene/distressed 44; buncombe_landslide_damage/distressed 44; nc_metro_demolition_permits/distressed 23; nc_upset_bids/tax_sale 21; sc_ust_registry/distressed 19; distressed/reo 19; spartanburg_property_cleanup/distressed 18; nc_mitchell_tax/tax_lien 16; zillow_foreclosures/foreclosure_sale 16; buncombe_county_owned/distressed 15; sc_heir_estate_parcel_cache/estate_lead 15; distressed/foreclosure_sale 15; remaining groups total 239 rows.
