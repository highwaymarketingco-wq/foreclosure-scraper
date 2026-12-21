# Mac board database cutover plan, 2026-12-21

Plan only. Stages 4-6 below have **not** been executed -- holding for James's go-ahead per
the owner's 2026-12-21 direction that database/DNS decisions route to him. Stage 1-3 (inventory,
resource check, backup) are done and described here as background.

Follows the pattern already proven on VM3 (`docs/RUNBOOK_VM3_BOARD_DB.md`,
`docs/BOARD_DB.md`, memory `project_vm3_board_db_cutover_complete_2026-12-19`), applied to the
Mac's central file board (`docs/listings.json.gz` parts) instead of VM3's comps-only slice.

## Why

Every Mac board write (`patch_existing_rows()`/`append_new_rows()` on the file board) rewrites
every row under one global lock, however few rows changed. `docs/reports/fleet_audit_2026-12-21.md`
measured the Mac at roughly 230k row-saves/day with the lock as the throughput ceiling, and
several loops losing most of a round's work to lock contention (two observed this session: a
73-minute `sync_vm3_patch_exports_manual` hold cost one `backfill_sc_divorce.py` round its
1,255 patches, redone next round). `board_db.py` turns a 1,000-row patch into a sub-second,
lock-free database transaction (measured on this exact board size in `docs/BOARD_DB.md`: 2.0-2.5s
regardless of board size, vs. a file-board patch that does not even finish inside 218s on a
smaller board).

## Resource check (correction to the original brief)

The original task described this as "this 8GB Mac." Checked directly: `sysctl hw.memsize` =
25,769,803,776 bytes = **24GB physical RAM**, not 8GB. Disk: 87GB free of 460GB. `docs/` itself
is 16GB (parts + backups + manifest; the board.db proper will be smaller, closer to the 6.3GB
measured in `docs/BOARD_DB.md` at a similar row count). Swap was tight at check time (7.26/8GB
used) but that tracked the ~15 concurrent board-touching processes running at that moment, not
a hardware ceiling -- 24GB of real RAM comfortably covers the import (measured 750MB peak at
1.15M rows) and export (measured 1.3GB peak) steps. No need to consider hosting the central
database on VM3 instead; the Mac has the headroom.

## Stage 1: writer inventory (done -- nothing needs fixing)

Checked every active Mac board-writer's source for its write path (`patch_existing_rows()` /
`append_new_rows()` via `board_stream.iter_board_rows()` = auto-routes to the database once
`BOARD_DB` is set, per `board_db.py`'s own module docstring, vs. a direct `load_board()` +
`write_artifact()` = would break with `NotRoutedYet` or silently diverge, as happened once on
VM3 with `backfill_gis_attrs_boardwide.py`):

| Writer | Trigger | Write path | BOARD_DB-safe? |
|---|---|---|---|
| `backfill_incarceration.py` (SC, NC) | cron `*/5` via `supervise_incarceration_backfill.sh` | `patch_existing_rows()` | yes |
| `backfill_bop_federal.py` | cron `*/5` via `supervise_bop_federal_backfill.sh` | `patch_existing_rows()` | yes |
| `verification_sweep.py` | cron `*/5` via `supervise_verify_sweep_combined.sh` | writes `docs/handoff/verification/<signal>/` ledgers only -- never touches the board | n/a, not a board writer |
| `supervise_comps_verify.sh` | cron `*/5` | confirmed no-op since 12/15 (HANDOFF item 92) | n/a |
| `fill_gaston_rod_batch.py` | cron `*/10` via `supervise_gaston_rod_batch.sh` | `patch_existing_rows()` | yes |
| `checkpoint_board_commit.py` | cron `0 */4` | git commit + push only; never mutates the board | n/a |
| `sync_vm_patch_exports.py` | cron `0 */3` (VM3) + manual runs seen live today for VM1 and VM3 | explicit `BOARD_DB` support already in the module | yes |
| `run_sc_sos_entity.py` | cron `0 */4` | `patch_existing_rows()` | yes |
| `unattended_sc_divorce.sh` -> `backfill_sc_divorce.py` | hand-started loop, running today | `patch_existing_rows()` | yes |
| `unattended_comps_loop.sh` -> `backfill_comps.py` | hand-started loop, running today | `patch_existing_rows()` via `iter_board_rows_with_detail()` | yes |
| `unattended_laptop_apply.sh` -> `run_scoped_scrapers.py --apply` | hand-started loop, running today (restarted 14:01, re-add guard, commit `fa4767fc4`) | `apply_rows_streaming()` -> `append_new_rows()` -- confirmed this is what `main()`'s `--apply` path actually calls now, not the older `apply_rows()`/`write_artifact()` function (dead code per its own docstring) | yes |
| `unattended_vm2_loop.sh` / `unattended_vm2_wake_loop.sh` -> `unattended_apply_patches.py` | hand-started loops, running today | `patch_existing_rows()` | yes |
| Hermes (`hermes_handoff.py`) | — | reads downstream `gap_matrix`/`wall_punchlist` output only; never touches the board | n/a |

