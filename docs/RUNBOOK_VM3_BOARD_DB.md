# Runbook: switch VM3's comps rotation to the board database (spoke mode)

VM3 runs `scripts/supervise_comps_sweep.sh` -> `scripts/run_comps_sweep.sh` ->
`scripts/backfill_comps.py`, reading and writing its own local `docs/`. Today every save is a
full board rewrite, and nothing carries VM3's work back to the central board.

After this runbook:

* VM3's comps saves go to a local SQLite database (`BOARD_DB`): seconds per save, about 64 MB
  of memory, no full rewrite, no plain `listings.json` or backup copies.
* Every save also drops a small patch file in `patch_export/` (`PATCH_EXPORT_DIR`). The Mac
  pulls those on a schedule and replays them into the central board with
  `sync_vm_patch_exports.py --merge` (one board write per sync, however many files).
* VM3's `docs/` files stop changing. The database is VM3's board from then on.

`backfill_comps.py` needs no code changes: it reads through `iter_board_rows_with_detail()` and
writes through `patch_existing_rows()`, and both route to the database when `BOARD_DB` is set.
See `docs/BOARD_DB.md` for how the database works and what was measured.

Paths below assume the checkout is `/home/opc/foreclosure-scraper`. If VM3's user or path
differs, change them everywhere, including the crontab lines (cron does not expand `~` or
`$HOME` in variable lines).

Expected downtime for the comps loop: about 30 minutes, most of it the import.

## 0. Before you start

On VM3:

```bash
cd /home/opc/foreclosure-scraper && df -h . && free -g && crontab -l
```

* Disk: the database is about 7 GB and the import briefly needs about double. VM3 has plenty.
* `crontab -l`: list every job. Any other job on VM3 that writes the board will, once
  `BOARD_DB` is set, either go to the database (if it uses `patch_existing_rows`,
  `append_new_rows` or `load_board` + `write_artifact`) or refuse with `NotRoutedYet` (if it
  writes board files directly). Both are safe. Note which jobs those are.
* If the asset hosting on VM3 serves files out of this checkout's `docs/`, those files freeze
  at the import snapshot after the switch. Check what directory it serves.

## 1. Stop the comps loop cleanly

Comment out the supervisor so it does not relaunch the loop mid-switch:

```bash
crontab -e     # put a # in front of the supervise_comps_sweep.sh line, save
```

Stop the outer loop, then let any in-flight `backfill_comps.py` finish its save (killing it
mid-write can tear the board files):

```bash
pkill -f run_comps_sweep.sh; while pgrep -f backfill_comps.py >/dev/null; do sleep 10; done; echo stopped
```

## 2. Get VM3's unsynced work back to the central board

Anything VM3 saved since the last manual recovery is only in VM3's files. Capture it the same
way as the 83k recovery:

```bash
.venv/bin/python3.12 scripts/recover_vm_local_patches.py --dry-run
.venv/bin/python3.12 scripts/recover_vm_local_patches.py
```

It diffs the current board against VM3's git HEAD, so it will include the 83k already
recovered. Replaying those again is harmless (same values onto the same rows).

On the Mac, pull and replay it:

```bash
BOARD_PATCH_ALLOW_LARGE=1 .venv/bin/python scripts/sync_vm_patch_exports.py --vm-host opc@137.131.50.151 --vm-export-dir /home/opc/foreclosure-scraper/patch_export --merge
```

Add `--ssh-key <path>` if VM3 uses a different key than `~/.ssh/oracle_vm_correct`. Push a
board checkpoint the usual way once it lands.

## 3. Refresh VM3's board files from central

Start VM3 from the newest central board (985k rows today), not its own older copy, so the
rotation sees rows the other machines added. Code and board come from origin; nothing local
is needed any more because step 2 shipped it:

```bash
git fetch origin main && git checkout FETCH_HEAD -- docs src scripts tests pyproject.toml
.venv/bin/python3.12 scripts/board_manifest.py --verify
```

If VM3's checkout is in a state where that checkout is not safe, sort that out first: the only
requirement is that `docs/` holds one consistent, current board and `src/` has board_db.

## 4. Import into the database

