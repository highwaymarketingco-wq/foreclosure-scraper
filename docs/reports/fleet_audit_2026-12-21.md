# Fleet audit, 2026-12-21

Read-only audit. Nothing was changed, started or stopped. Observations were taken between about 17:30 and 18:40 UTC (12:30 to 13:40 EST) on 12/21. The board was never loaded whole. The gap matrix was not re-run; its latest output is 12/17, so everything after that date comes from logs.

## Short answers

- **Duplication is real.** There are three separate board copies (Mac, VM1, VM3). VM1 and VM3 run the same comps county list and the same `backfill_gis_attrs_boardwide`. 28,638 rows had GIS patched by both VM1 and VM3 in the last week (62% of VM1's unique GIS rows).
- **VM1's work never reaches the Mac board.** 336 export files (795 MB) on VM1 have sat unsynced since 12/17; the sync effectively stopped on 11/21.
- **VM1 saved nothing for about 62 hours**, not one day: no save on any job from 12/19 04:01 UTC to 12/21 18:18 UTC. Saves resumed at 18:18 UTC and are now proven.
- **Eleven loops are reworking the same rows or saving nothing** (table below). They look busy and several hold the Mac board lock while doing it.
- **"Done in 4 months" does not hold for the full scope.** About 32% of missing cells are walled, declined or have no source and cannot be filled for free. Specific lanes (comps, SC divorce, deed chain) can plausibly finish by Jan 16; GIS attributes cannot at the current pace.

## Which board each writer changes

| Board | Rows | Who writes | Reaches the Mac board? |
|---|---|---|---|
| Mac file board (`docs/listings.json.gz` parts) | 987,081 (manifest 18:29:49 UTC) | Mac loops, VM2 comps results, VM3 exports via sync | It is the Mac board; pushed to git every 4h (last 12:08 EST) |
| VM1 file board (serves board.highwaymarketing.co) | 990,233 (verify OK 18:32:18 UTC) | All VM1 jobs | **No.** 336 files unsynced since 12/17 |
| VM3 database (`/home/opc/board.db`) | 985,244 (last write 18:30:08 UTC) | All VM3 jobs | Yes, via Mac cron every 3h; 38 files pending |
| VM2 | no board | compute only, driven by the Mac | Yes, through the Mac loop |

VM3's database never receives the Mac's or VM1's fills, so VM3 will re-fetch rows the others already filled (for example the Mac's Greenville comps) once its comps source recovers.

## Part 1 and 2: every loop, what it selects, and its last proven save

### Working (selection advances, saves proven)

| Loop | Machine | Evidence | Last proven save |
|---|---|---|---|
| `unattended_vm2_loop` (Greenville comps via VM2) | Mac | Scan offset moves +1,933 per round; 36 rounds, 69,826 rows 01:40 to 18:30 UTC. 57 collisions and 3 unapplied recur every round | 18:29:49 UTC, applied 1,940 |
| `unattended_sc_divorce` | Mac | 1,024 to 1,068 new rows per 45-min round; 15,239 saved today | 13:00:35 EST, applied 1,028 |
| `sync_vm3_patch_exports` (cron 3h) | Mac | 43,077 applied 12/20; 16,503 on 12/21. Holds the lock 24 to 57 min per run | 12:56 EST |
| `checkpoint_board_commit` (4h) | Mac | Pushed 987,081 rows | 12:08 EST |
| `jail_rosters` | VM3 | 26 rows per pass; 5 rows refused every pass | 17:54 UTC |
| `gis_attrs_boardwide` | VM3 | 3,159 applied 12/20, 1,082 on 12/21; 685,362 rows left | 12/21 |
| `deed_chain_v2` | VM1 | First save after the 62-hour gap | 18:18:49 UTC, applied 5,289 |
| comps sweep | VM1 | Save plus passing verify | 18:32:18 UTC, applied 1,475 |

### Reworking the same rows, or saving nothing

