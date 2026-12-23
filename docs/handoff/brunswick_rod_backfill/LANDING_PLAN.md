# Brunswick NC ROD backfill: final report and bind classification (t_6a3c7eb0, 2026-12-23 07:40)
Driver finished (log 2026-12-23 06:07 'nothing left to look up or apply'; no pid file; no process).
Status: target_rows 8868, distinct_names 5306, ok 5132, not_searched 174 (parked), rows_with_finished_lookup 8475, rows_applied 8475.

## Finding: these rows are ALREADY ON THE BOARD and are name-only
The driver's apply stage (backfill_brunswick_rod.py apply, make_patches) patches raw.rod by dedupe key from a grantor/grantee NAME search. No parcel/book-page/instrument bind is checked (contrast Orange bind_chain).
- Landed: 8,475 rows (6,095 parcel-keyed, 2,380 address-keyed). Rows whose rod has instruments: 7,257.
- Bound by parcel or instrument: 0 verified. Name-only: all 8,475. Under the rule 'name lookup stored only when bound by something other than name', these should not be on the board as evidence.
- The docstring says dry-run tool; the driver applied 7,250 rows on 12-21 and 1,225 more on 12-23 (504 in the run restarted this morning).
## Proposed (needs approval, NOT run)
1. Undo: data/undo/brunswick_rod_name_only_undo_2026-12-23.json (8,475 keys, raw.rod -> None; prior absent). Test on a copy first.
2. Rebind via bind_chain-style parcel/book-page check (as Orange); re-land only bound rows; hold the rest.
3. Disable the apply stage in brunswick_rod_driver.py before any restart.
