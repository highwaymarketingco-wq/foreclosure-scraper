# Bertie NC tax backfill via webtaxpay (t_01f39a89)

Status at hand-off (18:38 EST): PARTIAL, detached loop running. Final counts are in `var/bertie_webtaxpay_state.json` and `data/backfill/bertie_webtaxpay_applied.jsonl`.

## What runs
- `scripts/bertie_webtaxpay_apply.py` (lookup via the proven `backfill_bertie_webtaxpay.py` parse, Turnstile via 2Captcha, one solve per session) and `scripts/bertie_webtaxpay_loop.sh` (nohup loop).
- Selection: Bertie NC rows in board.db with no `raw.webtaxpay_screen` (2,283 total; 1,914 have a numeric parcel_id; 369 do not and are stamped `no_lookup_key`, not searched).
- Apply: 50 rows per batch through `patch_existing_rows`, each in its own `with_board_lock.sh` hold; the lock is never held during lookups. Routed to board.db automatically.
- Pace measured: about 8 lookups per minute (search.php is slow), so roughly 4 hours for the full set.
- Spend: 0.0074 USD after the first batch (start balance 18.41938); loop stops at 3.00 USD.

## What a result means
- `current_bill_only`: an unpaid bill exists but none is past its delinquency date (NC: after Jan 5 of year+1). Written as `raw.current_tax_bill` with `delinquent: false`, and `two_year_delinquent` with `is_two_year_plus: false, years: 0`. No `tax_owed`.
- `delinquent`: at least one matured unpaid year. `tax_owed` = matured balance only (current bill excluded); `two_year_delinquent.is_two_year_plus` true at 2+ matured years.
- `paid_up`, `no_match`, `no_exact_map_match`, `no_lookup_key`: stamped as stated. Map # search is a prefix match, so results are filtered to an exact map number.

## Verified so far (board.db read-back, not the loop's own log)
After batch 0 (49 patches, 50 rows written; one dedupe key matches 2 rows, not_found 0): 50 rows carry `webtaxpay_screen`: 18 paid_up, 17 current_bill_only, 15 no_lookup_key. Sample current_bill_only rows show `tax_owed` absent and `current_tax_bill.delinquent=false`. board_db status: 1,009,081 rows, write_seq advancing.
At 18:38 the sidecar holds 72 looked-up parcels; batch 1 not yet applied.

## Operate
- Status: `tail logs/bertie_webtaxpay.log; cat var/bertie_webtaxpay_state.json`
- Stop: `touch var/bertie_webtaxpay.stop` (finishes current batch) or `kill $(cat var/bertie_webtaxpay.pid)`.
- Resume: `nohup sh scripts/bertie_webtaxpay_loop.sh >/dev/null 2>&1 &` (resumable; stamped rows are skipped). Expires 2026-12-28.
- Rows whose lookup fails after 3 tries are left unstamped and retried on the next start.
