# Wake NC ROD backfill over the checkHuman HTTP path: IN PROGRESS, resumable (2026-12-21)

Status: not finished. The run is partial and is built to be resumed. Numbers below are from the state files at the time of writing.

## Selection (real, streamed read-only, no full board load)
- Wake NC rows: 16,857, none with raw['rod'].
- 4,657 have no owner_name and cannot be searched.
- 94 share a dedupe_key with another pending row (patch_existing_rows would refuse them), so they are excluded and not counted as done.
- Selected: 12,106 rows, 7,198 distinct owner names (one lookup per name, applied to every row with that owner).

## Method
scripts/backfill_wake_rod.py (stages select, lookup, apply, status; state in docs/handoff/wake_rod_backfill/). One 2Captcha reCAPTCHA session (re-solved only if the session is lost), POST /web/checkHuman, accept, then the nc_tyler Self-Service search. Party names are matched with nc_chain.same_party. Business names that parse_owner() mangles ("FLATS AT 540") are searched as the full name. A failed, unreadable, session-lost or rate-limited lookup, or a truncated listing with no matching party, is stored as not_searched in results.jsonl and is never written to the board (retried up to 3 times, then parked). A clean negative is written only when the listing was complete. Pacing is 1.5 s between requests per session, 2 sessions, backoff 30 s doubling to 15 min on 429/503/403, stop after 8 consecutive failures. Largest owners first.

## Results at time of writing
{"target_rows":12106,"distinct_names":7198,"names":{"never_tried":6107,"ok":1080,"not_searched":11},"rows_with_finished_lookup":5975,"rows_applied":4500}
- Board writes: one scripts/with_board_lock.sh hold per batch (1,500 and 3,000 rows), each a single patch_existing_rows pass. First batch: 1,500 patches, 1,500 matched, 1,500 applied, 0 not found, 0 unsafe identity, count 1,008,840 before and after. board_manifest.py --verify after it: ok.
- 2Captcha spend so far: balance 18.64583 at the first dry run, 18.52123 now, far under the $3 cap.
- Cost per lookup session about $0.003; the real cost is time. The board lock is heavily contended by other writers (waits of 15 to 25 minutes per batch), and lookups run at roughly 19 names per minute for the large owners.

## Not done
- About 6,100 names were still never tried. Estimated several more hours at the current pace.
- Final before/after board_manifest.py --verify and the second-pass proof (select must return only unfinished and parked rows, zero finished rows). The select stage already excludes rows that have raw['rod'] and rows in applied.jsonl, and tests/test_backfill_wake_rod.py::test_second_pass_selects_zero_finished_rows covers it, but it has not been run against the finished board.
- A name-only match for a common name is not evidence of a lien on that parcel (unchanged from the probe report).

## Resume
```
.venv/bin/python scripts/backfill_wake_rod.py lookup --max-names 100000 --gap 1.5 --shard 0/2   # and 1/2, in two terminals
.venv/bin/python scripts/backfill_wake_rod.py apply --batch 3000 --lock-wait 10800
.venv/bin/python scripts/backfill_wake_rod.py select --dry-run   # second pass: finished rows must not appear
.venv/bin/python scripts/board_manifest.py --verify
```
Tests: .venv/bin/python -m pytest -q tests/test_backfill_wake_rod.py (10 passed).

## Continuation (hermes t_7d91be6b, 2026-12-21 18:05 EST)
- Read-back on the board database (board.db, sqlite read-only): 16,857 Wake NC rows, 4,500 with raw['rod'] (all source generic_rod). This equals applied.jsonl (4,500). The earlier "about 7,500 applied" figure was wrong; 4,500 is the real count. The board_db write_seq was 2 at this point.
- Lookups finished by then: 1,891 of 7,198 names ok, 13 not_searched, 5,294 never tried; 6,786 rows have a finished lookup, so about 2,286 rows were waiting for an apply (not yet on the board).
- Spend: 2Captcha balance 18.4742 at the driver baseline, cap for this task 3.00 (driver stops at 3.00 below baseline).
- Found and killed a leftover shell loop (apply every 20 min, then a full apply once lookups ended) that would have raced the driver on batch_current.json.
- Now running detached: scripts/wake_rod_driver.py (pid in docs/handoff/wake_rod_backfill/driver.pid). It runs 2 lookup shards in 300-name rounds with no board lock, and starts one apply (3,000-row batch, each its own with_board_lock.sh hold, 30 min lock wait) when at least 1,500 rows are ready. It stops on the stop file, on 2026-12-28, at $3 spend, after 3 rounds with no progress, or when nothing is left. Applies were waiting on a heavily contended board lock at the time of writing, so applied is still 4,500 here.
- Stop: `touch docs/handoff/wake_rod_backfill/driver.stop` (the round ends within about a minute) or `kill $(cat docs/handoff/wake_rod_backfill/driver.pid)`.
- Check: `.venv/bin/python scripts/backfill_wake_rod.py status`, `tail docs/handoff/wake_rod_backfill/driver.log`, `.venv/bin/python scripts/board_db.py status` (write_seq rises with each apply).
- Not done: remaining lookups (about 5,300 names, roughly 4 hours at about 22 names per minute) and their applies; the second-pass select check. The select stage still reads docs/listings.json.gz, which lags the database until an export; the applied.jsonl exclusion covers that.
