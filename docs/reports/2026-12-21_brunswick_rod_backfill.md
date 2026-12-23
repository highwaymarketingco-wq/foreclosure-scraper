# Brunswick NC ROD backfill: 7,971 of 8,868 rows applied, host went unreachable, task t_5af9889c

Status at hand-off (2026-12-21 18:35): loop running, NOT finished. Cost so far $0.00 (free Gemini OCR clears the gate; 2Captcha untouched, 0 of the $3 cap).

## Done this run
- Added `apply`/`apply-batch` (own short `with_board_lock.sh` hold per batch) and `--shard/--max-minutes/--gap` to `scripts/backfill_brunswick_rod.py`; added `scripts/brunswick_rod_driver.py` (copy of the Wake driver: 2 lookup shards, apply when >=1500 rows are ready).
- Re-selected on the board db: 8,868 rows, 5,306 distinct names (the 7,077 in the inventory is a gap-matrix count; 79 shared-key rows skipped). Rows with `raw['rod']` are never re-selected; the applied `screened_none_found` stamp keeps clean negatives out of the next selection.
- Lookup throughput: about 4 s per name per shard (8 searches each), so roughly 3 hours for all names with 2 shards.
- Applied so far: 1,861 rows, 0 not_found, written=True. Read-back via board_stream: 15 of the first 15 carry `raw.rod` with platform `brunswick_rod_http`.
- Not-searched names (errors, truncated with no matching party) are never written; retried up to 3 times then parked.

## Control
- Log: `docs/handoff/brunswick_rod_backfill/driver.log` (also driver_apply.log, driver_lookup{0,1}.log)
- Status: `.venv/bin/python scripts/backfill_brunswick_rod.py status`
- Stop: `touch docs/handoff/brunswick_rod_backfill/driver.stop` (or `kill $(cat .../driver.pid)`). Expires 2026-12-28.
- Resume after a stop: `.venv/bin/python scripts/brunswick_rod_driver.py --detach`
- Caveats: only page 1 (10 rows) per search is read (truncated names flagged); common names can match other people.

## Final (2026-12-21 21:05)
- Applied to the board db: 7,971 of 8,868 selected rows (7,250 in the loop, plus 721 submitted in a last apply; the board reported 720 written, 1 identity-skipped), 0 not_found. All under per-batch locks.
- Remaining: 486 names never tried, 192 names not_searched (timeouts). About 897 rows.
- Stop reason: at 20:49 brunswick-live.inttek.net began timing out on every request (roughly 8/8 searches errored per name), the driver hit its "3 rounds without progress" guard and exited. At 21:05 the host still returns no response (curl http 000 after 20 s) while google.com and rodrecords.wake.gov answer, so it looks like an IP-level block after about 35,000 requests, not a gate failure. Errors were never written as negatives.
- Spend: $0 on this path.
- To finish: when the host answers again, `.venv/bin/python scripts/brunswick_rod_driver.py --detach` (resumes; only unfinished names). Consider a slower gap (1.5 s) or a different egress IP.
