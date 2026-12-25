# Possibly-withdrawn WARM rows: can the tax be re-checked as still unpaid? (card t_610dc4a7, 2026-12-24)

Counts only. No names or addresses. No board write, no ledger write. Survey: `scripts/withdrawn_recheck_survey.py`
(iterates board.db via `board_db.iter_records`, never loads the board; reads the verification ledgers read-only).

## Size (reproduced)
Board 1,023,283 rows. 117,839 carry auction_status presumed_withdrawn; **9,372 are WARM** (card number matches). SC 6,072, NC 3,300.
Source of the status: `enrichment_pulled_sales` tags a row after the source stopped listing it. For a tax roll that means
"left the roll", which is exactly what a payment looks like. The status alone proves nothing either way.

## Which verifier covers which rows, and its latest ledger verdict (all 9,372)
| verdict now | rows | meaning |
|---|---|---|
| confirmed (still unpaid / still true) | ~3,940 (qpaybill 2,316, munis 345, ptscloud 244, devnet 149, heir_roll 515, gastonia code 108, other small) | an open source already says it is still on the books: the withdrawn tag is probably wrong for these |
| stale / refuted (paid or closed) | ~600 (qpaybill 493, florence 47, greenville 15, other) | paid: the withdrawn tag was right |
| unconfirmed | ~2,070 | checker ran, no answer. Berkeley paystar 1,498 (see below) |
| never checked | ~660 | covered by a verifier, not yet swept |
| walled verifier (`lien_registry_wall` 721, `court_walls` 50) | 771 | no network check by design; out of scope |
| no verifier | 1,447 | see below |

## Open source, existing verifier, needs only a sweep or retry (no build needed)
| county (state) | source | rows | verifier | state |
|---|---|---|---|---|
| Berkeley SC | berkeley_paystar_tax | 1,602 | tax_lien_paystar_search (open JSON API, no login/CAPTCHA) | 1,498 unconfirmed. In the ledger the Berkeley unconfirmed entries are 1,641 portal_unhealthy + 394 fetch_failed (transient: source health at check time), only 71 claimed_bill_not_on_portal. Needs a retry sweep, not a new verifier. The portal drops paid bills, so "bill gone" stays unconfirmed by design. |
| Spartanburg, Oconee, Darlington, Lexington, Colleton, Williamsburg, Lancaster, Laurens, McCormick, Union, Chesterfield, Horry SC | qpaybill_delinquent_roll | about 2,970 | tax_lien_qpaybill | mostly confirmed/stale; ~340 unconfirmed (Spartanburg 168, Williamsburg 62, Lexington 35) and ~306 never checked (Spartanburg 39, Lancaster 34, Horry 165) |
| Horry SC | horry_delinquent_xlsx | 704 | tax_lien_qpaybill | rows exist on the board but Horry is an excluded county (profile rule 2026-08-24): not worked |
| Spartanburg/Anderson/Pickens/Colleton SC | sc_dew_lien_registry | ~700 | lien_registry_wall | WALL verifier, intentionally no network. Not an open tax source. |
| New Hanover NC | nc_county_csv_delinquent_tax | 391 | tax_lien_munis | 345 confirmed, 45 unconfirmed |
| Henderson, Madison, Hyde, Beaufort NC | nc_ptscloud_delinquent_tax | ~230 | tax_lien_ptscloud | mostly confirmed |
| Florence SC | florence_delinquent_tax | 60 | tax_lien_florence | 47 stale, 13 confirmed |
| Pickens SC | sc_catalis_delinquent_roll | 39 | tax_lien_pickens | 34 unconfirmed |
| Rutherford NC | rutherford_tax | 58 | avalon_tax | 57 unconfirmed (Avalon/Wildfire host refuses our addresses; the proxy lane is another card) |

## No verifier (1,447 rows) and why none was built
| rows | county | source | why not |
|---|---|---|---|
| 665 | McDowell NC | nc_county_pdf_delinquent_tax | county portal is Avalon/Wildfire (CloudFront refuses us); the ad PDF is the claim's own source |
| 396 | Lincoln NC | nc_county_pdf_delinquent_tax | same |
| 135 | McDowell NC | mcdowell_probate | not a tax claim; no open index |
| 101 | Lincoln NC | lincoln_vacant | not a tax claim (vacancy list) |
| 39 | Spartanburg SC | terry_howe_auctions | auctioneer listing, not a tax claim |
| ~110 | various | small groups | none is an open tax source |
Every no-verifier tax row (1,061) sits on a refusing source. No open-source gap remains in tax, so **no new verifier was built** (nothing to test).

## Not tax (does not answer "still unpaid")
Gaston vacant 313 (verifier present), Charlotte code enforcement 306 (code_enforcement_charlotte, 293 never checked; `case still open` check, built in the previous card), heir_roll/estate rows ~600.

## What I did NOT do
- The live dry run of the existing verifiers against these rows did not finish (a script that sampled unconfirmed/never-checked rows ran 24 minutes at 100% CPU with no output and was killed; cause not found, likely a CPU-bound path in the sampling or a verifier). `scripts/withdrawn_recheck_dryrun.py` is left in the repo with progress prints added, **untested**. So the unconfirmed counts above are ledger history, not a fresh probe.
- No sweep was run and no ledger or board write was made.

## Next step for the owner
Run `scripts/verification_sweep.py` for signal tax_lien, WARM tier, SC counties (Berkeley first: 1,498 rows, transient failures; then qpaybill never-checked/unconfirmed ~650). Expect the ~600 already stale to confirm that the withdrawn tag is right on paid rows, and the ~3,900 confirmed rows to be the ones where presumed_withdrawn is a false tag worth re-scoring.
