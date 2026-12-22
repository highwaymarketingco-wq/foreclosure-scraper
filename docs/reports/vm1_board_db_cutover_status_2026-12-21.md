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

---

## Update, 21:30 UTC

Owner approved the operational pieces. Retiring the old checkout and its `.git` still waits for James.

- The retired 12GB dashboard snapshot was deleted by the coordinating session with owner approval.
- Docs export ran at 21:03: 990,233 rows, full manifest verify passed, old checkout untouched.
- A standalone loop now handles the export: `scripts/vm1_export_loop.sh` (no cron entry, pid in `logs/vm1_export_loop.pid`, log `logs/vm1_export_loop.log`, stop with `touch logs/STOP_vm1_export_loop`, expires 2026-12-28). Every 4 hours it exports with the lock-wait form, verifies the manifest, then prunes consumed patch exports. It skips a cycle that would leave under 5GB free.
- An export needs about 9GB spare for ten minutes because it writes the new 7.7GB `listings.json` beside the old one. When that would leave under 5GB, the loop first removes its own stale plain `listings.json` and `listings_detail.json` under the board lock, so the dip is about 1.5GB.
- Prune ran once: 286 consumed export files, 220MB, removed from `patch_export/synced/`.
- The low-disk pause in the supervisor is at 4GB.

### The three writers that had not saved
| Writer | Verdict | Evidence |
|---|---|---|
| meck_code_enforcement | Saves. | `board_db.patched applied=23` at 21:18; 18 patch lines since 19:42. Each 300-row batch reports 277 rows "could not be asked (outage/no address)", so 92% of every batch does nothing. |
| tax_lien sweep | Works as designed; it writes a ledger, not board rows. | Ledger shards in `docs/handoff/verification/tax_lien/` written at 21:19; run summary: 2,000 checked, 29 confirmed, 1 stale, 1,970 unconfirmed in 4,180s; ledger 111,384 rows. Git push is skipped (`HANDOFF_PUSH=0`), and the ledger now lives only in the new checkout (the old copy stopped at 18:31), so check how it reaches the Mac. |
| york_tax | Broken. The source refuses VM1. | `https://www.secured-server.biz/YorkCounty/HP/` returns HTTP 403 from VM1. Every run trips the 15-failure circuit breaker in 2 seconds; the old log shows 849 runs and one success ever. The script swallows the error, so the log never says 403. It loops every 15 seconds and saves nothing. |

### Proposal: getting the central board onto the site (not built)

Today the site index is built from VM1's own board (990,233 rows). The central board on the Mac has 1,008,840 and VM1 never receives the difference.

Simplest design: **VM1 builds the site index from a copy of the central board's files, not from its own database.**
1. Whichever host holds the central board exports its board parts (compressed, about 0.6GB) as it already does.
2. A job on that host copies the parts and manifest to a staging folder on VM1, checks the manifest there, then renames the folder into place (`/home/opc/central_board/docs`). The copy is taken under the board lock so the set is never half one export and half the next.
3. VM1's hourly dashboard job points at `/home/opc/central_board` with `BOARD_DB` unset. No other change to the dashboard or DNS.

What it needs:
- about 1.2GB on VM1 (two copies during the swap);
- a push from the central host about hourly (0.6GB each time);
- the central host to be on. The Mac is a laptop; if the central board moves to a VM tonight, that VM should be the sender;
- a freshness line on the site, or an alert when the copy is more than a few hours old, so a sleeping sender is visible.

Why not the alternatives:
- Syncing the Mac's extra rows into VM1's database needs a reverse patch-and-append job and still never guarantees the two boards match.
- Serving the site from the central host means moving the dashboard and DNS, which is James's call.

## Lock split deployed to VM1 (2026-12-22 02:18:44 UTC)

