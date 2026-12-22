# The 15 largest columns that are not moving (2026-12-22)

Property rows only, from `gap_matrix_2026-12-22.json` and a read-only pass over the central board. "Remaining" is unfilled achievable cells on property rows. Nothing in the matrix was reclassified. `scripts/check_done_ledger.py` was run for each column first: 14 answered OPEN with related dead-end entries, bop_federal answered IN PROGRESS on the Mac.

## Summary

| Finding | Cells |
|---|---|
| Should leave "achievable" (no free source, excluded source, or the row is not the kind the column is about) | about 1.94M |
| Already checked in fact, but the matrix cannot see it (credit gap, needs a small code change, no lookups) | about 0.6M to 0.9M |
| Fillable with a lane | about 0.75M |
| Another session's lane in progress | 0.28M |

Of the fillable part, one lane was not running and is now started (tax-claim verification, Greenville and Greenwood). One is already running at full pace since yesterday's fix (GIS attributes). I found no third lane that could be started without new code, so I started one, not three.

## The table

| Column | Remaining | Honest class | Detail | Machine |
|---|---|---|---|---|
| beds_baths | 460,715 | Mostly no free source | The four largest counties hold 226,000: York 80,550 is walled; Greenville 63,985 (the county's card with room counts is a scanned image); Mecklenburg 40,648 (every row already queried, the county layer has no bedrooms); Greenwood 40,800 (not verified). 55,000 more sit in 13 counties that have an assessor-card reader, 33,000 of them on free sites (Buncombe 12,535; Gaston 5,162; Alamance, Henderson, Laurens, Cherokee, Florence). Those readers only run inside the full pipeline; a streaming backfill for them does not exist | VM3, once written |
| atty_tax_verified_confirmed | 400,526 | **Fillable. Started** | Greenville 220,225 and Greenwood 40,967 rows claim a delinquent tax and have no verdict. Both counties have a free, built verifier. The general sweep on VM1 takes 2,000 rows a round in priority order and spends about 80% of each round re-checking failed fetches, so it had checked 3,397 Greenville rows since October. Rest: Mecklenburg 16,888; Rutherford 12,708 (walled, 6,419 already "unconfirmed") | VM3 (running) |
| phone | 364,132 | No free source; owner decision | The only free source is the NC voter file, recorded as near exhausted in October. Skip trace is deliberately last. 59,000 of these are SC rows in three counties classed "built" that should read walled like the other 45 SC counties | none |
| marriage_license | 342,485 | Declined (confirmed dead end) | Greenville SC alone is 223,852, classed "built" only because code exists; the other 45 SC counties are already declined | none |
| jail_booking_new | 323,784 | Credit gap, plus one county with no roster | The column is credited only when a county's roster produces a hit in another county. Greenwood, Guilford, Transylvania, Lee and Johnston rosters are read about hourly on VM3 with healthy counts and get no credit: 75,866 rows. Greenville (224,777) has no roster read at all on VM3 | VM3 already reads them |
| multi_year_delinquent_tax | 294,187 | Mostly credit gap | Credit for the three tax columns comes from the screen record of a county's delinquent roll being read. That record is only written by the full pipeline and dates from 10/16 (866 cells). Spartanburg (46,186) and Lexington (32,395) have roll rows on the board from later runs and no screen record. 97,493 rows carry a tax block but no multi-year verdict: derivable from data already on the row | Mac (record only) |
| email | 282,480 | No source | Emails come only from notices and filings; there is no lookup to run. All NC | none |
| atty_obituary_match | 279,227 | In progress, another session | County-scope column: 110 counties have a reader and no hit yet. The obituary harvest loop runs on VM3 and a cross-reference backfill was committed on 12/21 (`b5a56ce6b`) | VM3 (theirs) |
| assessed_value | 276,746 | Fillable, lane running | 190,872 rows were never queried; the board-wide GIS lane reaches them. It was saving 114 rows a pass on VM3 until yesterday's fix and now saves about 1,650. 97,237 have no parcel id and cannot be queried. 85,874 were queried and the county has no match or no value: answered, but only the other GIS lane's verdict is credited | VM1 + VM3 (running) |
| tax_aging_surfaced | 268,730 | Mostly credit gap | Same as multi_year. Spartanburg 43,396; Lexington 30,701; Gaston 24,528. 57,753 rows carry a tax block and no aging verdict | Mac (record only) |
| two_year_delinquent | 246,006 | Mostly credit gap | Same. Spartanburg 39,559; Lexington 30,703 | Mac (record only) |
| vacancy | 227,880 | Declined (excluded source) | The board-wide source is HUD's USPS vacancy data, permanently excluded. 133 counties are already declined; 15 read "built" because a few code-enforcement rows carry a vacancy stamp | none |
| lt_sheriff_sale | 206,861 | Not applicable | A listing-type column: it is "filled" when a sheriff-sale feed has rows in the county. One row board-wide. The matrix's own note says zero is expected: NC forecloses by trustee and SC by Master-in-Equity. The NC part (154,513) also falls under the excluded NC judicial-sale source | none |
| lt_hoa_sale | 196,981 | Not applicable / derived | Same kind of column. Zero rows board-wide; the HOA classifier exists and the rows it would mark are typed foreclosure_sale | none |
| bop_federal | 147,498 | Mostly not applicable | The lane is running and has nothing to look up: 147,362 of these rows have an owner the lane cannot read as a person. 87,074 are companies, trusts, churches or estates; 8,470 contain digits; 20,576 have no owner name; 14,236 are joint names ("A & B"); 17,006 other. Incarceration (147,488) is the same rows | Mac (running) |

## Cells that would leave "achievable" if reclassified

| Column | Cells | To class |
|---|---|---|
| phone | 364,132 | walled / deferred to paid skip trace |
| marriage_license | 342,485 | declined |
| email | 282,480 | no source known |
| vacancy | 227,880 | declined (excluded source) |
| beds_baths (York, Greenville, Mecklenburg; Greenwood if confirmed) | 185,183 to 225,983 | walled / no source known |
| lt_sheriff_sale | 206,861 | not applicable |
| lt_hoa_sale | 196,981 | not applicable |
| bop_federal, entity and digit names | 95,544 | not applicable |
| **Total** | **about 1.90M to 1.94M** | |

Incarceration is not in the 15 but has the same 95,544. Taking 1.94M out moves property rows from 73.6% filled to about 76.8% with no work done, and lowers remaining from 12.23M to about 10.3M.

## Credit gaps (work already done that the matrix cannot count)

1. **Tax roll screens.** Rebuild the screen record from the roll scrapers' own run logs instead of only the full pipeline. Spartanburg and Lexington alone are about 220,000 cells across the three tax columns.
2. **Jail rosters read with no cross-county hit.** Record a roster read as a county screen. At least 75,866 cells.
3. **GIS answers.** A row the GIS lane queried and the county had no match or no value for is an answered negative for assessed_value. 85,874 cells.
4. **Tax block present, column's own stamp missing.** 97,493 (multi-year), 57,753 (aging) and 28,159 (two-year) rows.

Each is a code change to the lane or the matrix, not a lookup lane. I have not made them.

## What was started

**Tax-claim verification for Greenville and Greenwood, on VM3.**

- Loop: `scripts/vm3_tax_lien_verify_loop.sh`, detached, started 03:35 UTC. Log `logs/vm3_tax_lien_verify_loop.log`. Stop with `touch var/stop_tax_lien_verify` on VM3.
- Each round checks up to 3,000 Greenville rows, then up to 1,000 Greenwood rows, at the fetcher's own limit of one request every 2 seconds per county site.
- It writes only VM3's copy of the tax-claim verification ledger, which I first replaced with the Mac's current copy (old copy in `~/bak_1222_tax_ledger`). It never writes the board and takes no lock. It is the only writer of that folder on VM3.
- The Mac pulls and merges that ledger hourly: `scripts/unattended_vm3_ledger_merge.sh`, started on the Mac, lock held only around the save, expires 5 January. Stop with `touch logs/unattended_vm3_ledger_merge.stop`.
- Live test before the start: 15 Greenville rows and 15 Greenwood rows, 30 of 30 got a decisive verdict, about 2.7 seconds a row.
- Expected: about 31,000 Greenville rows a day (7 days for 220,000) and about 9,000 Greenwood rows a day (5 days for 41,000). The first 3,400 Greenville rows are re-checks of verdicts older than 30 days.

Two limits. The Mac now has two hourly merges into the same ledger (VM1's and this one); if both save in the same minute one can overwrite the other's new entries in a shared file, and the next hourly merge restores them. And the verdicts raise this column only: a "stale" verdict means the tax was paid, which is a correct answer, not a hit.

**Not started, and why**

- GIS attributes (assessed_value, and beds where the county layer has them): already running on VM1 and VM3 with the row split.
- Assessor-card beds and baths for the 13 card counties: needs a streaming backfill written around the existing readers. About 33,000 rows on free sites.
- Federal prison and state incarceration for joint names: needs a change to how a name is read, and a wrong match here puts someone else's prison record on an owner. I left it for a decision.
