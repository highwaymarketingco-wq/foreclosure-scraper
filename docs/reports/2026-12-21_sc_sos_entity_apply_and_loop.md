# SC SoS entity: apply of staged patches + detached loop (t_5358ae41), 18:25 EST 12/21

## Applied (through board.db, short transactions under the board lock, batches of 2,000)
- 11 apply batches ran; every one `written: true`, `not_found: 0`. Staged patches: 20,943, pending now 0.
- `applied` per batch summed 22,0xx rows because some patch keys match more than one row (duplicate_key_matches 12 in total); 20,943 patches matched 20,943 keys.
- Read-back from board.db: 21,022 rows now carry `raw.sc_sos_entity` (sample of 5 random rows: Greenville/Spartanburg/Lexington, found=1, matched_name and status present).
- `check` after apply: rows missing the field 82,635 -> 61,682 (board 1,009,080 rows). Distinct names still to look up: 41,888 (57,462 rows).
- `board_db.py status` write_seq rose 2 -> 115 over the run (other writers share it).
- The `check` line "rows_selected_that_already_have_answer: 4,220" are names answered after the last stage (or the 528 collision-skipped); the loop re-stages them next cycle. Not re-looked-up (lookup order skips answered names).

## Lookups
- results.jsonl: 1,007 names answered, 830 found (an earlier lookup process, pid 5354, `--max-names 1500`, is still running and was left alone; no two lookups run at once).
- Spend: about 0.0034 USD per solve, well under the 3 USD cap (estimate; check lookup summaries in logs).

## Detached loop
- Script `scripts/sc_sos_backfill_loop.sh`: apply pending (lock only for that, --wait 1800) -> lookup 150 names -> stage -> repeat. Skips lookup while another lookup runs. Resumable (results.jsonl, pending_patches.json).
- Log: `logs/sc_sos_backfill/loop.log`. Pidfile: `var/sc_sos_loop.pid` (24109 at start).
- Stop: `touch var/sc_sos_loop.stop` (exits at next cycle) or `kill $(cat var/sc_sos_loop.pid)`.
- Expiry: self-exits at 2026-12-28 19:00 EST (epoch 1798502400).
- Not done: remaining ~41.9K names at ~7/min is about 4 days. No crontab change, no push. Final board verification of later batches is in the loop log.
