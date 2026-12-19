# Runbook: switch VM3's comps rotation to the board database (spoke mode)

VM3 runs `scripts/supervise_comps_sweep.sh` -> `scripts/run_comps_sweep.sh` ->
`scripts/backfill_comps.py`, reading and writing its own local `docs/`. Today every save is a
full board rewrite, and nothing carries VM3's work back to the central board.

After this runbook:

* VM3's comps saves go to a local SQLite database (`BOARD_DB`): seconds per save, about 64 MB
  of memory, no full rewrite per save.
* Every save also drops a small patch file in `patch_export/` (`PATCH_EXPORT_DIR`). The Mac
  pulls those on a schedule and replays them into the central board with
  `sync_vm_patch_exports.py --merge` (one board write per sync, however many files).
* VM3's `docs/` files are rebuilt from the database at most once an hour by
  `scripts/board_db_publish.sh`, which then runs the pages-assets snapshot in the same locked
  job. assets.highwaymarketing.co keeps updating, and an hourly check raises an ALERT if
  `docs/` ever falls more than 2 hours behind the database.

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
* Asset hosting (confirmed): `pages-assets-caddy.service` serves a snapshot that
  `/etc/cron.d/pages-assets-snapshot` rsyncs out of this checkout's `docs/` every 20 minutes
  (`refresh_snapshot.sh`). With `BOARD_DB` on, `docs/` only changes when the database is
  exported, so step 5 moves that cron onto `board_db_publish.sh`. Without that step the site
  keeps "succeeding" while serving an older and older board. Note the exact line in that file
  now (`cat /etc/cron.d/pages-assets-snapshot`): you need its user and command in step 5 and
  in rollback.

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

Do 5a and 5b together: the moment comps writes go to the database, the asset snapshot has to
come from the export.

### 5a. Comps loop

```bash
crontab -e
```

Add these two lines at the top of the crontab (they apply to every job below them), and remove
the `#` from the supervisor line:

```
BOARD_DB=/home/opc/board.db
PATCH_EXPORT_DIR=/home/opc/foreclosure-scraper/patch_export
```

### 5b. Asset snapshot: export first, then snapshot, in one locked job

Edit `/etc/cron.d/pages-assets-snapshot` (as root). Keep the schedule, keep its snapshot
command exactly as it is, and put `board_db_publish.sh` in front of it. It must run as `opc`,
the user that owns the checkout and the board lock files; if the current line runs as root
because `refresh_snapshot.sh` needs root, stop and tell James before changing it.

```
BOARD_DB=/home/opc/board.db
BOARD_BACKUP_KEEP=1
*/20 * * * * opc sh /home/opc/foreclosure-scraper/scripts/board_db_publish.sh --every 60 -- <the existing refresh_snapshot.sh command> >> /home/opc/foreclosure-scraper/logs/board_db_publish.log 2>&1
```

What each run does:

1. Takes the board lock. Comps saves to the database are not blocked by the export itself, but
   `backfill_comps.py` also takes the board lock around its save, so a save may wait a few
   minutes once an hour while the export runs.
2. Exports the database to `docs/` if it has writes `docs/` lacks and the last export is at
   least 60 minutes old. Otherwise it skips the export (prints `skipped`). An export takes a
   few minutes at about 1 million rows and peaks around 1.3 GB of memory.
3. Runs the snapshot every time (every 20 minutes, as now, so `parcel_photos/` stays as fresh as
   today), but only if the export step did not fail. A failed or half-written export is never
   published.

Because the snapshot now runs inside the lock right after the export, it can no longer copy a
board that is halfway through being rewritten. Today's 20-minute rsync can, whenever it lands
during a comps save.

What it refreshes: the export rewrites `listings_part_*.json.gz`, `listings_detail.json.gz`, the
manifest and `run_meta.json`, the same files a comps save rewrites today. `listings_slim.json.gz`
and `detail_shards/` are only rebuilt by a full rescrape (`write_artifact()`), today and after
the switch alike, so nothing changes for them.

### 5c. Alert if the files ever stall

Add to opc's crontab:

```
7 * * * * cd /home/opc/foreclosure-scraper && .venv/bin/python3.12 scripts/board_db.py status --alert-after 120 > /dev/null 2>> logs/SUPERVISOR_ALERTS.log
```

It writes an `ALERT: docs/ is N database write(s) behind ...` line when the database has
writes that `docs/` has lacked for more than 2 hours: the publish job is failing, stuck on the
lock, or gone. Point whatever reads `SUPERVISOR_ALERTS.log` at it.

### 5d. Start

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
* `docs/` and `backups/` change at most once an hour (each export), not on every save. With
  `BOARD_BACKUP_KEEP=1` only one backup is kept. Delete older files in `backups/`.
* `tail logs/board_db_publish.log`: each run prints either `skipped` or an export line with
  `"written": true`, then the snapshot's own output. Within the first hour after a comps save,
  check assets.highwaymarketing.co serves the new snapshot.
* `BOARD_DB=/home/opc/board.db .venv/bin/python3.12 scripts/board_db.py status` shows
  `unexported_writes` (database writes not yet in `docs/`) and `files_exported_at`.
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

Between pulling the new `docs/` and `setup --force`, the publish job's export refuses (the
files changed outside the database) and it skips the snapshot, so the site keeps the last good
snapshot. That is expected; it clears once setup finishes. Comment out the publish line for the
refresh if you would rather not see the error in its log.

## Rollback

1. Comment out the supervisor line and stop the loop as in step 1.
2. Delete the `BOARD_DB=` line from the crontab. Keep `PATCH_EXPORT_DIR`: it is useful either
   way and is what was missing before. Put `/etc/cron.d/pages-assets-snapshot` back to the line
   you noted in step 0, and remove the 5c alert line.
3. Run the Mac sync once so the last patch files land centrally.
4. Refresh `docs/` from origin as in step 3 (VM3's files are the import-time snapshot), uncomment
   the supervisor, and delete `/home/opc/board.db`.

Nothing is lost: every database save also went out as a patch file.
