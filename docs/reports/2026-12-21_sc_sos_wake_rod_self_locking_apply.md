# SC SoS entity and Wake ROD apply steps now take their own board lock (t_9d562734)

Pattern from commit 392a174b4 (unattended_apply_patches.py). Ordinary board_lock() inside the apply step only, never across lookups. On the routed board this is the shared path.

## Changes
- `scripts/backfill_sc_sos_entity_http.py` `cmd_apply`: wraps `patch_existing_rows` in `board_lock(REPO, owner="sc_sos_backfill_apply", wait=--lock-wait)`. The "refusing: run under with_board_lock.sh" guard is removed. New `--lock-wait` (default 1800).
- `scripts/backfill_wake_rod.py` `cmd_apply_batch`: same, owner `wake_rod_backfill`, new `--lock-wait`. `cmd_apply` now spawns `apply-batch` directly instead of through `with_board_lock.sh`.
- `scripts/sc_sos_backfill_loop.sh`: outer `with_board_lock.sh` dropped from the apply call.
- Wake ROD's detached driver (`wake_rod_driver.py`, pid 10250) needed no edit. It spawns a fresh `backfill_wake_rod.py apply` per round, so the next apply round uses the new path. A batch applied at 21:16 under the old code was left to finish.
- The scripts are untracked in git, so there is no commit. No crontab change, no push.

## Tests
`tests/test_backfill_apply_self_locking.py`, 6 cases (SC SoS and Wake ROD, each): applies with no external lock, a real exclusive holder raises BoardLockBusy, a routed board creates no mutex dir. With `tests/test_unattended_apply_patches.py`: 9 passed.

## Live
- Bash loop text is parsed whole by `sh`, so editing it does not affect the running loop. I touched `var/sc_sos_loop.stop`, let the in-flight lookup round finish (loop exited 21:37:00, "stop file"), removed the stop file, and started a fresh loop (pid 29329). Its first round: "0 patches still pending", then a lookup. Nothing was interrupted.
- Live Wake `apply-batch` with an empty patch file on the real board: lock taken (owner wake_rod_backfill), `logs/.board.lock.shared` only, no `.board.lock` mutex dir. The empty file means no write and no read-back for this change. A real-row read-back is covered by the tmp-board tests.
- `board_db.py status` (venv python): board.db, 1,009,099 rows, write_seq 499.
- The first real SC SoS apply under the new path happens when the new loop next stages patches.
