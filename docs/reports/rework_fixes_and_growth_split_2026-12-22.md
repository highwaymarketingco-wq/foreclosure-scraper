# Rework fixes, VM1 re-saves and the growth split (2026-12-21 evening to 12-22 UTC)

Follows `rework_scan_2026-12-21.md` and `fleet_audit_2026-12-21.md`. Times are UTC.

Commits on main: `bbfeb164c`, `0b4d9017c`, `2638b7fad`, `3da7c1413`, `ec05d91b1`. Deployed to VM1 and VM3 by scp, with backups in `~/bak_1221c`, `~/bak_1221d`, `~/bak_1221e` on each VM. VM3 also has the files in its own local history.

## 1. The five lanes that were redoing work

| Lane | What it was redoing | Wasted per day | Cause | What it does now |
|---|---|---|---|---|
| Incarceration SC and NC, federal prison (Mac) | The same 10, 10 and 18 names looked up on every pass, none saved | About 750 to 900 (SC), 760 to 1,200 (NC) and 1,100 to 1,500 (prison) lookups, plus about 230 full board reads | The rows share a weak key (`url:` of a roster page). The save step refuses such a patch, so nothing was written and the next pass picked them again | Rows whose save would be refused are left out before any lookup (1,004 SC rows on the live board). After a pass with nothing left, runs exit at once for 6 hours. SC is resting; NC and prison are working real backlogs from today's VM1 merge |
| Gaston deed lookups (Mac) | Nothing. With no targets it read the board and exited before any lookup | 144 board reads | None found; the unsavable-row guard was already there | Unchanged. Working 20 new rows a pass since the VM1 merge |
| Comps, three machines | VM3: 133,668 of 138,423 row lookups on 12/21 saved nothing. All machines: candidates that share a key were looked up on every pass and dropped at the save step | VM3 about 134,000 row lookups. VM1 and Mac: 14 to 726 rows per batch | Two causes. Rows sharing a key filled the batch (VM3 Spartanburg: 1,417 of 1,500). And the comps source refuses VM3 for nearly every county | Rows sharing a key are left out before the lookup and no longer use up the batch (Mac, Onslow: 161 left out, 1,500 of 1,500 saved). VM3's sweep is stopped (`var/stop_comps_sweep`). **VM1's sweep still runs: see "Needs a decision"** |
| GIS attributes board-wide, VM1 and VM3 | Both machines walked the board in the same order: 28,638 rows queried by both in a week. On VM3, 2,800 of each 2,921-row batch were loaded again on the next pass | About 4,100 rows queried twice; on VM3 about 134,000 row loads and 18,000 failed lookups | Separate boards that never see each other's saves. Also: a never-queried row with a market value and a stale owner returned from the enricher unstamped (1,059 of the first 3,000 rows VM3 selects); and rows whose county server errors for VM3 stayed at the head of every batch | VM1 works half the rows and VM3 the other half (`var/board_shard.gis_attrs`: `0/2` and `1/2`). Each holds the other's finished list, so 37,535 rows already done on one machine are not redone on the other. The unstamped exit is fixed. A row three passes cannot finish rests a day, longer each time |
| Tax aging and qpaybill sweep (VM3) | Recomputed the same rows on every pass and saved nothing (no lookups, local only) | About 170 and 880 passes | Nothing left to derive: both only rework data already on the board | Unchanged logic. After a pass that stages no patch, runs exit at once for 12 hours. qpaybill resting since 01:38 |
| Greenville tax (VM1) | For 2.5 days the same 4,500 rows per run, because saves failed. Since the cutover it saves: targets fell from 38,313 to under 10,000 in two hours | Before the cutover: every query. After: about 6,500 repeat queries (8 parcels with no county record and 4 shared-key rows, every round) | Save failure (fixed by the cutover). Parcels the county has no bills for were never stamped, so they stayed targets | No-record parcels are stamped and rechecked after 90 days. 211 rows that could not be saved are not queried. Without this the loop would have re-queried the leftovers forever once the backlog ended tonight |

A sixth lane turned up while checking overlap:

| Lane | What it was redoing | Wasted per day | Cause | What it does now |
|---|---|---|---|---|
| Mecklenburg GIS attributes (VM1) | 22,298 rows re-saved every 7 minutes, with zero rows left to query | About 2.4 million row saves and 0.7 GB of export files | Two county sources give the same owner in a different word order ("WILSON GLEN HOMEOWNERS ASSOC INC", "INC WILSON GLEN HOMEOWNERS ASSOC"). Each overwrote the other every pass, because the owner's freshness stamp was not saved and the run loaded every county row, queried or not | Word order no longer counts as a different owner. The stamp is saved. A capped run loads only never-queried rows. First pass on the new code (02:03): 2 rows changed instead of 22,298. That pass showed 2,908 rows whose lookup finds no match being looked up again each time, so the lane now rests 6 hours after any pass that saves nothing (`444359e19`) |

