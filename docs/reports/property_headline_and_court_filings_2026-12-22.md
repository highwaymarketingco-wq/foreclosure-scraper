# Property-row headline, dated estimate, and court-filing rows (2026-12-22)

Follows `rework_fixes_and_growth_split_2026-12-22.md`. Times are UTC.

## 1. The second headline

`scripts/gap_matrix.py` now reports the same cells split by the kind of row they sit on (`summary.row_kinds` in the JSON, and a table near the top of `docs/gap_matrix/README.md`). The first headline is unchanged and the three lines add up to it.

Board of 12/22 02:40 (1,009,099 rows), `gap_matrix_2026-12-22.json`:

| Kind of row | Rows | Achievable cells | Filled | Filled % | Remaining |
|---|---|---|---|---|---|
| Property rows (parcel id or street address) | 868,277 | 46,275,995 | 34,044,318 | 73.57 | 12,231,677 |
| No parcel id and no street address (mostly court filings) | 136,977 | 7,749,370 | 3,619,111 | 46.70 | 4,130,259 |
| Address-less ArcGIS copies | 3,845 | 234,957 | 90,022 | 38.31 | 144,935 |
| All rows (the first headline) | 1,009,099 | 54,260,322 | 37,753,451 | 69.58 | 16,506,871 |

"Achievable" leaves out cells classed walled, declined or no source known. "Filled" is the matrix's credit: a value is present or the row was checked.

### Closing rate on property rows

To get earlier points I rebuilt two committed board snapshots in a scratch folder and ran the new matrix on each. All three runs use today's code, ledger and screen records, so they differ only in the board.

| Board | Property rows | Achievable | Filled % | Remaining | Fall per day since the previous point |
|---|---|---|---|---|---|
| 12/18 01:05 (commit `b6a7da29c`) | 868,215 | 46,130,289 | 70.65 | 13,541,527 | |
| 12/21 01:03 (commit `c0ca3994b`) | 868,254 | 46,212,481 | 72.35 | 12,775,860 | 255,000 |
| 12/22 02:40 (live) | 868,277 | 46,275,995 | 73.57 | 12,231,677 | 510,000 |

Over the whole 4.07 days: **321,942 cells a day**. The last day is high because VM1's and VM3's saves from several days reached the central board in one sync.

The number of property rows did not move (868,215 to 868,277). All board growth in this period was court filings and copies.

### Dated estimate

Dividing 12.23M by 322,000 gives 38 days (29 January). That date is not supportable, because the fall is concentrated in a few columns that will run out.

| Remaining property cells | Cells | Share |
|---|---|---|
| In 20 columns closing fast enough to finish within about 80 days | 5.13M | 42% |
| In 9 columns that are closing but need more than 150 days at today's pace | 2.04M | 17% |
| In 41 columns that did not move in four days | 5.06M | 41% |

Projection from each column's own four-day rate, with nothing added:

| Date | Property cells filled |
|---|---|
| Today | 73.6% |
| 16 January (26 days) | about 81% |
| 4 February (45 days) | about 84% |
| 21 March (90 days) | about 86% |
| Ceiling with today's lanes | about 87% |

Assumptions: each column keeps its four-day average rate until it is done; no new property rows; no cell changes class; the columns that are not moving stay that way. `repeat_tax_loss` and `comps` are nearly done and their rates will not transfer to anything else.

Closing columns and days left at the four-day rate: comps 0, repeat_tax_loss 6, comps_tight 11, jail_booking 11, lot_size 27, divorce 28, atty_legal_description 36, atty_deed_ref 41, four deed-chain columns 54, liens 63, atty_taxpayer_of_record 76, nine owner-name columns 79.

Closing but slow: code_enforcement 153 days, address 182, sqft 325, vacant_lot 548, atty_rod_lien_checked 768.

Not moving, largest first (remaining cells): beds_baths 460,715; atty_tax_verified_confirmed 400,526; phone 364,132; marriage_license 342,485; jail_booking_new 323,784; multi_year_delinquent_tax 294,187; email 282,480; atty_obituary_match 279,227; assessed_value 276,746; tax_aging_surfaced 268,730; two_year_delinquent 246,006; vacancy 227,880; lt_sheriff_sale 206,861; lt_hoa_sale 196,981; bop_federal 147,498; incarceration 147,488; rollback_exposure 112,947; parcel_id 108,604. Several have a lane running that saves nothing new (incarceration, federal prison, the tax lanes), and several are recorded dead ends or deliberately last (marriage license, phone and email). A lane, or a decision to class them declined, is what changes the 87% ceiling.

## 2. Live confirmation of the four fixes

| Fix | Evidence |
|---|---|
| VM3 GIS split | Log line `shard: 1/2; rows another machine already queried: 145,075`. Saves per pass went from 114 to 1,650 |
| VM3 tax aging rest | `logs/backfill_tax_aging.idle` written 01:46; the loop prints `resting: the last pass staged no patch` |
| Greenville no-record stamp | Targets reached 0 and stay 0 (`round 1/3: targets 0, queries 0`). Before the stamp the no-record parcels stayed targets on every round |
| Deed-chain changed values only | First full pass on the new code: `refreshed with a changed value: 178; unchanged, not saved again: 516,258` |

VM1 export volume: about 950 MB an hour before (448 MB and 505 MB in the two half-hours from 01:00), about 10 to 20 MB an hour after (5 MB in the 15 minutes from 02:30). Part of the drop is Greenville tax finishing its backlog. Free disk rose from 7.3 GB to 8.7 GB.

## 3. Court-filing rows

136,977 rows have no parcel id and no street address. 59,807 of them are NC eCourts filings (estates 21,759; lis pendens 20,919; judgment liens 19,444; divorce 6,345 belongs to the same family).

**What ties them to a property:** `enrichment_resolve_name_to_property.py`. It searches the county's parcel records for the name on the filing and attaches the parcel only on a strict match. It runs inside the full pipeline and three ingest scripts. None of those is running: the pipeline last ran in October and the catch-up script that calls it loads the whole board, which is no longer safe.

**How many have been tied:**

| | Rows |
|---|---|
| Tied by the resolver so far (now property rows) | 1,255 |
| Tried, no matching owner | 2,981 |
| Tried, more than one parcel matched (left untied on purpose) | 735 |
| Tried, other outcomes | 121 |
| Stamped but not searched (no search source for the county, or it was down) | 988 |
| **Never tried** | **132,152** |

So about 5,100 rows have ever been searched and about one in four was tied. Of the never-tried rows, 108,746 have a usable name and a county the resolver can search. All 21,759 estate rows are in that group.

**What would raise the rate:**

1. **A standing backfill that streams the board and runs the resolver on the 108,746 untried rows.** At the resolver's own pace (about 2 seconds a row, 6 at a time) that is a few days of running. If the one-in-four rate holds, about 27,000 rows become property rows and another 15,000 or so end as "several parcels match". The rate comes from SC court rows and NC judgments; estates may tie better or worse, so the first 2,000 rows should be checked by hand before the rest.
2. **Search sources for the counties with none.** 14,105 rows are in a county the resolver cannot search: Horry SC 5,094 (4,069 of them probate), no county at all 2,859, Cherokee SC 1,282, Orangeburg SC 1,210, Newberry SC 852.
3. **A name on the row.** 10,071 rows have no usable name (SC public notices 2,812; NC lis pendens 2,368).
4. **Breaking ties.** The 735 multi-parcel rows need a second fact from the filing (middle name, mailing address) to choose.

A tied row moves to the property line and brings about 57 unfilled cells with it, so the property headline will dip when this runs. That is the honest direction: those cells are real work that is hidden today.