| Loop | Machine | What it does each pass | Last proven save |
|---|---|---|---|
| `backfill_incarceration` SC | Mac | Same 10 candidates, 75 to 90 passes a day, 0 written | 12/17 (1,338); 5 rows on 12/21 |
| `backfill_incarceration` NC | Mac | Same 10 rows, 1 match never saved | 12/19 21:11 EST (155) |
| `backfill_bop_federal` | Mac | Same 18 rows, 2 matches never saved | 12/18 21:34 EST (2) |
| `fill_gaston_rod_batch` | Mac | "targets this run: 0", 564 times; 81 rows permanently skipped | 12/17 (357 that day) |
| `run_sc_sos_entity` (4h) | Mac | Found count fell 7 to 0; same not-found names retried up to 12 of 12 runs | Last 3 runs staged 0 |
| `tax_aging` | VM3 | Same 4 rows applied on 175 passes (6,525 collisions dropped each time). Its activity also blocks the database export | 12/19 (297,157) |
| `qpaybill_multiyear_sweep` | VM3 | "patched 0/6" on 150 passes; never saved on VM3 | never |
| comps sweep | VM3 | Greenville and Mecklenburg: source returns `AuthenticationError`, 0 saved. Mecklenburg, Wake, York: 100% collisions, re-fetched every 25 min, 0 saved. Buncombe: 5 staged, 0 applied. Spartanburg: applied 102 every cycle, 9 times today | Real saves fell from 97,336 (12/19) to about 20,625 (12/21) |
| York tax | VM1 | Circuit breaker trips, "queried 0 in 2s" every 17 seconds | 12/16 16:39 UTC (145) |
| Greenville tax | VM1 | Queried the same 4,500 rows per run for 2.5 days because saves failed | 12/19 03:16 UTC (4,472) |
| tax_lien verification sweep | VM1 | Relaunched every 5 min, Rutherford "source_refusing", no patches | none seen |

Not yet proven on VM1 after the fix: `meck_tax` (last 12/19 03:06 UTC), `meck_codeenf` (12/18 23:49), `meck_gis_attrs` (12/19 02:21), `gis_attrs_boardwide` (12/19 02:33).

### Dead or off

- `unattended_comps_loop` (Mac): saved 41,384 rows today, then stopped at 12:59 EST. The relaunch crashed on a missing `logs/unattended_comps_done_counties.txt` (only a `.bak_1221` copy exists) while `unattended_relaunch.log` says "started". Before that it did one 1,500-row batch per county and moved on, leaving 400 to 980 rows missing per county. Last save 11:32 EST, Pickens, 1,460.
- `supervise_comps_verify` (Mac): deliberate no-op since 12/15.
- Laptop apply loop: off since 10:39 EST; it had re-added the same 67 rows on every pass (27 applies, 603 adds). The laptop is reachable with 12 Python processes running; I did not inspect them.
- Mac launchd jobs: `jailrosters` exit 1, `dailyvision` exit 4, `parcelcache` exit 1; stealth-handoff running since 06:00 with no log line after 08:22 EST.

### Why rows repeat

Two kinds of row can never be patched and are therefore selected forever: rows sharing a `dedupe_key` ("dropped as dedupe_key collisions") and rows with generic `url:` or `addr:` identities ("unsafe identity skipped"). Nothing marks them as attempted.

### Cost of VM1's failed saves

VM1 exported about 1.2 million patch records from 12/17 to 12/21 covering few unique rows: deed chain 612,222 patches for 69,360 rows; GIS 351,365 for 46,006; GIS attributes 318,466 for 17,054; owner name 311,415 for 15,344.

## Part 3: pace

### Gap matrix (existing outputs)

| Date | Board rows | Missing cells | Filled |
|---|---|---|---|
| 12/14 | n/a | 28.10M | 47.40% (27.36M of 57.73M) |
| 12/17 | 971,956 | 24.93M | 57.07% (35.14M of 61.58M) |

The +7.78M cells in three days came mostly from one-time bulk fills (quiet title, heir naming, tax aging, deed chain). That rate will not repeat. The board also grows about 6,700 rows a day, which adds cells.

12/17 missing cells by class: built but low yield 16.82M (67.5%), declined 4.73M (19.0%), walled 2.68M (10.7%), no source 0.66M (2.6%), other 0.05M.