VM1's live checkout (`/home/opc/foreclosure-scraper-db`) is not a git repository, so the deploy
is recorded here instead of in a commit. Files were copied by scp from Mac commit `a02dfcfb8`
and checked by sha256 on arrival. Each replaced file has a `*.pre_locksplit` copy beside it;
restoring those is the rollback.

Four core files (sha256):

```
7955d5305dd0234f17bcb44a8b294ba09198d565b79f49bfa9c581e25121b0e4  src/foreclosure_scraper/board_db.py
6e1318f8e5ee153692830834f804c45e89ade2eccd1a92fd799ee06c010b1fe7  src/foreclosure_scraper/dedupe.py
329153f0cab8ddf80e27130903ca949c6a00e2a8d1c13f2839b350c46cfe1488  src/foreclosure_scraper/web_artifact.py
b198ede952c407246c19c97823a3e6e927551e3e51c7cba2efd72bd796cbbd7c  scripts/board_lock.sh
```

Fourteen scripts changed by d1e6d6f17 (all matched the pre-change baseline, all copied):

```
a1a13412c235acd926b7b01a5d67fc16a3844472f7eb936f825b33b1fe8ebbf7  scripts/add_watchlist_property.py
d285bf955427ebdde6ab6b2bffa008c5b21c404dc7a9cb26567c4615f67b34c3  scripts/apply_board_fixes.py
07d4964489ecdf7931ac3ad53ce7a5a0da54af840d86056c9d4e425b293bb80f  scripts/apply_pending_board_fills.py
573862e4b3f0becb35ccd5b5083b6038d4d9b0847c9c58adac544a32307d1461  scripts/apply_property_kind_fix.py
87405fed9f24cf19f512fe39459d0a45b93f013d3adf1792a4ca8fac1b9edbe1  scripts/backfill_deed_chain.py
d08044fd465a2c349912d262b98d0f9d931c1e7b2a2bb5f2b01b72ea10eef60f  scripts/backfill_dew_owner_name.py
5e17b1d4e513c84626300df324c40daa39fb42f4ca2e5f0d008cd0a5e90b892d  scripts/backfill_doc_ocr.py
baadef58dea98a5f5c841582c270a46f68abd1b3a5a9327650cd4be7645a233e  scripts/backfill_flood_dashboard_field.py
9e4874dae87da43a287d4c56dfe212343fccf2ccb69fbf73f52c4fe65496cd5e  scripts/backfill_flood_zone.py
17e98a0b5984431879681f616d31b59b4dd29cd5fde52eafcc7849e289498138  scripts/backfill_gis_attrs_full.py
d9010cc29bb1bcaa1fe6eee1e9489b3be84729658559802f1b71acda3a10dced  scripts/checkpoint_board_commit.py
615a0be63ea9aee8c5d4c6c22cfb520aa462fff9efaf92e80b062835ea3ba258  scripts/republish_slim_only.py
d3b36af45f91ac23287c664d6d8fe7b61186989f22543d38aa82788f439b0ef4  scripts/resume_from_checkpoint.py
b3338f4e6fea2a362aadafb2898c9dd7bfa26a5c970a50a9451b48fc9c832c95  scripts/sos_agent_refresh.py
```

Checks on VM1: tests 130 passed, 1 skipped, 2 failed. One failure
(`test_pages_check_is_wired_into_the_publish_paths`) also failed before the change. The other
(`test_board_overlap_matches_published_features_only_for_their_own_source`) needs the newer
`scripts/run_scoped_scrapers.py`, which was not part of this deploy.

Writes per 15 minutes: 31 before (1114 to 1145), 37 after (1145 to 1182). Shared holders seen
live: `backfill_deed_chain_v2.py` at 02:23:33 and `backfill_gis_attrs_boardwide.py` at 02:25:17,
peak 2 at once. No `BoardLockBusy`, `BoardDbChangedSinceLoad`, `ImportError` or `NotRoutedYet`
in any log written after the swap. Site returned 200.

VM3 got the same three core files and 14 scripts (local commits `e8b05658`, `9656f50e`).
