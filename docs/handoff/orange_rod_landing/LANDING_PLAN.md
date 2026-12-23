# Orange NC ROD: landing plan (t_edeb756c). NOT APPLIED. Fleet lead approves.

Results file: `data/orange_rod_lookups_2026-12-22.jsonl` (3,397 lines, 3,372 distinct keys). Loop log: `logs/orange_rod_lookups.log`.
Board writes by this loop: none (loop is lookup-only). Board still has no Orange `raw.rod_chain` from it.

## Gate
Script `scripts/orange_rod_landing_plan.py` (read-only). Replays stored name-index records through `rod.nc_chain.build_chain` (depth 0, no network),
then `enrichment_rod_chain.bind_chain` against each lead's own board row. Full plan with chains: `data/orange_rod_landing_plan.json`.

## Counts (3,370 keys with an ok lookup; 2 keys never got an ok result, both 60 s curl timeouts)
| class | rows |
|---|---|
| bound (book_page: parcel record cites the chain's last deed) | 453 |
| name_only (held) | 1,003 (553 owner conveyed since last deed, 421 no parcel sale date, 20 book_page differs, 9 deed newer than parcel record) |
| unbound / contradicted (dropped) | 376 |
| chain not_found (no instrument names owner) | 1,355 |
| chain partial (instruments, no deed into owner) | 175 |
| ambiguous board key (shared by >1 row, excluded) | 8 |

0 rows were already carrying `raw.rod_chain`; 0 keys had no board row now. Zero sale_date-only binds; every bound row is book_page.

## Proposed landing (needs approval)
- Land ONLY the 453 bound rows: `docs/handoff/orange_rod_landing/bound_rows.json` (by dedupe key, with owner/street/parcel). Patch = `raw.rod_chain` (chain incl. `binding`) from the plan file, via `patch_existing_rows` under `scripts/with_board_lock.sh`.
- UNDO FIRST: `undo_remove_rod_chain.json` (453 keys, set `raw.rod_chain` to None; prior value was absent on all). Write and test the undo before the apply.
- Dry-run expectation: matched 453, applied 453, not_found 0, unsafe_identity_skipped 0 (all 453 keys are unique on the board).
- Held, not landed: `held_name_only.json` (1,003). A name match is not evidence about a person.