### Measured lane pace and estimates

| Lane | Backlog (12/17 matrix) | Measured pace | Estimate | Assumption |
|---|---|---|---|---|
| comps | 741k | Mac about 97k rows in 13.5h today (both loops); VM3 about 20k and falling | Bulk done around Dec 28 to Jan 2, leaving an unpatchable residue | Mac loops keep running (one is dead; the VM2 loop expires 12/28 10:00); source keeps answering |
| SC divorce | 797k cells; 516,228 eligible rows | about 27k rows a day | around Jan 9 to Jan 12 | runs continuously; its search budget stays at about 1,024 a round |
| GIS attributes | 685k to 789k | 1k to 3k a day | more than 200 days | no change |
| Greenville tax (VM1) | 188,873 | 4,500 a run, unproven since the fix | unknown | needs a proven save first |
| incarceration, BOP, Gaston ROD, qpaybill | 192k and 176k cells for the first two | 0 | exhausted | remaining rows are non-matches or unpatchable |

I did not measure how many of the remaining comps rows are unpatchable, so the residue size is unknown.

### What bounds the remaining work

- **Walls, declined and no source: about 32% of missing cells** (8.07M of 24.93M). Includes USPS vacancy, most phone and email, vacancy, code enforcement. Not fillable for free.
- **Self-imposed limits:** SC divorce (budget per round), GIS attributes (3,000 rows a run), SC SoS (10 targets per 4h), verification sweep (50 checks per signal). I could not put a single percentage on this from the logs.
- **Board lock:** the binding limit on the Mac. The VM2 comps round spends about 21 of its 30 minutes waiting for the lock while VM2 sits at load 0.1 with 19 GB free. Since 12/14 the dead incarceration loop was holding the lock in 121 skips of other jobs, BOP in 34.

### Three changes that would shorten the timeline most

1. **One board for all writers (free, about 2 to 4 days).** Merge VM1's 336 unsynced files, route VM1 into the same sync path, and give each machine its own counties so comps and GIS attributes stop running twice. This recovers VM1's whole output and ends the cross-machine rework.
2. **Mark unpatchable and exhausted rows as attempted, and retire dead loops (free, about 1 day).** Covers incarceration, BOP, Gaston, tax aging, qpaybill, York tax, SC SoS misses and VM3's collision counties. Also restore the missing done-counties file so the Mac comps loop restarts. This frees the Mac lock and unblocks VM3's export. Resolving duplicate rows properly means deleting duplicates, which needs the owner's decision.
3. **Raise the self-imposed budgets and use idle VM2 and VM3 (free, about 1 to 2 days).** Split SC divorce and GIS attributes across machines once change 1 exists. **Costs money:** a paid proxy or account for the comps source that is returning `AuthenticationError` on VM3, and paid data for phone, email and USPS vacancy (skip-trace, which the owner has deliberately held for last). Those paid sources are the only route to the 32%.

## Not verified

- Whether VM3 Spartanburg's 102 rows per cycle are the same rows each time.
- Why matched incarceration and BOP rows are not saved (unsafe identity is likely, not confirmed).
- Direct Mac-versus-VM3 row overlap: Mac patch files are deleted after apply, so that was reasoned from structure, not measured.
- What the laptop's 12 Python processes are doing.

## Addendum: pace against the achievable scope (owner's scope correction)

HUD, SC voter data and NC judicial-sale law are permanently excluded. All figures below are computed from the `cells` table in `docs/gap_matrix/gap_matrix_2026-12-17.json` (12,300 cells, board 971,956 rows). The matrix has not been re-run since 12/17.

"Filled" here is the matrix's own credit column (`target`: a field holds a value, or a signal was checked, including county-wide and statewide screens). Raw `hits` (a value is actually present) is shown beside it. The 57.07% in Part 3 above is this same credit measure.

### (a) Share of the literal full scope that is achievable

Full scope = sum of `applicable` over all cells = 61,579,284.

