# Polk NC tax backfill: full run (t_1b90918a, 2026-12-21)

Path: plain `curl_cffi` Chrome impersonation, no CAPTCHA, no browser, no proxy, $0 spent. Tested from the Mac lane only, not the VM.
Script: `scripts/polk_tax_backfill.py` (loop `scripts/polk_tax_backfill_loop.sh`, detached, pidfile/stop file/expiry 2026-12-28; loop finished on its own, rc=0). Per-row log: `data/backfill/polk_tax_applied.jsonl`.

## Counts
- Rows selected (counties_nc.polk_tax, no detail_id): **1,622**.
- Looked up: 1,622 (1.5 s spacing, ~2 h). Written to the board and read back: **1,474** stamped `raw.polk_tax_screen`.
- **148 looked up but NOT written**: `patch_existing_rows` skipped them as `unsafe_identity` (weak shared address-style key, same guard as commit bbfeb164c). Their keys match more than one board row, so a per-row stamp cannot be written safely. They are recorded in the sidecar `data/backfill/polk_tax_applied.jsonl` and `select()` now skips every key in it, so nothing is re-selected (rerun `count` = 0). Their lookup results are in the sidecar only, not on the board; they need a key fix to land.
- Board 1,009,099 rows before and after (patch only, no adds).

## Results of the 1,474 written
| result | rows | meaning |
|---|---|---|
| current_bill_only | 811 | unpaid bill only for tax year 2026 (due Sept 2026, delinquent only after Jan 6 2027). **Not delinquent.** Stored as `current_tax_bill`, `delinquent: false`. |
| delinquent | 164 | at least one unpaid bill from a matured year (2025 or earlier). Matured balance in `tax_owed`; total $188,822 across the 164 rows. 79 of them have 2+ matured unpaid years (`two_year_delinquent.is_two_year_plus`). |
| paid_or_not_found | 385 | no unpaid bill matched owner and description. Likely paid since the original scrape; not guessed. |
| ambiguous_no_desc_match | 114 | owner has unpaid bills but none matched the row's description. No data written beyond the stamp. |

Only the 164 are real delinquency. The 811 current-year bills are routine open bills and should not be read as distress. Dollar totals are per row; owners with several board rows (e.g. one entity at $16,865 appears on several rows) repeat the same bills, so do not sum across rows.

## Caveats
- Stored detail ids from the October scrape are stale (see 2026-12-21_polk_tax_cloudflare_probe.md); this run bound by owner name tokens plus description overlap and re-fetched each bill's detail page, so the new data does not depend on those ids. Existing `tax_lien_polk` verdicts remain unreliable and were not changed.
- Search text is the first two tokens of the owner name; owners whose board name differs from the county's spelling land in paid_or_not_found.
