# Brunswick ROD binding test (t_d5bd276a, 2026-12-23). No board write, no request.

Inputs: saved documents `results.jsonl` (5,132 ok name lookups, 47,387 instruments), `targets.jsonl` (key to name), undo key list (8,475 keys), board rows re-read from board.db (read-only, by indexed dedupe_key, no scan). 8,475 keys resolve to **8,527 board rows** (52 keys are shared by 2 rows; the patch hit every row sharing a key).

## What each saved instrument carries
Only: date, type, grantor, grantee, book, page. **No parcel number, no legal description, no situs.** So:
| test | rows testable | rows bound |
|---|---|---|
| 1. parcel on document = row parcel | 0 (field not saved) | 0 |
| 2. legal/situs on document matches | 0 (field not saved) | 0 |
| 3. grantor+grantee match owner and prior owner, date in ownership period | 0 (board has no prior-owner field; 0 of 8,527 rows) | 0 |
| extra: instrument book/page = the row's recorded deed ref (raw.gis_fill.deed) with owner as a party | rows with a deed ref were checked; none of the row's refs appears in the saved instruments | 0 |
| **name-only** | | **8,527 rows (100%)** |

Also: 1,269 rows have no instruments in the saved documents; 52 rows no longer carry raw.rod on the board.
Binding these needs new requests (open each deed's page for parcel/legal), which this task forbids. Group ids: `binding_plan_2026-12-23.json` (group `name_only`: list of {id, key}, ids from board.db).

## What the apply wrote
- Field: `raw.rod` only (patch `{"raw": {"rod": ...}}`, `make_patches` in `scripts/backfill_wake_rod.py`), via `patch_existing_rows` per dedupe key, from `scripts/backfill_brunswick_rod.py apply` / `scripts/brunswick_rod_driver.py`. Batches: 7,250 rows 12-21, 1,225 on 12-23 (log `driver_apply.log`).
- Commit: **none.** Both scripts are untracked (`git status ??`); board.db is not in git. HEAD is 5532cd8e3, unrelated.
- Undo: `data/undo/brunswick_rod_name_only_undo_2026-12-23.json` exists (8,475 dedupe keys, purpose "set raw.rod to None, prior absent"). It is **keys only, not row ids, and has NOT been run.** The apply itself wrote no undo.