Tests: `tests/test_patch_identity.py`, `test_backfill_comps_shared_key_selection.py`, `test_greenville_tax_no_redo.py`, `test_gis_attrs_never_queried_owner_refresh.py`, `test_owner_word_order_and_meck_gis_no_redo.py`. Each was run once with the fix removed to confirm it fails.

One existing test changed: `test_owner_freshness.py::test_gis_attrs_cache_miss_on_stale_owner_only_bails_without_live_query` now marks its row as already queried, which is the case its name describes.

## 2. The two lanes started on 12/21 on cells the matrix shows at 100%

- **Wake rollback_exposure: stopped, nothing to fill.** No process on the Mac or VM2. Matches come from a fixed list of about 2,940 parcels; two rounds matched 0 of 1,500. A non-match is not stamped, so a loop re-checks the same rows. Run the existing one-time script if the list changes.
- **Rowan multi-year tax: finished, filled new rows.** 582 rows were eligible, all added to the board after the 11/12 pass; 332 got a value. The loop stopped itself at 19:07.

The matrix showed both at 100% because it credits these columns by county: once a county has run, every row counts as covered, including rows added later. `scripts/check_done_ledger.py` now answers DONE for both.

## 3. VM1 export files: patches that change nothing

Method: every export file still on VM1 (569 files, 22:08 to 01:45; older ones had been pruned) replayed in order against the board as it stood before the cutover. A patch is "identical" when every field it carries already had that value on the row at that moment. 5.36 million patches touched 558,703 distinct rows.

| Writer | Files | Patches | Distinct rows | Identical | Rewrites a row it already patched | Export size |
|---|---|---|---|---|---|---|
| deed_chain_backfill_v2 | 456 | 4,818,828 | 509,250 | 4,479,042 (93%) | 4,309,578 | 2,307 MB |
| backfill_mecklenburg_gis_attrs | 16 | 358,046 | 24,911 | 20 (0%) | 333,135 (93%) | 104 MB |
| backfill_greenville_tax | 22 | 98,384 | 98,384 | 0 | 0 | 544 MB |
| backfill_gis_attrs_boardwide | 22 | 45,693 | 45,419 | 264 (1%) | 274 | 17 MB |
| backfill_comps | 23 | 21,603 | 19,897 | 5 (0%) | 1,706 (8%) | 40 MB |
| ce_tag_audit (two runs) | 2 | 7,123 | 7,123 | 15 | 0 | 2 MB |
| backfill_mecklenburg_code_enforcement | 17 | 4,556 | 4,556 | 0 | 0 | 1 MB |
| backfill_mecklenburg_tax | 11 | 3,221 | 3,221 | 0 | 0 | 1 MB |

Three files per writer, about an hour apart:

| Writer | Time | Patches | Identical |
|---|---|---|---|
| deed_chain_backfill_v2 | 22:11 | 10,960 | 10,892 (99%) |
| | 23:10 | 14,261 | 14,256 (99%) |
| | 00:10 | 7,002 | 7,002 (100%) |
| | 01:10 | 13,987 | 13,960 (99%) |
| backfill_mecklenburg_gis_attrs | 00:12 | 22,298 | 1 (all 22,298 rows already patched by it) |
| | 01:14 | 22,298 | 1 (same 22,298 rows) |
| backfill_greenville_tax | 22:12, 23:18, 00:16 | 4,472 each | 0 |
| backfill_gis_attrs_boardwide | 23:11, 01:16 | 2,153 and 1,879 | 12 and 17 |
| backfill_comps | 23:10, 00:15 | 1,013 and 1,440 | 0 and 0 |

Two writers produce nearly all the waste:

- **Deed-chain backfill: 93% identical.** For a row that already had a deed chain it saved the recomputed value every time, changed or not. It makes 90% of all VM1 patches and 77% of export bytes: about 0.6 GB an hour of files that change nothing. **Fixed in `ec05d91b1`**: it saves only when the value differs. Deployed to VM1 and VM3; VM1's running pass finishes first, then the loop starts on the new code.
- **Mecklenburg GIS attributes: 0% identical but 93% rework.** The owner name flips between two word orders, so each save differs from the last and nothing is gained. Fixed in `3da7c1413` (lane 6 above).