No process found that writes `docs/` board files directly today. The historical
`jail_rosters` direct-write bug (fixed `048511092`) is VM3-only and not in the Mac's crontab or
running loops.

## Stage 2: done (see Resource check above)

## Stage 3: backup (done)

Full clone of `docs/` (APFS `cp -R -c`, copy-on-write clonefile -- near-instant, no 2x disk
cost on this volume) to `pre_boarddb_backup_20261221/` at the repo root, taken under the board
lock (`scripts/with_board_lock.sh pre_board_db_backup`) so nothing could mutate `docs/` mid-copy
-- the lesson from the VM3 cutover's torn-snapshot incident (a raw rsync of a live board without
holding the lock produced mismatched part sizes vs. the manifest).

**Status: done, verified.** `sync_vm1_patch_exports_manual` (pid 88773, another session's
manual VM1 catch-up sync) held the board lock continuously for about 2 hours straight (fresh
heartbeat throughout, 88+ minutes of real CPU time on its python child -- genuinely active, not
stuck; consistent with the fleet audit's note on VM1's ~1.2M-patch-record backlog), starving
two attempts (30 min, then 1 hour) plus a cron `fill_gaston_rod_batch` run and an
`unattended_vm2` apply along the way. Third attempt, with a 3-hour wait, landed clean once
88773 released the lock.

Path: `pre_boarddb_backup_20261221/` at the repo root (note: `cp -R -c docs/ dest/` with `dest/`
already existing copies `docs/`'s *contents* into `dest/` directly -- so the board files are at
`pre_boarddb_backup_20261221/listings.json.gz`, `.../board.manifest.json`, etc., not nested
under an extra `docs/` level).

Verified two independent ways: the backup's own `board.manifest.json` says `count: 1008840`
with a sha256 per file; a fresh `board_stream.iter_board_rows()` pass over the backup counted
**1,008,840** rows, matching exactly. `board_highwater.json` in the backup reads `count: 1008840,
updated_at: 2026-12-21T19:00:42Z` -- the same figure the owner already confirmed for the live
board at 19:00 UTC, so the backup reflects that exact state, not a stale or a since-advanced
one.

**Important for stage 4**: this backup was taken on its own, separate lock acquisition, not the
same locked window as the eventual import. Per the owner's instruction ("take the backup and
the import from the same locked state"), stage 4 below re-takes the backup (or reuses a
freshly re-verified one) **inside the same lock hold** as the import step, so nothing can land
between backup and import.

## Stage 4 plan: pause, import, verify (not yet run)

