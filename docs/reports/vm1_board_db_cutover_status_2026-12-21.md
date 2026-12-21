# VM1 board database cutover: status for James (2026-12-21, 20:16 UTC)

VM1 = `opc@129.146.168.104`. All times UTC.

## Where it stands
VM1's writers save through the board database and are running. The move is not finished: the docs export has not run, and VM1 has 7.8GB of disk left with about 1GB an hour being consumed.

## Current state (measured)
| Item | Value |
|---|---|
| Database | `/home/opc/board.db`, 7.3GB + 0.6GB WAL, 990,233 rows |
| Import check | all 990,233 rows matched the board files |
| Write counter | 1 at 19:24, 110 at 20:15 |
| `NotRoutedYet` / tracebacks in new logs | 0 / 0 |
| Writer loops running | 9 of 9, all from `/home/opc/foreclosure-scraper-db`, none from the old checkout |
| Free disk | 7.8GB (96% used) |
| `patch_export/` | 1.3GB, grew 131MB in 7 minutes |
| Dashboard index | rebuilt from the database at 20:05 (990,233 rows read, 853,157 indexed) |
| Unexported writes | all of them; `docs/` files are still the 19:11 board |

Writers and saves:
- Saved through the database (seen in logs): gis_attrs_boardwide, meck_gis_attrs, meck_tax, comps_sweep, deed_chain_v2, greenville_tax.
- Running with the right environment, no save seen yet: york_tax (its source trips the circuit breaker, as it did 849 times in the old checkout), meck_code_enforcement, tax_lien verification sweep.
- Each live process was checked in `/proc/<pid>/environ`: `BOARD_DB=/home/opc/board.db`, `PATCH_EXPORT_DIR=/home/opc/foreclosure-scraper-db/patch_export`, `BOARD_BACKUP_KEEP=0`.

## What is staged in `/home/opc/foreclosure-scraper-db`
- Code from origin main `3c75e324a` (file `DEPLOYED_FROM_ORIGIN_COMMIT`), no `.git`. Own `.venv` (721MB).
- `docs/`: 1.1GB of its own files (parts, slim parts, manifest, detail shards). The other 12.2GB it appears to hold are hardlinks to the old checkout's files (`listings.json` 7.7GB, `listings_slim.json` 3.1GB) and use no extra disk. Nothing in it is a removable duplicate.
- `data`, `.cache`, `.secrets`, `patch_export` are symlinks into the old checkout.
- Edited files (originals saved as `.origin`): `scripts/supervise_wrappers.sh` (new root, `BOARD_DB`, greenville and york tax added as supervised loops, low-disk pause), `scripts/run_comps_sweep.sh` (VM1's county list).
- New file: `scripts/vm1_dashboard_publish.sh`.

## Changes already made outside that folder (before the hold)
- `/etc/cron.d/supervise_wrappers` runs the new checkout's supervisor every 5 minutes.
- `/etc/cron.d/dashboard_reindex` runs `vm1_dashboard_publish.sh` hourly. It builds the index from the database in `/dev/shm` and swaps it in by rename, because the disk has no room for the stock 8GB temp copy. The live index file was replaced once this way at 20:05 (161 of 161 probe requests returned 200).
- Originals of both cron files: `/home/opc/cron_bak_1221/`.
- Old writer loops were stopped at 19:11. Five runs were terminated before saving and refetch.
- The old checkout `/home/opc/foreclosure-scraper` was not modified. Nothing was deleted.

No further cron, dashboard or checkout changes will be made until James decides.

## Risks
1. **Disk fills in about 7 hours.** Database saves take seconds, so writers produce patch-export files about 100 times faster than before. Nothing syncs or prunes VM1's `patch_export/`.
2. The low-disk pause in the new supervisor stops all writers below 3GB free and deletes nothing. Its process selection was dry-run only; it has never fired.
3. The dashboard job needs about 8GB of RAM for 6 minutes each hour (36GB was available).

## Decisions for James
1. **Free space.** Candidates, none touched: `/home/opc/dashboard/snapshots` (12GB, the retired snapshot; only the `docs_current` link points at it), the 4.6GB pack a `git fetch` left in the old `.git` at 19:16, `DO_NOT_DELETE_board_backup` (5GB).
2. **patch_export growth.** Sync it to the Mac and prune, or cap it.
3. **Dashboard publish path.** Keep the RAM-disk job, or return to the stock job once there is room.
4. **Central board.** board.highwaymarketing.co shows only VM1's copy (990,233 rows). Nothing syncs the Mac's central board (1,008,840 rows) to VM1, so the site is missing whatever the Mac has that VM1 lacks. The publish step needs to cover this; it is not built.
5. **Retiring the old checkout**, after a full day of clean writes.

## Remaining steps
1. Free at least 12GB.
2. Run the export once: `BOARD_DB=/home/opc/board.db sh scripts/board_db_publish.sh --every 60`. It writes a new 7.7GB `listings.json` plus about 1GB of parts. Do not run it unless 3GB stays free afterwards. Then schedule it.
3. Confirm `board_db.py status` shows 0 unexported writes after the export.
4. Confirm saves from york_tax, meck_code_enforcement and the tax_lien sweep.
5. Decide and build the Mac-to-VM1 board sync.
6. After a clean day, retire the old checkout:
   - move `data`, `.cache`, `.secrets`, `patch_export` into the new checkout in place of the symlinks;
   - save the old checkout's uncommitted local-only code (`scripts/t_cchs_*.py`, `recover_vm_local_patches.py`, `rod/cchs_browser.py`, `nc_cchs_us4_rod.py`, `nc_mitchell_tax.py`, `tyler_nc_smartsearch.py`, edits to `board_persist.py`, `main.py`, `enrichment_2captcha.py`);
   - then remove it. Its `.git` is the 99GB item.

## Rollback
1. Kill processes whose working directory is `/home/opc/foreclosure-scraper-db`.
2. `sudo cp /home/opc/cron_bak_1221/supervise_wrappers /home/opc/cron_bak_1221/dashboard_reindex /etc/cron.d/`
3. In the old checkout, restart the two standalone loops with `BOARD_BACKUP_KEEP=0`: `while true; do GREENVILLE_TAX=1 BOARD_PATCH_ALLOW_LARGE=1 .venv/bin/python3.12 scripts/backfill_greenville_tax.py --rounds 3 >> logs/backfill_greenville_tax_continuous.log 2>&1; sleep 15; done`, and the same for `scripts/backfill_york_tax.py --limit 3000`.
4. Writes since 19:42 exist only in the database and in `patch_export/`; replay them from there.

## Other findings
- VM3's publish was about 6 hours behind when checked (57 unexported writes, last export 12:45).
- The stock dashboard job had been failing on a torn board before the cutover (`_TornPartsError` in `reindex.log`).
- VM1 has no `sqlite3` command; use Python.
