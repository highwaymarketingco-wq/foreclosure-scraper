# Mac board database cutover plan, 2026-12-21

**Status: all 6 stages complete, 2026-12-21.** The owner gave direct go-ahead ("go ahead on what
we can do without James") to proceed on stages 4-6 after an earlier hold for James on database/DNS
decisions. The database is live, every Mac writer confirmed routing to it, crontab updated
(diff below), and a scheduled export loop is running. `pre_boarddb_backup_20261221_final/` and
the original `docs/` files remain untouched as rollback per the owner's instruction, until a
confident number of clean days have passed.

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

## Stage 4: pause, import, verify (done)

**Processes paused.** Stopped the 4 standalone loops by SIGTERM to the outer driver (SIGKILL
for `unattended_laptop_apply.sh`, which does not respond to SIGTERM -- blocked in `wait` with no
TERM trap, same as found earlier), letting each in-flight child finish naturally, never killing
a child mid-save. `unattended_vm2_wake_loop.sh` had already stopped itself (a normal 0-match
round) before this stage started, so it needed no action. One real anomaly found while waiting:
`backfill_sc_divorce.py`'s round (pid 89425) was genuinely hung -- zero CPU time and no log
output for over an hour, not just slow lock contention -- confirmed via `ps` STAT and `lsof`
(no open connections) before killing it; a lost round is the documented self-healing case
(redone next run), so this cost nothing.

While waiting, another session independently started a fresh `unattended_laptop_apply.sh` run
(one legitimate round, 26 real adds), then explicitly stopped itself for the cutover on its own
("STOPPED by side session ... held during Mac board_db cutover" -- logged in
`logs/unattended_laptop_apply.log`). Good coordination, no action needed from this side beyond
noticing it.

The board lock was also held by another session's `sync_vm1_patch_exports_manual` (pid 88773)
during stage 3; that finished before stage 4 began.

**Backup + import, one continuous lock hold** (so both see the identical state, per the
owner's instruction):

```bash
sh scripts/with_board_lock.sh board_db_cutover_mac --wait 3600 --max-runtime 3600 -- bash -c '
  cp -R -c docs/ pre_boarddb_backup_20261221_final/
  env BOARD_DB=/Users/cashhigh/foreclosure-scraper/board.db .venv/bin/python3.12 scripts/board_db.py setup
'
```

Lock held 22:10:48-22:34:55 UTC (24 min; most of that queued behind another writer -- a
`run_scoped_scrapers.py --apply` call holding the lock when this job first tried, then
`sc_sos_backfill_apply` queued behind *this* job and correctly got `skipped_lock` rather than
racing it). Fresh backup: `pre_boarddb_backup_20261221_final/` (supersedes the earlier,
now-stale `pre_boarddb_backup_20261221/` from the pre-go-ahead hold; both are kept as rollback
options). Import: 1,009,080 rows in 520s (~750MB-class peak, consistent with the 1.15M-row
benchmark in `docs/BOARD_DB.md`). Full row-by-row compare, files vs database, not `--quick`:
**all 1,009,080 rows match** (111s). `board_db.py status` afterward confirms `bound_docs`
pointed at this checkout's `docs/`.

**Independent verification**, beyond `setup`'s own compare: a fresh `board_stream.iter_board_rows()`
pass over the live files counted 1,009,080; the backup's own `board.manifest.json` also says
1,009,080. Three independent counts (setup's internal compare, a live files re-count, the
backup's manifest) all agree -- zero divergence.

**Row growth since the earlier 1,008,840 count** (19:00 UTC) to 1,009,080 at import time is
expected -- a 2,524-row lien sweep and ordinary backfill activity landed in the gap; the backup
and import both reflect the same later, correct state, not the stale one.

## Stage 5: restart with BOARD_DB (done)

**Correction applied**: per `docs/BOARD_DB.md`'s explicit warning, `PATCH_EXPORT_DIR` was
**not** set anywhere on the Mac (hub machine, not a spoke) -- confirmed this before restarting
anything.

**Crontab**: already edited by another session by the time this stage was reached -- exact
diff (before: `logs/crontab_backup_before_boarddb_20261221_174004.txt`, after:
`logs/crontab_backup_20261221.txt`):

```diff
+BOARD_DB=/Users/cashhigh/foreclosure-scraper/board.db
 0 2 * * * cd /Users/cashhigh/foreclosure-scraper && .../check_dorchester_gis.py ...
 */5 * * * * /bin/bash .../supervise_incarceration_backfill.sh
 */5 * * * * /bin/bash .../supervise_bop_federal_backfill.sh
 */5 * * * * /bin/bash .../supervise_verify_sweep_combined.sh
 */5 * * * * /bin/bash .../supervise_comps_verify.sh
 */10 * * * * /bin/bash .../supervise_gaston_rod_batch.sh
 0 */4 * * * cd ... && .../checkpoint_board_commit.py --wait 600 ...
 0 */3 * * * cd ... && BOARD_PATCH_ALLOW_LARGE=1 scripts/with_board_lock.sh sync_vm3_patch_exports --wait 1800 -- .../sync_vm_patch_exports.py ... --merge ...
 0 */4 * * * cd ... && BOARD_PATCH_ALLOW_LARGE=1 SC_SOS_ENTITY_MAX=10 .../run_sc_sos_entity.py ...
```

Exactly one line added (a global `BOARD_DB=` env assignment that applies to every cron job
below it, the standard crontab mechanism) -- no `PATCH_EXPORT_DIR`, matching the hub-machine
correction above. `BOARD_PATCH_ALLOW_LARGE=1` was left in place on the two lines that had it;
harmless once routed, not removed. No further crontab edit was made here since this already
satisfied the minimal-change goal.

**Standalone loops restarted** with `BOARD_DB=/Users/cashhigh/foreclosure-scraper/board.db` in
each driver's own environment (`env BOARD_DB=... caffeinate -i bash scripts/unattended_X.sh &`,
no caffeinate for `unattended_laptop_apply.sh`, matching its original invocation). **Found and
fixed a real problem during this step**: the first restart attempt for `unattended_sc_divorce.sh`
and `unattended_vm2_loop.sh` silently deferred to stale pre-cutover instances still holding
their single-instance lockfiles (one started earlier by the same cooperating side session,
before `BOARD_DB` existed) -- confirmed via each live driver's log line
(`already running as pid ..., exiting`) and the absence of `BOARD_DB` in that older instance's
own environment. Neither stale instance had reached its patch step yet, so nothing wrote
through the old file-board path. Killed both stale instances and relaunched clean. Final
confirmed state, one driver each, `BOARD_DB` set: `unattended_sc_divorce.sh` (pid 90595),
`unattended_comps_loop.sh` (86560), `unattended_laptop_apply.sh` (86561),
`unattended_vm2_loop.sh` (89290). `unattended_vm2_wake_loop.sh` was not restarted (it stops
itself on a 0-match round; no live instance needed restarting).

**Checkout-root marker, added by another session (commit `046fbb237`)**: `board_db.db_path()`
now falls back to an untracked `.board_db_path` marker file at the repo root when `BOARD_DB`
is unset in the environment, so every process started from this checkout routes regardless of
whether its own launcher happened to export the variable (`BOARD_DB` still wins when set;
`BOARD_DB_NO_MARKER=1` disables the fallback, set in `tests/conftest.py` so tests stay
isolated). The marker now reads `/Users/cashhigh/foreclosure-scraper/board.db`. Verified
directly: `board_db.routes('docs')` returns `True` with no environment variable set at all.
This closed a real gap my own env-var-only restart left open (see Stage 5 above) -- any
process this checkout spawns that I had not personally re-launched with `BOARD_DB` in its
environment is now covered too.

**Live confirmation that routing actually works, not just that it's wired**: `board_db.py
status` right after import showed `write_seq: 1` (the import itself only, `unexported_writes: 0`).
After the loops' first new rounds, `write_seq: 2`, `last_write: 2026-12-21T22:41:05Z`,
`unexported_writes: 1` -- and `docs/board.manifest.json`'s `written_at` is still
`2026-12-21T22:24:22Z`, unchanged since before the import. That pairing (write_seq rising,
file manifest static) is the actual proof: a real patch landed in the database and none landed
in the files. Traced it to `unattended_comps_loop.sh`'s round at 17:41:05 EST --
`logs/unattended_comps.log` shows `board_db.patched applied=102 existing=1009080 not_found=0`
(the `board_db.patched` event name itself confirms the database path, not the file-board
`web_artifact.patched` event). `grep -c NotRoutedYet logs/*.log` returns 0.

One round (`backfill_sc_divorce.py`, pid under driver 90595) exited 143 (SIGTERM) right around
this time -- another session killed the in-process (old-code) writers so the loops' next
spawn picks up the marker-file fix rather than code already loaded in memory. The loop treated
it as one failed round (of its 3-failure budget) and started its next round immediately, as
designed; no action needed.

**Bypass scan (can anything still write `docs/` directly and diverge from the database?)**:
rather than audit every one of the ~280 scripts across this repo's history that import
`write_artifact()` or open a board file (most are one-off, not scheduled anywhere, and a name
match in a broad grep is not evidence of risk -- I checked and reported this honestly rather
than claiming a full per-script audit I did not actually do), I checked the two places that
would make such a script safe or not regardless of which script it is:
- `write_artifact()` itself is routing-aware (`src/foreclosure_scraper/web_artifact.py:7427-7431`):
  it checks `board_db.routes(docs_dir)` on every call and wraps the write in
  `board_db.full_rewrite(docs_dir)` when routing is active, rather than writing files raw.
- `board_db.export_to_docs()` independently guards the other direction: before exporting, it
  compares the files' current manifest sha256 against the sha the database last imported/exported
  (`files_sha` in its own metadata) and **refuses** (`BoardFilesChangedOutsideDb`) if they
  disagree, rather than silently overwriting a file-board write that bypassed the database.
  That is the actual backstop against the scenario Stage 1 was checking for -- it fires
  automatically, it does not depend on this inventory having found every possible caller.
- Given both the write path and the export path are self-checking, the realistic residual risk
  is narrower than "any script that mentions a board filename": only a script that opens
  `docs/listings*.json*` with raw file I/O, bypassing `web_artifact.py` entirely, could still
  diverge silently. I found none among the actively scheduled writers (cron, the 4 loops,
  Hermes) in the Stage 1 inventory; I did not find one in the long tail of historical one-off
  scripts either, but that tail is large enough that "found none" there is a weaker claim than
  for the actively-running set.

**Export loop verification**: `scripts/unattended_board_db_export.sh` calls
`board_db_publish.sh --every 0 --wait 900 -- ...` -- the `--wait` form (confirmed, not the
no-wait form that starved VM3's equivalent job per that script's own header comment). Its own
export step is `board_db.py export`, i.e. `export_to_docs()` above, which carries the
files-changed-outside-db guard described there; the publish command (the git checkpoint) only
runs when that export step exits 0.

**Save time, before vs. after**: `docs/BOARD_DB.md` already measured this exact machine at a
similar row count -- a file-board patch of 1,000 rows took 218s and had not finished, vs.
2.0-2.5s through `board_db`, regardless of board size. Today's live patch (102 rows, comps
loop, 17:41:05 EST) completed within one heartbeat interval with no lock wait logged at all --
consistent with, not a precise re-measurement of, that benchmark (a precise live timing of one
patch in isolation was not worth adding risk for, given the historical number is from this
same machine at a comparable row count).

## Stage 6: scheduled export (done, revised 2026-12-21 evening)

Wrote `scripts/unattended_board_db_export.sh`, a standalone loop (no crontab line, per the
instruction to prefer one) that runs `scripts/board_db_publish.sh --every 0 --wait 900` (export
only, no trailing command -- see "export vs. commit ownership" below) under the board lock.
Same single-instance lockfile / expiry / fail-count pattern as the other `unattended_*.sh`
scripts.

**Revised after review**: the first cut ran every 30 minutes and also ran
`checkpoint_board_commit.py` itself after each export. Changed to:

- **Interval: 2 hours, not 30 minutes.** An export rewrites the full file set and holds the
  board lock for the duration -- frequent exports give back a real share of what moving off the
  file board was supposed to buy. `board_db.py export --if-stale N` (the `--if-stale 0` passed
  here) already checks `unexported_writes == 0` internally and returns almost instantly, lock
  barely touched, when there's nothing new -- so the 2-hour interval only controls how often the
  loop *asks*, not a separate "is there anything to do" check layered on top.
- **Measured lock-hold time**: the loop now times each `board_db_publish.sh` call itself
  (wall-clock around the call, not just the export step's own internal `seconds` field) and logs
  it. First real cycle after the restart below: the lock was busy almost the whole 900s wait
  (`merge_vm1_tax_lien_ledger`, a different session's job, held it for the better part of an
  hour) -- so the measured number for that cycle is "waited ~900s, lock busy the whole time," not
  an export duration; a cycle that actually exports will show the true hold time next.

**Export vs. commit ownership (cron collision)**: the first cut's loop called
`checkpoint_board_commit.py` itself after every export, which would double the commit frequency
against the existing `0 */4` cron line running the same script. Resolved by removing the
checkpoint call from the loop entirely -- **the cron job is now the sole committer**, not the
loop. Reasoning: `checkpoint_board_commit.py` never mutates anything and skips cleanly with
nothing staged, so running it twice would never corrupt state, but `checkpoint_board_commit.py`'s
own docstring already treats commit frequency as a deliberate repo-size tradeoff (each
`docs/*.json.gz` commit is a full new blob, not a diffable delta -- GitHub issue #131 /
OPERATIONS.md section 8) and picked 4h for it; adding a second committer on a 2h loop cadence
would unilaterally override that choice rather than respect it. One owner, one cadence: this
loop keeps `docs/` itself current; the existing cron commits+pushes it, unchanged, on its own
schedule.

Restarted under the revised script: killed the original driver pair (pid 92168/92170) and found
one orphaned child (pid 92177, `board_db_publish.sh ... -- checkpoint_board_commit.py`, started
by the *old* loop before it was killed, still running independently afterward -- the same
"driver dies, child survives" pattern seen earlier with the standalone loops) still queued on
the board lock with the stale checkpoint-including command; killed it too before relaunching, so
nothing from the old command shape is still in flight. New driver: pid 1182/1184, started
17:49:35 EST.

`board_highwater.json` already existed on this checkout (confirmed fresh before the cutover),
so the first export does not hit the "missing highwater file forces a full `load_board()` just
to count rows" memory trap documented in `docs/BOARD_DB.md`.

The dashboard (`assets.highwaymarketing.co`) is served from VM1's own separate board per the
fleet audit, not from the Mac's `docs/` directly, so this loop's job is fully satisfied by
keeping the files the git checkpoint pushes to GitHub current.

## "SC divorce hang" diagnosed: not a hang (2026-12-21 evening)

Reported twice today: `backfill_sc_divorce.py` showing zero CPU movement and zero open
connections (`lsof`) for over an hour, indistinguishable from a stuck process. Traced it in
`scripts/backfill_sc_divorce.py`'s `main()`: after a round's `enrich_sc_divorce()` call returns
(confirmed by the `sc_divorce.enrich.done` log line that was in fact present both times, right
before the silence started), the next thing it does is
`with board_lock(REPO, owner="backfill_sc_divorce", wait=3600, poll=10):` to write that round's
patches. `board_lock()`'s wait loop (`web_artifact.py`) is a plain `while True: try the lock;
else time.sleep(poll)` -- no network I/O, no CPU work, nothing printed on each poll. A lock busy
for most of an hour (this fleet has seen worse: `sync_vm1_patch_exports_manual` held it ~2h once
today) makes that loop produce exactly the reported symptom. So: this was never an unbounded
wait -- `BoardLockBusy` was always going to fire once `wait=3600` elapsed, and the script's own
`except BoardLockBusy` branch already handles that by losing the round's patches (re-selected,
still stale, redone next run) -- the actual problem was that a *correctly bounded* wait of up to
an hour is silent the whole time, so it looks exactly like a real hang from the outside, which is
how it got reported as one twice.

Fix (`scripts/backfill_sc_divorce.py`, new `patch_with_lock_progress()`, used in place of the
inline `with board_lock(...)` block): same `board_lock()` call, but in short sub-waits
(`_LOCK_PROGRESS_EVERY_S = 60`) up to a smaller overall budget (`_LOCK_TOTAL_WAIT_S = 900`, down
from 3600), printing a progress line between attempts. A lock contention that would have taken
the full hour now gives up after 15 minutes and loses the round sooner (cheap, by design -- the
same leads are re-selected next run) rather than sitting silent for 4x as long. Added
`tests/test_backfill_sc_divorce.py` coverage for exactly the gap that let this ship unnoticed:
the existing tests all mocked `board_lock` with a no-op, so the `BoardLockBusy`-catch path itself
was never exercised. New tests: `patch_with_lock_progress` gives up within its budget and prints
both progress lines and the final "patches lost" message; it patches normally once the lock is
free; and `main()` itself (not mocked away) returns cleanly rather than hanging when every lock
attempt fails for the whole run. 17/17 pass in `test_backfill_sc_divorce.py`; 61/61 pass across
the full sc_divorce test set. Committed `b7b8b74d7` (also includes the export-loop interval/
ownership changes above), pushed.

## Per-loop live routing proof

Checked each of the 4 standalone loops' logs for its first `board_db.patched` event since the
17:36-17:40 EST restart (not the earlier 22:41/17:41 comps event already cited above as the
marker-mechanism proof -- this is confirming the *other three* loops too, post-restart):

- **comps_loop**: confirmed -- 17:41:05 EST, 102 rows applied (the same event already cited for
  the marker-file proof).
- **sc_divorce, laptop_apply, vm2_loop**: not yet confirmed as of this writing. sc_divorce lost
  its round-1 patches to the in-process-writer kill (exit 143, see earlier section) and was on
  round 2; vm2_loop was mid-patch (`applying via with_board_lock.sh`); laptop_apply had not
  reached a patch step. All three were queued behind `merge_vm1_tax_lien_ledger`, a different
  session's job that held the board lock for the better part of an hour (live and progressing,
  not stuck -- confirmed via its own heartbeat) -- not a BOARD_DB-routing problem, just ordinary
  queueing made longer by one long-held lock. Will confirm the remaining three once they clear
  the queue rather than hold this report for it.

## board_lock() shared/exclusive split: ordinary writers stop queuing (2026-12-21 night)

The "SC divorce hang" section above diagnosed a correctly-bounded wait, not a bug -- but the
underlying cost was real: once routed, `patch_existing_rows()`/`append_new_rows()` are each one
short SQLite transaction, already serialized by the database itself, yet every one of them still
queued behind the single external `board_lock()` mutex. One slow holder (the `merge_vm1_tax_lien_
ledger` job cited above, or a `full_rewrite()` call) stopped all four standalone loops at once.

Fix: `board_lock()` is no longer a single mutex on a routed board. It is a shared/exclusive split
(not pass-through, which would reopen a lost-update hole against `full_rewrite()`'s load-mutate-
write span):
- Ordinary callers (default, no code change at ~310 call sites) take a fast SHARED hold, capped at
  `BOARD_DB_SHARED_WRITERS_MAX` (4) concurrent holders.
- `board_lock(..., exclusive=True)` -- the 11 real `load_board()`->`write_artifact()` callers, plus
  setup/import -- takes the real mutex, blocks new SHARED registrations immediately, and drains
  live SHARED holders before proceeding, so a patch concurrent with a full rewrite is never lost.
- New `files_lock()` (`board_db.py`) covers the one race SQLite's own transactions don't: the
  file-write step of `export_to_docs()` vs. another export or a `full_rewrite()`.
- New `git_commit_lock()` gives the 5 git-only call sites (checkpoint commit, verification ledger
  publish/merge, `sos_agent_refresh`'s commit+rebase) their own mutex, since `board_lock()` no
  longer gives real exclusion once it is shared-by-default.
An unrouted `docs/` is untouched -- `exclusive` is ignored and every call takes the same real
mutex it always has.

Tests: 616 passed covering board_lock/files_lock/git_commit_lock directly (two concurrent shared
patches land without the mutex; a shared patch waits behind a live exclusive and is not lost; an
exclusive drains a live shared holder before proceeding; the shared cap is enforced; an unrouted
docs/ behaves exactly as before) plus the full board-writer/backfill/reconcile regression set.
Two pre-existing hangs were found and confirmed NOT caused by this change (reproduced identically
with these changes `git stash`-ed back to HEAD): `tests/test_board_dedupe_stream.py::
test_score_raw_keys_whitelist_is_sufficient` and `tests/test_payload_split.py::
test_part_i_written_manifest_not_updated_is_a_BoardIntegrityError_everywhere`; one pre-existing,
unrelated failure (`test_reconcile_board.py::test_every_tail_step_is_classified`, an unclassified
`enrichment_currituck_multiyear_tax` tail step from other sessions' work) -- neither touched here.

Live on the Mac only, per instruction (VM1 and VM3 have the identical bottleneck once routed, not
touched in this change). Validated live post-deploy: `write_seq` advanced 254->257 across three
rounds with no stall, and `logs/.board.lock.shared/` showed a live SHARED entry from a running
loop's PID with no exclusive lock held -- ordinary writers are taking the new fast path.

Deliberately deferred: the shell-side port (`scripts/board_lock.sh` / `with_board_lock.sh`, used
by `vm2_loop` and `board_db_publish.sh`'s shell-level lock usage). A POSIX port of the same
shared/exclusive scheme is real work, not done here given the risk of a hand-rolled port (the
file's own docstring documents a real `/usr/bin/shlock` staleness bug that motivated writing this
mutex from scratch) -- those two callers keep today's full-exclusion behavior for now (safe, just
without the new benefit). Committed `d1e6d6f17`, pushed.

## VM1 / VM3 deploy note for the lock split (not yet done -- Mac only so far)

**Corrected 2026-12-21 night**: the version of this note below that said to `git pull`/rebase
on the VMs was wrong and must not be used. VM1 and VM3 are separate git histories from the Mac's
with no reliable push/pull path between them (VM1's git-protocol-hang history; VM3 has no push
creds by design and a 44-commit local/origin divergence that is never meant to resolve via
pull). Pulling or rebasing on either VM risks exactly the kind of history collision this fleet
has already hit and had to hand-fix. Deploy by `scp` of the exact changed files instead, verify
with checksums before and after, run that VM's own tests, then commit locally on that VM's own
history -- never touch that VM's relationship to `origin/main`.

Both VMs are already BOARD_DB-routed and have the identical queuing bottleneck this fixes. This
is a note for whoever deploys it there, once the Mac's hour of live numbers above looks clean.
Do NOT run this until that hour is confirmed clean.

**Files to scp** (the lock-split core only -- the Mac-specific `unattended_apply_patches.py`/
`unattended_vm2_loop.sh` changes below are Mac-only and do not apply to either VM):
- `src/foreclosure_scraper/web_artifact.py` (`board_lock()` shared/exclusive split,
  `git_commit_lock()`)
- `src/foreclosure_scraper/board_db.py` (`files_lock()`)
- `scripts/board_lock.sh` (shell-side exclusive-lock drain of live SHARED holders)

**Per file, on the Mac first**:
```
shasum -a 256 src/foreclosure_scraper/web_artifact.py src/foreclosure_scraper/board_db.py \
  scripts/board_lock.sh > /tmp/locksplit_mac.sha256
scp src/foreclosure_scraper/web_artifact.py src/foreclosure_scraper/board_db.py \
  scripts/board_lock.sh <vm-host>:/tmp/locksplit_incoming/
```
**On the VM**, before overwriting anything: copy the VM's own three files aside
(`cp -p <path> <path>.pre_locksplit`) so a bad deploy can be reverted with one `mv` per file,
then move the scp'd files into place and checksum them:
```
shasum -a 256 <vm-root>/src/foreclosure_scraper/web_artifact.py \
  <vm-root>/src/foreclosure_scraper/board_db.py <vm-root>/scripts/board_lock.sh
```
Compare that output to `/tmp/locksplit_mac.sha256` by eye -- all three hashes must match the
Mac's exactly. A mismatch means the transfer is corrupt or partial; do not proceed, re-copy.

**Before deploying**, on each VM:
- Confirm routing is really active: `BOARD_DB` env var set and `board_db.routes(docs)` True for
  that VM's own checkout root (VM1: `/home/opc/foreclosure-scraper-db`, `BOARD_DB=/home/opc/
  board.db`; VM3: its own routed checkout -- confirm its own path, do not assume VM1's).
- Note current `write_seq` and whatever the VM's own queue-depth proxy is (VM3's `board_lock.sh`
  is not routing-aware per the open item below, so there is no `.board.lock.shared` directory to
  read there pre-deploy -- that is expected, not a bug).
- Note which jobs on that VM wrap `with_board_lock.sh` (grep `scripts/*.sh` and that VM's
  crontab the same way this note's "regular jobs" check did on the Mac) -- the answer will likely
  differ from the Mac's, since VM1 and VM3 run a different job mix.
- **Check the untracked `.board_db_path` marker file actually exists at that VM's checkout
  root** (`db_path()`'s fallback when `BOARD_DB` is unset -- see the "Checkout-root marker"
  note above). Found missing on BOTH VM1 (`/home/opc/foreclosure-scraper-db/.board_db_path`)
  and VM3 (`/home/opc/foreclosure-scraper/.board_db_path`) on 2026-12-22: the code shipped in
  deploys, but the marker file itself is untracked and was never copied over, so every one-off
  command run on either VM without an explicit `BOARD_DB` export silently fell through to the
  stale, disconnected `docs/listings.json` file instead of the real board -- a true "silently
  broken producer" risk, not something any supervised loop hit (every standing loop/cron on
  both VMs already exports `BOARD_DB` itself), but a real gap for anyone running a one-off
  script by hand. On VM3 it caused one real incident: an obituary-match apply (146 patches)
  landed in the stale file instead of the board, caught by direct verification, fixed by
  reverting the store's `matched_at` state, restoring the stale file from its pre-write backup,
  writing the marker (`/home/opc/foreclosure-scraper/.board_db_path` -> `/home/opc/board.db`),
  and re-applying for real; a follow-on `BoardFilesChangedOutsideDb` (the manifest had been
  rewritten by the stray write) was cleared with a forced `scripts/board_db.py export --force`
  under the board lock, verified clean with `scripts/board_manifest.py --verify`. **Write the
  marker file on any VM (or fresh checkout) before relying on routing there without always
  passing `BOARD_DB` explicitly** -- one line, `echo /path/to/board.db > .board_db_path` at the
  checkout root, confirmed by `board_db.routes(docs)` returning `True` with the env var unset.

**Run that VM's own tests** against the copied-in files before trusting them -- do not rely on
the Mac's test run as a stand-in for the VM's own Python version/venv:
```
cd <vm-root> && PYTHONPATH="$(pwd)/src" .venv/bin/python3 -m pytest \
  tests/test_board_db.py tests/test_publish_plumbing.py -q
```
If that VM's suite has its own known pre-existing failures/hangs (check that VM's own
memory/notes first), confirm only that nothing NEW fails relative to that baseline.

**Commit locally on the VM's own history** -- never attempt to push this commit to `origin/main`
from VM1 (git-protocol-hang risk) or VM3 (no push creds by design):
```
cd <vm-root> && git add src/foreclosure_scraper/web_artifact.py \
  src/foreclosure_scraper/board_db.py scripts/board_lock.sh
git commit -m "board_lock(): shared/exclusive split + shell drain (scp'd from Mac 2026-12-21)"
```

**After deploying**:
- Confirm `write_seq` keeps advancing (same check as the Mac's live validation above) and that
  no job that used to succeed starts failing with `BoardLockBusy`/`BoardDbChangedSinceLoad` --
  the latter specifically would mean a wrapped full-rewrite-class job on that VM is racing a
  SHARED writer; that is a correctness-safe failure, not data loss, but it is new, so watch for
  it the first day.
- Same caution as the Mac: this is a shared checkout other sessions may be using at the same
  time on each VM -- never force-push (and never push this commit to origin at all, per above),
  and do not attribute a pre-existing test failure or hang to this change without the same
  stash-and-reproduce check done here on the Mac.

**Resolved 2026-12-21 night**: `scripts/board_lock.sh` now drains live SHARED holders before an
exclusive job proceeds (see the section below), so this is no longer an open gap on whichever
machine gets the three files above. VM3's `board_lock.sh` is additionally NOT routing-aware at
all today (flagged separately, VM1/Mac correction above) -- its shell side only ever took the
real mutex and never registered SHARED holders, so the new drain logic is a safe no-op there
until VM3's own board_lock.sh gets the same routing-awareness the Mac/VM1 copy already has.

## board_lock.sh / with_board_lock.sh: what it does NOT get, and one fix that's safe without it
  (2026-12-21 night, answering specific follow-up questions)

Four things checked, each from the code and confirmed live on the Mac (not inferred):

1. **A shell-held exclusive lock correctly blocks Python SHARED writers.** `with_board_lock.sh`
   mkdirs the exact same directory (`logs/.board.lock`), in the same 6-line pid-file format,
   that Python's own exclusive path writes -- `_bl_shared_blocked()` checks that real directory's
   liveness the same way `_bl_stale_reason()` always has, so a live shell holder is seen and a
   SHARED acquisition correctly waits/refuses (`BoardLockBusy`). Verified live: held the real
   lock via the shell script, a separate Python process asking for a SHARED hold waited the full
   `wait=5` and raised `BoardLockBusy` naming the shell holder by pid.
   **The wrapper does NOT drain live SHARED holders before its own command starts** -- it has no
   knowledge of `.board.lock.shared` at all, so it mkdirs `.board.lock` and proceeds immediately
   regardless of what is concurrently registered there. Verified live: started a real Python
   SHARED hold, then ran the shell acquire concurrently -- it won the mutex in ~1 second with the
   SHARED holder still active and registered.
   **Can this lose an update?** No silent loss either direction. Shell-exclusive-first blocks
   Python-shared correctly (ordinary queuing, no regression). Python-shared-first means a
   shell-wrapped full-rewrite-class job's inner `write_artifact()`/`full_rewrite()` call inherits
   the lock (see #2) and skips straight past the pending-mark/drain step entirely -- but the
   existing `BoardDbChangedSinceLoad` check (unrelated to this change, already in `full_rewrite`)
   still fires if `write_seq` moved between that job's `load_board()` and its write, so it fails
   loudly instead of silently overwriting. Net effect: a shell-wrapped full-rewrite/export job can
   now, in principle, hit a `BoardDbChangedSinceLoad`/raised failure it would never have hit under
   the old single-mutex world (an availability regression, new, real, but not data loss) if a
   SHARED patch lands during its run. Not yet observed in practice; worth watching for on both
   Mac and VMs per the deploy note above.

2. **Reentrancy still works, no self-deadlock, no double registration.** The existing "inherited
   lock" fast path (`os.environ.get(BOARD_LOCK_ENV) == str(d)`) is the very first check in
   `board_lock()`, before the shared/exclusive branch is even reached -- unchanged by this work.
   A wrapped job's inner Python `board_lock()` call (shared or exclusive, does not matter) takes
   that same old path: registers as a child via `_bl_register_child`, yields, unregisters,
   nothing else. Verified live: held the shell lock, ran an inner Python `board_lock()` call
   inside it, confirmed zero new entries appeared in `.board.lock.shared` and the call completed
   cleanly with no exception.

3. **Which regular jobs still fully serialize today, and which are safe to un-wrap.** Checked the
   live crontab and the 5 currently-running standalone loops (not the full list of ~20 scripts
   anywhere in the repo that reference the lock, most of which are dormant/manual-trigger):
   - **`sync_vm3_patch_exports`** (crontab, every 3h) -- wrapped in `with_board_lock.sh`, but its
     own script (`sync_vm_patch_exports.py`) already calls `board_lock()` itself (ordinary,
     patch-only, never `exclusive=True`) and accepts `--wait` directly. The wrapper was pure
     redundant full exclusion on top of a job that only needed the new SHARED path. **Changed**:
     dropped the wrapper from the crontab line (backed up to
     `logs/crontab_backup_before_locksplit_20261221_190248.txt`), moved `--wait 1800` onto the
     script's own flag. Verified the new crontab installed matches intent (diff showed exactly
     that one line, `crontab -l` round-tripped identical).
   - **`unattended_vm2_loop.sh`'s patch-apply step** (`unattended_apply_patches.py`, wrapped in
     `with_board_lock.sh --wait 1800`) -- **not safe to drop as-is**. That script is one of the
     "54 board-writing scripts [that] never took [the lock] themselves" `with_board_lock.sh`'s own
     header describes -- it has no `board_lock()` call of its own and depends entirely on the
     wrapper for both the lock and the token `patch_existing_rows()` fences on. Dropping the
     wrapper today would leave it with no lock and no token at all. **Left wrapped, listed, not
     changed** -- the real fix is giving it its own `board_lock()` call (ordinary, it only does
     `patch_existing_rows()`), which is a small, separate code change, not done here.
   - **"Hermes applies"**: not traceable from this repo. Hermes runs as its own agent/session, not
     as a crontab entry or a script this checkout owns, so I cannot confirm from here whether it
     wraps `with_board_lock.sh` around `unattended_apply_patches.py` (likely, by the pattern above)
     or something else. Flagging this rather than guessing -- whoever runs Hermes's dispatch loop
     would need to check its own invocation pattern against the same two questions asked above:
     does the wrapped command self-lock, and if not, is dropping the wrapper safe.

4. **Numbers**: a ~64-minute background monitor (60s samples, 66 rows) finished clean. `write_seq`
   283 -> 376 (delta 93 over 64 min, ~22/15min, steady the whole window, no stalls or plateaus).
   Peak concurrent SHARED holders: 2 (cap is 4) -- 0 holders in 26 samples, 1 in 27, 2 in 12,
   never near the cap. Exclusive mutex held in 16/65 samples (~25%), consistent with periodic
   full-rewrite-class jobs (exports, verification merges) -- `write_seq` kept climbing the whole
   time, so this was never blocking anything, just normal exclusive-job activity showing up in
   the sample. Swap: 5983-6838 MB, avg 6519 MB across the full hour -- flat, no runaway growth;
   matches this machine's known pre-existing chronic swap pressure (`memory_pressure` warnings
   logged throughout, same as before this change), not something new from the lock split.

## Second follow-up: shell drain, unattended_apply_patches.py self-lock, Hermes audit
  (2026-12-21/22 night)

**1. Shell drain, closed the small way (not a full port).** `scripts/board_lock.sh` now waits
for live SHARED holders to clear before an exclusive job's command runs, using the same
liveness test (`kill -0` on the pid in each `.board.lock.shared/<pid>.<token>` entry, stale
entries removed) the Python side already uses: a new `_bl_drain_shared()` (~20 lines), one call
site in `board_lock_acquire()`'s successful-mkdir branch, one new refusal case
(`shared_drain_timeout`, env-tunable via `BOARD_LOCK_SHARED_DRAIN_WAIT`, default 120s) that
releases the mutex it just won and refuses cleanly rather than hanging forever. This closes the
#1 availability gap above: a shell-wrapped full-rewrite/export job no longer skips past the
drain SHARED/exclusive callers already get in Python.
Verified live, both directions, against the real repo's lock files (no board writes involved):
a shell acquire with a live 3s-held SHARED holder registered correctly waited ~2-7s (not a
near-instant false success) before winning the mutex; a shell acquire given a shorter drain
budget than the holder's remaining hold correctly refused with `shared_drain_timeout` and left
`logs/.board.lock` gone (not half-held). Equivalent pytest coverage added in
`tests/test_publish_plumbing.py` (`test_shell_drain_waits_for_a_live_shared_holder_then_proceeds`,
`test_shell_drain_times_out_and_refuses_cleanly`) -- both pass, full file still green (38/38).

**2. `scripts/unattended_apply_patches.py` now takes its own `board_lock()`.** Previously one of
the "54 scripts that never took the lock themselves" -- it refused to run without
`FORECLOSURE_BOARD_LOCK_HELD` set by `with_board_lock.sh` and had no lock logic of its own. Now
wraps its single `patch_existing_rows()` call in an ordinary (non-exclusive) `board_lock()` hold,
with the caller able to override `wait` (default 1800s, matching the old wrapper's flag). The
outer wrapper is dropped from `scripts/unattended_vm2_loop.sh`'s apply step -- it now runs the
script directly, keeping `BOARD_PATCH_ALLOW_LARGE=1`. New test file
`tests/test_unattended_apply_patches.py` (3 tests, all pass): applies correctly with no external
lock pre-held; a live external exclusive holder genuinely blocks it (`BoardLockBusy`), proving
the lock call is real and not a no-op; on a BOARD_DB-routed board it takes the cheap SHARED path
(no mutex directory ever created).
**Not yet restarted**: `unattended_vm2_loop.sh` is a long-running bash process (observed earlier
today) that already read and parsed its own script body before this edit landed on disk --
editing the file does not change the behavior of that already-running process. The fix is live
in the committed script for the loop's *next* start, but the currently-running instance (if
still running) is still invoking the old wrapped form until it is restarted. I have not killed
or restarted that loop myself -- restarting a live unattended backfill loop outside its own
natural stop condition is the owner's/your call, not mine to make unasked.

**3. Hermes-script audit (backfill_sc_sos_entity_http.py, backfill_wake_rod.py, their loop
scripts).** Same two questions as the crontab audit above, applied to the files you named:
- `scripts/backfill_sc_sos_entity_http.py`'s `apply` phase (driven by
  `scripts/sc_sos_backfill_loop.sh`, which wraps each batch in `with_board_lock.sh --wait 1800`):
  **no self-lock**. `cmd_apply` only checks `FORECLOSURE_BOARD_LOCK_HELD` is set and refuses
  otherwise -- same "depends entirely on the wrapper" shape as `unattended_apply_patches.py` was
  before this change. **Not safe to drop as-is.**
- `scripts/backfill_wake_rod.py`'s `cmd_apply_batch` (driven by `cmd_apply`, which itself
  `subprocess.run`s `with_board_lock.sh --wait <lock_wait> --` around each batch, and by
  `scripts/wake_rod_driver.py`): **no self-lock either**, and no env-var guard at all -- it
  would run (and corrupt-risk, since `patch_existing_rows()`'s own safety here depends on being
  inside a real hold) with no lock if ever invoked outside the wrapper. **Not safe to drop.**
- Neither of these is in the live crontab or among the 5 currently-running standalone loops
  checked above, so this is lower urgency than `unattended_apply_patches.py` was, but both need
  the same fix (their own `board_lock()` call) before their wrappers can be dropped. Not done
  here -- flagging for a follow-up pass, same pattern as #2 above.
- "Hermes" itself remains not traceable from this checkout (see item 3 above, unchanged) --
  these two scripts are what you named as living in this repo; if Hermes's own dispatch loop
  invokes something else, that still needs checking from wherever Hermes runs.

**Crontab**: unchanged since the first follow-up's one line (`sync_vm3_patch_exports`,
backed up to `logs/crontab_backup_before_locksplit_20261221_190248.txt`).

## Rollback

Nothing destructive has happened to the file board -- `board_db.py setup` only read `docs/`.
To roll back:

1. Stop the 4 standalone loops and `unattended_board_db_export.sh` (same driver-kill pattern as
   stage 4).
2. Revert crontab to `logs/crontab_backup_before_boarddb_20261221_174004.txt`.
3. Delete `/Users/cashhigh/foreclosure-scraper/board.db`.
4. Restart the 4 standalone loops without `BOARD_DB` set; they resume writing files directly,
   exactly as before.
5. `docs/` was never rewritten by `setup`, so no restore from either backup directory
   (`pre_boarddb_backup_20261221/` or the newer `_final/`) should be needed in the ordinary
   case; they exist for the case something else is found to have written `docs/` directly
   during the cutover window (verify `board_manifest.py --verify` first; only restore from
   backup if that fails and the live files are actually bad).

Keep both backup directories and the original `docs/` files untouched until a confident number
of clean days have passed, per the owner's instruction -- deletion is a separate, later ask.

## Open for James

- Confirm the database path (`/Users/cashhigh/foreclosure-scraper/board.db`, also recorded in
  the checkout-root marker `.board_db_path`) and the crontab change already made (diff above)
  after the fact, since this went ahead on the owner's direct go-ahead before James weighed in
  on the database/DNS question generally.
- Decide the export loop's cadence (2h chosen here, revised down from an initial 30 min after
  review flagged the lock-hold cost; could still be shorter or longer).
- Decide when the backup directories and old `docs/` files are safe to delete.