**Processes to pause, and how.** None of the loops below has a pause-sentinel; the designed
stop mechanism (per each script's own header comment) is "kill its pid to stop early," so that
is what this uses -- SIGTERM/SIGKILL to the *outer loop driver* only, never to an in-flight
`backfill_*.py`/`run_scoped_scrapers.py`/`unattended_apply_patches.py` child (killing a write
mid-save can tear the board per the VM3 runbook's own step-1 warning). The sequence:

1. Kill the 5 hand-started loop drivers (not their caffeinate wrappers' targets, not their
   current-iteration children): `unattended_sc_divorce.sh`, `unattended_comps_loop.sh`,
   `unattended_laptop_apply.sh`, `unattended_vm2_loop.sh`, `unattended_vm2_wake_loop.sh`. (This
   session already rehearsed this exact kill sequence once today and confirmed it safely stops
   each driver while letting its in-flight child finish and exit on its own, with no new
   iteration starting afterward. `unattended_laptop_apply.sh`'s driver did not respond to
   SIGTERM -- it was blocked in `wait` for its own child with no TERM trap set -- and needed
   SIGKILL; the other four responded to SIGTERM.)
2. Wait for every in-flight child (the current round's `backfill_sc_divorce.py`,
   `backfill_comps.py`, and any `unattended_apply_patches.py` already past the ssh-fetch step)
   to exit naturally.
3. The 3 cron-driven writers (`backfill_incarceration.py` SC+NC, `backfill_bop_federal.py`,
   `fill_gaston_rod_batch.py`, `sync_vm_patch_exports.py`, `run_sc_sos_entity.py`) are **not**
   disabled via crontab for this stage -- each already takes the board lock around its write
   (several with an explicit `--wait` of 600-1800s), so holding the lock for the backup+import
   window simply makes them queue, which is the same contention they already experience today
   from each other. Crontab is only touched in stage 5, and only with a shown diff first (see
   below) -- per the standing rule from the VM3 cutover that a peer relay is never enough
   authorization for a crontab edit, only the owner's own direct word is.
4. Any other session's manual one-off (e.g. today's `sync_vm1_patch_exports_manual`,
   `sync_vm3_patch_exports_manual2`) is waited out the same way, not killed -- it is not this
   session's process to stop.

**Import, under one continuous lock hold** (so the backup and the import see the identical
state, per the owner's instruction):

```bash
sh scripts/with_board_lock.sh board_db_cutover_mac --wait 1800 --max-runtime 3600 -- bash -c '
  set -e
  cp -R -c docs/ pre_boarddb_backup_<fresh-date>/
  env BOARD_DB=/Users/cashhigh/foreclosure-scraper/board.db .venv/bin/python3.12 scripts/board_db.py setup
'
```

`with_board_lock.sh` exports the lock token to the command, so `board_db.py setup`'s own
internal lock request (the pattern the VM3 runbook used, `with_board_lock.sh board_db_setup --
...`) is satisfied by the already-held outer lock rather than deadlocking or double-acquiring.

`setup` checks free disk, imports, checks the manifest row count against the import, then
compares every row file-vs-database (`--quick` would skip that; not using `--quick` here, same
as the VM3 cutover). Measured on this exact machine at 1,149,430 rows (`docs/BOARD_DB.md`):
8.5 min import + 2.1 min compare, ~750MB peak. The Mac's board today is close to that size
(1,008,840 rows as of 19:00 UTC 12/21), so expect a broadly similar window, likely a touch
faster. `setup` refuses to overwrite a database that already has rows; `--force` would be
needed for a re-run, same guard as VM3's.

**Expected pause length**: roughly 15-25 minutes end to end (stop loops + wait for in-flight
children, call it 1-10 min depending on what is mid-round when this starts, + the ~11 min
setup). Every queued writer's own `--wait` budget (600-1800s) comfortably covers this.

**Rollback** (nothing is lost either way -- the backup and the original `docs/` files are both
untouched by `setup`, which only reads them):

1. Delete `/Users/cashhigh/foreclosure-scraper/board.db` (or whatever path stage 4 used).
2. If stage 5 already edited crontab, revert it to the lines shown and confirmed beforehand.
3. Restart the 5 unattended loops as before; nothing about them changes on rollback since they
   never touched the database path.
4. `docs/` was never rewritten by `setup`, so no restore from `pre_boarddb_backup_*/` should be
   needed in the ordinary case; it exists for the case where something else managed to write
   `docs/` directly during the window (verify `board_manifest.py --verify` first; only restore
   from backup if that fails and the live files are actually bad).

## Stage 5 plan: restart with BOARD_DB (not yet run)

**Correction to the original brief's "BOARD_DB and PATCH_EXPORT_DIR" instruction**: `docs/BOARD_DB.md`
is explicit that `PATCH_EXPORT_DIR` is for *spoke* machines (VMs that keep exporting patches
while also writing to their own local database) and should **not** be set on *the database
machine itself* ("or replays get re-exported"). The Mac is the hub here (the one place VM1's
and VM3's exported patches get replayed in via `sync_vm_patch_exports.py --merge`), not a spoke.
Setting `PATCH_EXPORT_DIR` on the Mac's own crontab would make every replayed VM1/VM3 patch
turn right back into a new local export file, pointless and possibly a feedback loop. Proposed
Mac crontab change (exact diff, to be shown and confirmed before any edit, per the standing
rule above):

```diff
+BOARD_DB=/Users/cashhigh/foreclosure-scraper/board.db
+
 0 2 * * * cd /Users/cashhigh/foreclosure-scraper && ... check_dorchester_gis.py ...
 */5 * * * * /bin/bash .../supervise_incarceration_backfill.sh
 */5 * * * * /bin/bash .../supervise_bop_federal_backfill.sh
 */5 * * * * /bin/bash .../supervise_verify_sweep_combined.sh
 */5 * * * * /bin/bash .../supervise_comps_verify.sh
 */10 * * * * /bin/bash .../supervise_gaston_rod_batch.sh
 0 */4 * * * cd ... && ... checkpoint_board_commit.py --wait 600 ...
-0 */3 * * * cd ... && BOARD_PATCH_ALLOW_LARGE=1 scripts/with_board_lock.sh sync_vm3_patch_exports --wait 1800 -- ... sync_vm_patch_exports.py ... --merge ...
+0 */3 * * * cd ... && scripts/with_board_lock.sh sync_vm3_patch_exports --wait 1800 -- ... sync_vm_patch_exports.py ... --merge ...
 0 */4 * * * cd ... && BOARD_PATCH_ALLOW_LARGE=1 SC_SOS_ENTITY_MAX=10 ... run_sc_sos_entity.py ...
+7 * * * * cd /Users/cashhigh/foreclosure-scraper && .venv/bin/python3 scripts/board_db.py status --alert-after 120 > /dev/null 2>> logs/SUPERVISOR_ALERTS.log
```

(`BOARD_PATCH_ALLOW_LARGE=1` becomes unneeded once a writer routes to the database -- that flag
only exists for the file board's large-source ceiling -- but leaving it is harmless; dropped
above only because it is genuinely dead weight once routed, not because it is unsafe to keep.)

The 5 hand-started unattended loops get `BOARD_DB=/Users/cashhigh/foreclosure-scraper/board.db`
in their own environment when restarted (no crontab involved for those -- they are plain
`nohup` invocations); no `PATCH_EXPORT_DIR` for the same reason as above.

After restart: `grep -c NotRoutedYet logs/*.log` should be 0; `BOARD_DB=... board_db.py status`
should show `unexported_writes` climbing and `bound_docs` matching this checkout's `docs/` path.

## Stage 6 plan: scheduled export (not yet run)

Reuses `scripts/board_db_publish.sh` as-is (already machine-agnostic, not VM3-specific):

```
*/60 * * * * opc sh scripts/board_db_publish.sh --every 60 -- <checkpoint_board_commit.py invocation>
```

adapted for the Mac's own existing 4-hourly git-push job: replace the standalone
`checkpoint_board_commit.py --wait 600` cron line with `board_db_publish.sh --every 240 --
.venv/bin/python3 scripts/checkpoint_board_commit.py --wait 600`, so the export (regenerates
`docs/listings_part_*.json.gz`, the detail sidecar, `run_meta.json`, the manifest -- measured
3.9 min at 1.15M rows, 1.3GB peak) runs immediately before the commit that pushes those exact
files, under one lock hold, and a failed/half-written export never gets committed. `board_highwater.json`
already exists on this checkout (confirmed, dated today), so the first export should not hit the
"missing highwater file forces a full load_board() just to count rows" memory trap documented in
`docs/BOARD_DB.md`.

This also answers "GitHub pushes and the dashboard stay current": the dashboard
(`assets.highwaymarketing.co`/VM1's board) is served from VM1's own separate board today per
the fleet audit, not directly from the Mac's `docs/`, so the Mac's export obligation is fully
satisfied by keeping the files `checkpoint_board_commit.py` pushes to GitHub current -- nothing
else currently reads the Mac's `docs/` live.

## Open for James

- Confirm the database path (`board.db` at repo root, matching VM3's `/home/opc/board.db`
  pattern) and the crontab diff above before stage 5.
- Decide the export cadence (60 min matches VM3; could be longer given the Mac board changes
  less per minute on average outside active backfill windows).
- Decide whether to keep `pre_boarddb_backup_20261221/` (and any later re-backup from stage 4)
  until a confident number of clean days have passed, same "wait until confident, then delete
  as a direct ask" pattern used for VM3's now-superseded files.
