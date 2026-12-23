# Brunswick NC ROD math CAPTCHA: proven, backfill built (dry run only), task t_d4fca6bb

No board writes, no crontab, no push. Cost: $0.00 (the gate is solved by free Gemini OCR; 2Captcha was not used, 0 of the $2 cap).

## What I checked first
- `docs/reports/2026-12-21_captcha_walled_inventory.md` row 2 (7,077 rows, "try math_captcha.py first"), `docs/DONE_LEDGER.md` (Brunswick wall lines 2026-12-04/06/09/10, the 10-14 math_captcha fix noted in `nc_rod_captcha.py`), `docs/CAPTCHA_STATUS_2026-12-15.md`, `docs/hermes_round3_findings_2026-12-04.md`.
- Earlier notes said "walled, do not attempt". That is stale: the gate is four word-images (number, operator, number, "Equals"), and it clears.

## Proof (live, 2026-12-21)
1. Gate: Gemini read the four images, answer POSTed to `login.ntk`, no `captcha_response` field left on the next page. Cleared 3 of 3 sessions (e.g. "one plus nine" = 10, "four plus eight" = 12).
2. Disclaimer link, menu, Combined Real Property search form reached over plain httpx (`scripts/brunswick_rod_session.py`).
3. **Silent-failure trap found:** a name search with Document Type `-ALL-` returns "Your search returned no results" for every name, including SMITH. Same names return real rows once a concrete doc type is chosen (HARRIS BRANDY + DEED = 4 records). A naive build would have written false negatives. The tool searches DEED, DEED OF TRUST, NOTICE OF FORECLOSURE, SUBSTITUTE TRUSTEE on grantor and grantee sides (8 searches per name), and each new session runs a control search (SMITH + DEED must return rows).
4. Sample of 16 board owner names (13 tax-owner individuals, 3 lien entities), one session, one gate solve: **15 of 16 answered (94%)**; 13 had matching index records, 2 are true clean negatives (no records for that party), 1 not answered (`William & Diane Stubbs`, 11+ hits on a common surname with no matching party in the visible page, so it is correctly NOT recorded as a negative). 6 of 16 had a truncated result list (more than 10 hits in some doc type); those carry `truncated: true`. Raw output: `docs/reports/2026-12-21_brunswick_rod_probe_sample.json`.
5. Spot check: POLSTON TWANIA returned one DEED, 2010-09-13, book 3082 page 995, grantee POLSTON, TWANIA. Real record.

Fill rate on the sample: 94% answered, 81% with at least one matching record.

## Selection (read-only stream of the board)
Brunswick NC rows 10,154. With owner and no `raw['rod']`: 8,947. After dropping 79 shared-dedupe-key rows: **8,868 rows, 5,306 distinct names**. The inventory's 7,077 is a different (gap-matrix) count; this is the real selectable set. Roughly 5,306 names x 8 searches is about 42,000 requests plus a gate solve per session.

## Built
- `scripts/brunswick_rod_session.py`: gate solver and login.
- `scripts/backfill_brunswick_rod.py`: `select`, `lookup --limit N` (resumable via `docs/handoff/brunswick_rod_backfill/results.jsonl`, reuses the Wake state logic, errors and unreadable pages are `not_searched`, never negatives), `probe`, `status`. There is deliberately no apply stage in this task.
- `tests/test_backfill_brunswick_rod.py`: 4 passed.

## Limits and next steps
- Only page 1 (10 rows) per search is read; names with more hits are flagged `truncated`. Pagination (`next_page`) is not built.
- Common names (MILLER WILLIAM, POWELL LISA) match many records, so `matched` counts can belong to different people. Same caveat as Wake.
- Not yet run at scale: the throughput/rate-limit of 42K requests is unmeasured. Run `lookup --limit 200` first and watch for not_searched.
- Apply stage (board patch under `with_board_lock.sh`) to be added from `backfill_wake_rod.py` when the owner approves writes.
