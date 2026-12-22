# Board database (board_db)

The board can live in a SQLite database instead of one giant JSON file. With it switched on,
a patch updates just the rows it names, in a fraction of a second, and several machines and
scripts can write at the same time. The dashboard files are regenerated from the database on a
schedule.

Nothing changes until you switch it on. With `BOARD_DB` unset every script behaves exactly as
before.

## Why

On the file board, every `patch_existing_rows()` or `append_new_rows()` call reads every row,
rewrites every row, backs up the whole board and re-gzips every part, while holding the one
board lock every machine queues on. Updating 1,000 rows costs the same as updating 1,000,000.
That is where the RAM ceilings, the `*_ALLOW_LARGE` flags, the lock waits and VM2's full disk
come from.

Measured on the repo's 637,669-row board (2026-11-29 snapshot), same 1,000-row patch:

| | file board | board_db |
|---|---|---|
| time | 218 s, and still not finished (see note) | 2.0 s |
| peak memory | about 1 GB | 64 MB |
| board lock | required, blocks every other writer | not needed |

Note on the file-board number: on this checkout (parts only, no plain `listings.json`, which
is what a fresh clone has) `patch_existing_rows()` rewrote every part and then failed in
`_count_guard_and_backup()` with `BoardIntegrityError`. It backs up the old board after the new
parts are already on disk, so the old parts no longer match the old manifest. The 218 s is the
time until that failure, so the true cost of a successful run is higher. On machines that keep
a plain `listings.json` the backup copies that file instead, which likely hides this. The
export path here backs up first, so it does not have the problem.

Full size, on the 2026-12-08 board from the partner handoff (1,149,430 rows; that upload
had no detail sidecar, so the test used empty detail rows):

| step | time | peak memory |
|---|---|---|
| `setup`: import | 8.5 min | about 750 MB |
| `setup`: compare every row, files vs database | 2.1 min | (same run) |
| patch 1,000 rows | 2.5 s | 64 MB |
| export to the dashboard files | 3.9 min | 1.3 GB |

The database is 6.3 GB. After patching 1,000 rows and exporting, all 1,149,430 rows of the
exported board matched the original exactly apart from those 1,000, and `verify_manifest`
passed. Patch time barely moved from the 637k board (2.0 s to 2.5 s): it no longer grows with
the board.

Disk. Every file-board write (and so every export) also leaves a plain `docs/listings.json`
(6.9 GB at this size) and a backup copy of the previous one in `backups/` (another 6.9 GB),
on top of the parts. On the database machine plan on the database plus about 14 GB for that.
This is likely most of what filled VM2. A machine that only ships patches to the database
machine needs none of it.

Memory trap. If `docs/board_highwater.json` is missing (it was not in the handoff upload),
`_count_guard_and_backup()` loads the entire board into memory just to count it: the first
export took 10 minutes and 4.6 GB instead of 3.9 minutes and 1.3 GB. The export writes the
file, so it only happens once, but a fresh checkout hits it on its first write.

## Switching it on (one machine first)

1. Pick a path for the database on a disk with room: 6.3 GB at 1.15M rows without detail,
   more with it, and the import briefly needs about double. `setup` checks this for you.

   ```bash
   export BOARD_DB=$HOME/board.db
   ```

2. Run the setup once, under the board lock so nothing writes the files mid-import:

   ```bash
   sh scripts/with_board_lock.sh board_db_setup -- env BOARD_DB=$BOARD_DB .venv/bin/python scripts/board_db.py setup
   ```

   It checks free disk, imports, then proves the database holds exactly what the files
   hold: the row count against the manifest, then every row compared one by one (`--quick`
   skips that). It refuses to overwrite a database that already has rows (`--force` to
   rebuild). Nothing uses the database until step 3, so deleting the file undoes it.
   Timings are under "Measured" above.

   The database records which `docs/` it came from. Only calls aimed at that `docs/` are
   routed to it. Scratch boards in temp dirs and tests keep using files.

3. Keep `BOARD_DB` set for every board job on that machine (put it in `.env` or the job's
   environment). Then:
   * `append_new_rows()` and `patch_existing_rows()` write to the database. No lock needed and
     no `*_ALLOW_LARGE` flags needed. Same arguments, same return values, same matching rules:
     the weak-identity refusals (`url:`, county-wide `addr:`, digits-only `case:`) come from the
     same `_is_weak_identity_key()` the file path uses, and `append_new_rows(sig_fn=...)` checks
     the caller's own signatures (a full scan, a minute or two at full size).
   * `load_board()`, `read_board_records()` and `board_stream.iter_board_rows*()` read from it.
   * `write_artifact()` (full rescrape) still writes the files, then re-syncs the database. It
     refuses if the database changed since that process loaded it, the same protection
     `BoardChangedSinceLoad` gives on files.

4. Publish to the dashboard on a schedule, not after every patch:

   ```bash
   sh scripts/with_board_lock.sh board_db_export -- env BOARD_DB=$BOARD_DB .venv/bin/python scripts/board_db.py export
   ```

   This regenerates `docs/listings_part_*.json.gz`, the detail sidecar, `run_meta.json` and the
   manifest from the database in one streamed pass (3.9 minutes at 1.15M rows).

   For cron, `scripts/board_db_publish.sh --every 60 -- <publish command>` does this under the
   lock, skips the export when `docs/` is already current or was exported recently, and then
   runs the publish command (an rsync, a git checkpoint) only if the export did not fail.
   Anything that serves or copies `docs/` must go through it: with `BOARD_DB` on, `docs/`
   changes only when exported.