The rest is real work. Greenville tax patches are large (about 5.6 KB each, 544 MB in 3.6 hours) and all new; that lane's backlog ends tonight. One comps file (00:15) re-patched 1,440 rows comps had already patched in the same window; not yet explained.

This also accounts for the sync session's 145,000 patches collapsing to 105,000 rows.

## 4. What the board growth since 12/17 is made of

40,547 rows have a first-seen date of 12/17 or later (36,884 by the time of the 12/21 matrix).

| Source | Rows | Share | Parcel or address |
|---|---|---|---|
| NC eCourts estates | 21,759 | 53.7% | none (name and case number) |
| NC eCourts judgment liens | 5,803 | 14.3% | none |
| NC eCourts lis pendens | 5,625 | 13.9% | none |
| NC ITS public tax | 3,558 | 8.8% | 3,557 |
| Three ArcGIS layers (Buncombe 1,209, Spartanburg 1,040, Greenville 383) | 2,632 | 6.5% | 3; **2,629 are copies** |
| Mitchell NC tax | 470 | 1.2% | 470 |
| All others | 700 | 1.7% | about 250 |

Scored with the gap matrix's own row rules (`applicable_columns`, each cell's own credit rule):

| Kind of new row | Rows | Achievable cells added | Share of growth | Already credited |
|---|---|---|---|---|
| No parcel and no address (court filings) | 33,638 | 1,937,223 | 83.5% | 875,774 (45%) |
| Copies of address-less ArcGIS features | 2,629 | 160,407 | 6.9% | 61,707 (38%) |
| Real property rows | 4,280 | 221,965 | 9.6% | 134,438 (61%) |
| Total | 40,547 | 2,319,595 | | 1,071,919 |

What this means for the finish-date number:

- **Every new row adds about 57 cells, whatever it is.** A court filing with a name and no parcel is counted for comps, bedrooms, lot size and the rest. Those cells cannot be filled until the row is tied to a property.
- **Real property growth is about 55,000 cells a day, not 580,000.**
- **About half of the "0.54M cells a day of fills" was not fill work.** 1.07M of the 2.16M credit gained since 12/17 sits on the new rows themselves, most of it county-level credit a row gets on arrival.
- **The gap on rows that existed on 12/17 is closing.** It fell by about 1.09M cells in four days, 0.27M a day. The headline rose by 0.16M only because 1.25M unfilled cells arrived on new rows.

Where the remaining 16.6M cells sit now (board at 1,009,099 rows):

| Kind of row | Rows | Remaining cells | Share |
|---|---|---|---|
| Property rows | 868,276 | 12,305,213 | 74.1% |
| No parcel and no address | 136,978 | 4,158,475 | 25.0% |
| ArcGIS copies | 3,845 | 144,935 | 0.9% |

On a date: at 0.27M cells a day the 12.3M on property rows would take about 45 days, into early February. That rate will not hold for all of it: only about a quarter of the remaining cells have a lane saving today (fleet audit, addendum). The copies stop growing now (another session fixed the re-add on 12/21); deleting the 3,845 existing copies needs the owner's OK. The court-filing rows came in two bursts (16,286 rows first seen on 12/17, 22,095 on 12/20); whether more arrive depends on the eCourts lanes.

A fairer headline would count a row's property columns only once the row has a parcel or address. That is a change to the matrix, not done here.

## Needs a decision

1. **Comps on VM1.** VM1's sweep saves about 1,400 rows per batch, but the central board on the Mac already holds comps for nearly all of them (rows still without comps there: Mecklenburg 1,191, Wake 1,195, Buncombe 5, York 0, Greenville 0). So it is a second lookup of the same rows. I left it running because the public dashboard reads VM1's own board, and nothing else brings comps to that board. Stopping it is one line (`echo reason > var/stop_comps_sweep` on VM1). The real fix is to feed the dashboard from the central board, or replay the central board's saves into VM1.
2. **GIS on the dashboard board.** For the same reason, VM1's board now receives GIS attributes for its half of the rows only. The central board gets both halves through the export sync.
3. **The 3,845 ArcGIS copies** (keep/drop list from the other session, `arcgis_surplus_keep_drop_2026-12-21.md`).

## Not done

- `CLAUDE.md` rule line: still the owner's to add.
- Why the comps source refuses VM3, and why three SC county GIS servers error for VM3 (Edgefield, Jasper, Dillon head the list). The lanes now step around both.
- `tax_sale_overage` rows return from the GIS enricher unstamped by design (74 in VM3's first 3,000). They now rest instead of being reloaded every pass.
- VM1 disk: 7.3 GB free at 01:57. The deed-chain and Mecklenburg fixes remove about 15 GB a day of export files once the running pass ends. The disk still needs the other session's cleanup.