| Reading of the exclusion | Cells removed | Achievable | Share |
|---|---|---|---|
| The three named sources only: HUD USPS vacancy 966,763; SC voter phone 551,286 plus 932 jail cells; NC judicial-sale 416,300 | 1,935,281 | 59,644,003 | **96.9%** |
| Every cell the matrix classes as walled (3,217,829), declined (5,840,914) or no source known (658,069) | 9,716,812 | 51,862,472 | **84.2%** |

The owner's 73% is not reproduced by either reading. The broad reading (84.2%) is used below because it also covers the "few other things" and is the stricter test.

### (b) How much of the achievable scope is filled (as of 12/17)

- Credited: 35,144,287 total credit minus 3,874 inside excluded cells = 35,140,413 of 51,862,472 = **67.8%**.
- Raw values present: 8,485,944 of 51,862,472 = 16.4%. Raw can never reach 100%: most properties have no divorce, lien or jail record, so a completed check with a negative result is the finish line.
- Remaining: 16,722,059 cells. Rows saved 12/18 to 12/21 (logs) would lower this by very roughly 0.5M to 0.8M; not measured.

### (c) Dated estimate to finish the achievable scope

There is no supportable finish date at the current configuration. Computation:

- Remaining cells with a loop that is saving today: comps and comps_tight 1,531,169; divorce 796,920; four deed-chain columns 1,906,168 (VM1, resumed today, not synced to the Mac board). Total about 4.23M, 25% of what remains.
- If those three lanes finish by Jan 16, credit reaches (35.14M + 4.23M) / 51.86M = **about 76% of achievable by Jan 16**, ignoring board growth of about 6,700 rows a day.
- Property fields fed by GIS attributes (beds_baths, sqft, lot_size, assessed_value: 1,656,390 cells) move at 1k to 3k rows a day, which is more than 200 days.
- About 45% of the remainder sits in columns where I saw no running loop on any machine: atty_rod_lien_checked 797,980; liens 796,868; repeat_tax_loss 669,721; vacant_lot 643,418; atty_deed_ref 563,762; atty_legal_description 479,077; marriage_license 385,823; email 357,580; code_enforcement 357,493, and others. Several are listed as dead ends in project memory.
- Throughput ceiling: the Mac board took about 129k row-saves in 13.5 hours today, roughly 230k a day, or about 0.25M to 0.45M cells a day with the lock as the limit. Even if every remaining column had a working lane at that rate, 16M cells takes 36 to 64 days: **late January to late February at the earliest**, and only after the three changes above.

So Jan 16 is realistic for comps, divorce and deed chain, not for the achievable scope as a whole.

## Addendum 2: the three numbers on a matrix re-run today

`scripts/gap_matrix.py` was re-run on 12/21 at about 19:07 UTC (streaming pass, 1,008,840 rows, 136 s). Same computation as the first addendum, from `gap_matrix_2026-12-21.json`.

| | 12/17 | 12/21 |
|---|---|---|
| Board rows | 971,956 | 1,008,840 |
| Full scope (sum of `applicable`) | 61,579,284 | 64,024,623 |
| Walled + declined + no source known | 9,716,812 | 9,848,319 |
| (a) Achievable share, broad reading | 84.2% | **84.6%** (54,176,304) |
| (a) Achievable share, three named sources only | 96.9% | 97.0% (named cells 1,951,303) |
| (b) Credited, of achievable | 67.8% (35,140,413) | **68.8%** (37,296,408) |
| (b) Raw values present, of achievable | 16.4% | 17.4% |
| Remaining achievable cells | 16,722,059 | 16,879,896 |

(c) Credit rose 2,155,995 cells in four days (about 0.54M a day), but the board grew 36,884 rows and that added 2,313,832 achievable cells (about 0.58M a day). The remaining count went up, not down, so there is still no finish date at the current setup. Comps is the exception: its remaining cells fell from 740,822 to 153,371.

Lanes saving today still hold comps 153,371, comps_tight 638,989, divorce 746,601 and four deed-chain columns at 513,426 each: 3,592,665 cells. If all finish by Jan 16 and the board stopped growing, credit would reach (37.30M + 3.59M) / 54.18M = about 75%. With the board growing at the current rate the share stays near 69% to 72%.
