# SC SoS entity backfill (t_a5fdd1a1): status at 17:30 EST 12/21

**Not finished.** Lookups run and results are staged. Nothing is written to the board yet.

## Built
- `src/foreclosure_scraper/sc_sos_backfill.py`, `scripts/backfill_sc_sos_entity_http.py` (select, lookup, stage, apply, check), `tests/test_sc_sos_backfill.py` (12 pass).
- Cascade fix in `sc_sos_entity_http.py`: a rate-limit response now waits and retries the same search with the same token instead of buying a new solve. A truncated result page is recorded as not searched, never as "no record".
- Selection takes only rows still missing the field, grouped by distinct name, most rows first.

## Numbers (live)
- Names looked up: 575 attempted, 575 answered, 0 not searched, 496 found, 30 distress names; 14,580 rows covered.
- 29 solves for the last run (18 solves for 350 names in the prior stretch), 11 rate-limit waits, 0 wasted solves. Old run: 32 of 38 solves wasted. Spend is well under $0.10 against the $3 cap.
- Pace about 7 names per minute. Remaining 42,245 names (about 60,800 rows) is roughly 4 days at this pace, so the full queue is a multi-day job.
- Board before: manifest verify ok, 1,008,840 rows, 82,635 rows missing the field across 42,877 names.
- Staged: 20,943 patches ready (528 skipped for key collision).
- `check` shows 21,810 selected rows already answered in the store (these are the staged ones, not yet on the board). The "second pass selects zero finished rows" proof must be run after apply.

## Blocked: apply
`apply` waited 25 minutes under `with_board_lock.sh` and was refused: other writers held the lock (fill_gaston_rod_batch, then board_db_cutover_mac). The Mac board DB cutover is in progress (`board.db` now exists). After it, writes need `BOARD_DB` set. I did not run apply against the old docs/ path.

## Remaining
1. After the cutover clears: `BOARD_DB=<path> sh scripts/with_board_lock.sh sc_sos_backfill_apply --wait 600 -- .venv/bin/python scripts/backfill_sc_sos_entity_http.py apply --batch 2000`, repeated until pending is empty. `apply` calls `patch_existing_rows` with `docs_dir=docs`; check it routes via BOARD_DB.
2. `board_manifest.py --verify`, then `check` must show 0 selected rows that are finished.
3. Keep `lookup --max-names N` running; it resumes from `logs/sc_sos_backfill/results.jsonl`.
