# Bertie tax (webtaxpay) dry-run plan (t_d5bd276a). Nothing written.
Source: `data/backfill/bertie_webtaxpay_applied.jsonl` (2,014 lines, 1,914 distinct keys). `var/bertie_webtaxpay_state.json` says applied 2,270; the sidecar has 1,914 distinct, so 356 applied rows are not in the sidecar (unexplained; not re-checked).
- These rows are already on the board (applied 12-21/22 by `bertie_webtaxpay_apply.py`). New rows: 0. Existing: 1,914 of 1,914 found in board.db by dedupe key; all have raw.webtaxpay_screen.
- Match: board parcel_id equals the looked-up numeric Map # on all 1,914, and the scraper filtered to an exact Map # match with type R. This is a parcel bind, not a name match. Name-only held: 0.
- Result classes (by matured unpaid years): paid_up 314; current_bill_only 600 (not delinquent, 2026 bill not yet due, must not count as a tax lead); delinquent with 1 matured year 546; 2 years 200; 3+ years 254.
- Lead rule (DPA_LEAD_RULES): only the 454 rows with 2+ completed delinquent years qualify; the 546 one-year rows are watch-only, and current_bill_only and paid_up are not leads. Row ids per group: `docs/handoff/bertie_dryrun_row_ids_2026-12-23.json`.