5. Check on it any time:

   ```bash
   BOARD_DB=$BOARD_DB .venv/bin/python scripts/board_db.py status
   ```

   `unexported_writes` is how many database writes `docs/` lacks. `--alert-after MINUTES` exits 1
   with an ALERT line once `docs/` has been behind for longer than that, for a cron alert.

## Other machines

SQLite is one file on one machine. Two ways to bring the VMs and laptops in:

* **Now, no new infrastructure:** the VMs keep exporting patches with `PATCH_EXPORT_DIR`
  (already supported), and the database machine runs the existing
  `scripts/sync_vm_patch_exports.py` with `BOARD_DB` set. Its replay calls
  `patch_existing_rows()`, so each export file now goes to the database in seconds instead of
  costing a full board rewrite, and one machine can absorb the whole fleet's output
  (`test_vm_patch_export_replays_into_the_database` runs exactly this path). Do not set
  `PATCH_EXPORT_DIR` on the database machine itself, or replays get re-exported.
* **Spoke mode:** a VM can run its own database for its own jobs and keep `PATCH_EXPORT_DIR`
  set: the export happens before the database route, so its patches still flow to the central
  board. Replay with `sync_vm_patch_exports.py --merge` so many small export files cost one
  central board write. Step by step for VM3's comps rotation: `docs/RUNBOOK_VM3_BOARD_DB.md`.
* **Next step:** the same module on Postgres (VM1), so every machine writes directly. The
  routing, tests and contracts stay the same; only the connection layer changes.

**Deploying a code change to a VM's board_db.py / web_artifact.py (2026-12-22).** A VM's copy
is not the Mac's: VM1's `/home/opc/foreclosure-scraper-db` is a plain snapshot, not a git repo,
pinned to the commit its own `DEPLOYED_FROM_ORIGIN_COMMIT` file names (and its `web_artifact.py`
can be an older copy — it once had no `exclusive=` kwarg on `board_lock()` at all); VM3's
`/home/opc/foreclosure-scraper` is a real git repo with its own local-only commits diverged from
origin. A blind whole-file `scp` overwrite broke `append_new_rows` on both the day this was
written (a newer Mac-only `tax_ingest_guard` import neither VM had). **Deploy a surgical patch
against each VM's own existing file instead** (`git diff <base>^ <base> -- <file> | ... git apply`
against the VM's copy, or hand-extract just the new lines for a file whose tail already diverges,
such as a test file with a different pre-existing test count per host) — never a whole-file
overwrite — **and run that VM's own test suite afterward** before trusting the deploy.

## What is stored

One row per listing: the exact published record as JSON (lazy detail included), plus indexed
copies of `dedupe_key`, state, county, source and parcel_id. Same-property signatures used for
append dedupe live in their own indexed table. `raw.fema_disaster` is stored once per distinct
value: 175 distinct values were about 29% of all board bytes.

Because it is a database, coverage questions are queries instead of 3-minute file scans, for
example:

```sql
SELECT county, count(*) AS rows,
       sum(json_extract(doc, '$.living_sqft') IS NOT NULL) AS has_sqft
FROM listings GROUP BY county ORDER BY rows DESC;
```

## Not done yet

* The ~140 scripts that use `load_board()` then `write_artifact()` still do a full rewrite.
  They work with the database switched on (it re-syncs afterwards), but they are as slow as
  before. Converting the hot ones to `patch_existing_rows()` is the next speed-up.
* Scripts that write `docs/listings.json` themselves and then call `reseal_board()` (17 of
  them today: `enrich_zip_codes.py`, `flood_zone_batch.py`, `enrich_batch.py`,
  `patch_owner_mailing.py`, `title_search_pipeline.py` and others; `grep -l reseal_board scripts/`)
  bypass the save functions entirely. Aimed at the database's `docs/`, `reseal_board()` now
  refuses, so they stop with a clear error instead of having their edits erased by the next
  export. Moving each onto `patch_existing_rows()` is part of the migration.
* Seven more scripts skip even `reseal_board()` and call `write_parts()` / `write_manifest()`
  themselves: `backfill_lincoln_pin_parcel_id.py`, `backfill_newberry_qpaybill_parcel_id.py`,
  `backfill_greene_parno_altparno.py`, `fix_amount_owed_collision_targets.py`,
  `repair_dedupe_key_collision.py`, `repair_deed_ref_bound_sibling_positions.py`,
  `repair_multiyear_tax_sibling_positions.py`. Both functions now refuse on the database's
  `docs/` unless called by the export or a full `write_artifact()`, so these stop with a clear
  error too.
* A job that runs WITHOUT `BOARD_DB` on the database machine cannot be stopped by any of the
  above, because to it the files are just files. The export catches it afterwards instead: the
  database remembers a fingerprint of the manifest it last imported or exported, and refuses
  to export over files that changed since (`BoardFilesChangedOutsideDb`), naming what to do.
  `export --force` overwrites anyway.
* `merge_duplicate_rows()` and `delete_rows()` are not routed yet. Aimed at the database's
  `docs/` they refuse with a clear error rather than edit files the next export would
  overwrite. To run one: export, run it with `BOARD_DB` unset, then re-import.
* The mobile slim payload is carried forward on export, as it already is on every streaming
  write; a full `write_artifact()` refreshes it.
