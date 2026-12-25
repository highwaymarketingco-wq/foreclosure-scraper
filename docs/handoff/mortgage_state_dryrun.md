# Three-state mortgage / adverse-lien field: dry run

Task t_3baa18f7. Rule: DPA_LEAD_RULES section 3 rule 5 and evidence rule 1 (never infer "no mortgage"; a name-only match is never evidence). No board writes, no network, no walled host touched. Script `scripts/mortgage_state_dryrun.py` streams `iter_board_rows()` one row at a time (peak 843 MB, 100 s). There is no `board.db`; the board is streamed from the published listings file. Output: `data/mortgage_state_dryrun.jsonl` (127,138 rows that carry any sweep evidence; keyed by source/state/county/parcel id and a hash, no names or street addresses except the lender on the 18 open rows) and `data/mortgage_state_dryrun_summary.json`.

Two separate fields, because the lien sweeps cover judgments, liens and tax liens, not mortgages: `mortgage` and `adverse_lien`, each unknown / searched_none_found / open.

## Result (1,023,283 rows)

| field | open | searched, none found | unknown |
|---|---|---|---|
| mortgage | 18 | 934 | 1,022,331 |
| adverse lien | 0 | 68,493 | 954,790 |

## Rules used

- **open mortgage**: a deed-office document on the row (`rod_docs`) that is a mortgage or deed of trust AND carries a parcel id equal to the row's parcel id AND no release or satisfaction document appears in the row's list. Date and lender recorded. 68 more rows have a parcel-bound mortgage but a release is listed, so they stay unknown (cannot net by name).
- **searched, none found (mortgage)**: the owner-name deed-office search returned this parcel's own vesting deed (book/page equal the county deed reference), the result list is under the 40-instrument cap, and mortgage count is 0. Only 934 rows qualify.
- **searched, none found (adverse lien)**: either the county-wide adverse-lien index sweep (10-year window, dated) had no party hit for the row (64,689), or the same vesting-deed-in-results test passed with no adverse lien (3,804).
- **unknown, never inferred**: everything else. Includes 24,146 rows with a name-only mortgage candidate and 2,998 with a name-only lien candidate (sweep hit or candidate list). These carry `hint: candidate_open` for triage but are NOT open: no parcel link, no date of birth.

## Why unknown is so large, and caveats

- 960,273 rows (94%) have no deed-office search at all.
- All 62,925 `rod_candidates` blocks are owner-name searches ("not bound"). 5,772 hit the 40-instrument cap and are forced unknown. 32,904 mortgage-side rows have a name search whose results do not include the parcel's own vesting deed, so the name is not tied to the parcel.
- The `rod` bound block only ever holds deeds (3,000-odd instruments, no mortgage types), so it cannot prove open or none.
- The lien sweeps store no parcel link, only party-name hits (`fit` exact/possible), so a sweep hit is never promoted to open. A sweep "none found" is a negative result over an index by name; it can miss a lien recorded under a name variant. Label it as searched, not as clean title.
- The 18 open rows depend on parcel-id string equality inside `rod_docs`, which only some counties populate (4,552 of about 105K docs). Counts of open are a floor.
- Not used: `deed_index.db`, `rod_chain` (owner-name chains), `liensnc` rows (lien-agent filings, not distress).

## Before any apply

1. Decide whether to publish `adverse_lien` none-found from the name-index sweep, given the variant-name caveat.
2. Apply would need the board lock and `web_artifact.load_board()`; field name proposal `raw.mortgage_state` / `raw.adverse_lien_state` (add to `RAW_KEEP`).
3. Consumers (equity, scoring) must treat unknown as unknown, not zero.