```bash
sh scripts/with_board_lock.sh board_db_setup -- env BOARD_DB=/home/opc/board.db .venv/bin/python3.12 scripts/board_db.py setup
```

Run it from the checkout root: the database binds to that exact `docs/` path, and
`backfill_comps.py` uses the same one. It checks disk, imports (8.5 minutes on the Mac at
1.15M rows; a VM may be slower), checks the manifest count, then compares every row (about 2
minutes). It ends by printing the `export BOARD_DB=...` line. If it stops with an error,
nothing has been switched yet: fix it and rerun with `--force`.

```bash
BOARD_DB=/home/opc/board.db .venv/bin/python3.12 scripts/board_db.py status
```

`rows` should equal the manifest count and `bound_docs` should be
`/home/opc/foreclosure-scraper/docs`.

## 5. Turn it on and restart

```bash
crontab -e
```

Add these two lines at the top of the crontab (they apply to every job below them), and remove
the `#` from the supervisor line:

```
BOARD_DB=/home/opc/board.db
PATCH_EXPORT_DIR=/home/opc/foreclosure-scraper/patch_export
```

The supervisor starts the loop within 5 minutes, and `nohup` passes both variables down to
every `backfill_comps.py`. To start it right away instead:

```bash
BOARD_DB=/home/opc/board.db PATCH_EXPORT_DIR=/home/opc/foreclosure-scraper/patch_export bash scripts/supervise_comps_sweep.sh
```

## 6. Check it is working (first hour)

```bash
tail -f logs/comps_sweep_$(date +%Y%m%d).log
```

* Each iteration should end in a `patch_existing_rows: {...}` line seconds after its fetch
  finishes, with no `board write contention` or `REFUSING` lines.
* `ls patch_export/*.json | wc -l` grows by one per save that changed something.
* `ls -la docs/listings.json backups/` stops changing: saves no longer write the plain
  `listings.json` or a backup. Once you are happy, delete the leftover `docs/listings.json` and
  the old files in `backups/` to reclaim the ~14 GB.
* `grep -c NotRoutedYet logs/*.log` should be 0. If not, a job is writing board files directly:
  see "Rollback" or tell James which script.

## 7. Mac side: sync on a schedule

Run the step 2 sync command on the Mac on a schedule (every few hours is plenty). With
`--merge`, a sync costs one central board write no matter how many files VM3 produced. Do not
run two syncs against VM3 at the same time. Do not set `PATCH_EXPORT_DIR` on the Mac.

## 8. Measure

Before vs after, from the same logs:

```bash
grep -h "^=== " logs/comps_sweep_*.log | cut -c5-17 | sort | uniq -c | tail -48
```

iterations per hour (compare the last day before the switch with the first day after), and

```bash
grep -h "^patch_existing_rows:" logs/comps_sweep_$(date +%Y%m%d).log | grep -o "'applied': [0-9]*" | awk '{s+=$2} END {print s}'
```

rows written per day. Lock waits and write retries should drop to zero.

## Refreshing VM3's board later

VM3's database only knows the rows that existed at import. New rows added centrally, and comps
filled by VM2 on the central board, are not visible to it until a refresh. Weekly is plenty
while the backlog is this large. A refresh is steps 1 to 5 again, skipping the recovery in
step 2 (the patch files already carry everything) but still running the Mac sync before step 3,
and running setup with `--force`:

```bash
sh scripts/with_board_lock.sh board_db_setup -- env BOARD_DB=/home/opc/board.db .venv/bin/python3.12 scripts/board_db.py setup --force
```

Do not run `board_db.py export` on VM3. VM3 never publishes, and export refuses when the files
changed outside the database (they do on every refresh).

## Rollback

1. Comment out the supervisor line and stop the loop as in step 1.
2. Delete the `BOARD_DB=` line from the crontab. Keep `PATCH_EXPORT_DIR`: it is useful either
   way and is what was missing before.
3. Run the Mac sync once so the last patch files land centrally.
4. Refresh `docs/` from origin as in step 3 (VM3's files are the import-time snapshot), uncomment
   the supervisor, and delete `/home/opc/board.db`.

Nothing is lost: every database save also went out as a patch file.
