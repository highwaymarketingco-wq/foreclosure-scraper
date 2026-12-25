# HOT/WARM value and address fills: dry-run list

Task t_51eaaf45. Built from `docs/handoff/hot_warm_value_address_gaps.md`. Dry run only: `board.db` opened `mode=ro`, rows read by id (no whole-board load), no board write, no names or addresses in this report.
Script: `scripts/hot_warm_fill_dryrun.py`. Output (not committed): `data/hot_warm_fill_dryrun.jsonl` (one line per row: `row_id`, `dedupe_key`, `state`, `county`, `parcel_id`, `fills`), summary `data/hot_warm_fill_dryrun_summary.json`.

## Rules applied

- Counties picked from the gap report's sample rates: value = NC counties with gis_fill rate >= 80% (67 counties); address = parcel_cache or gis_fill rate >= 40% on a sample of 10+ (10 counties). Counties with no free route (Scotland, Pickens, Duplin, Colleton, Chowan, Richland, Lancaster, Florence, Craven, Oconee...) and every walled/CAPTCHA source were not touched.
- Open sources only: NC OneMap statewide parcel layer (`parval`, `siteadd`, via `gis_fill.query`, polite pacing) and the local `data/parcel_cache` sqlite files. No login, CAPTCHA or proxy.
- Parcel-bound only: a row is matched on its own `parcel_id` in its own county. Rows with no parcel id were not tried.
- Ambiguous rejected: more than one distinct parcel feature answering to the same pin = rejected (7 rows).
- Missing-only: the gap was re-checked against the live row, so a row filled since the gap scan is dropped. Value is the county's parcel value (`parval`), never ARV; it goes to `market_value` only. An address counts only if it starts with a street number.

## Result

| | rows |
|---|---|
| Gap rows examined (parcel-bound, in selected counties) | 19,742 |
| **Rows with a proposed fill** | **19,303** (19,250 distinct dedupe_keys) |
| Proposed `market_value` | 18,387 |
| Proposed `street_address` | 931 (Burke 449, Buncombe 122, Marlboro 116, Charleston 93, Rutherford 53, McDowell 40, Rowan 29, Henderson 14, Union 8, Forsyth 7) |
| Rows getting both | 15 |
| No hit in the layer | 214 |
| Ambiguous, rejected | 7 (Bladen 3, Durham 2, Davidson 1, Rutherford 1) |
| Parcel_cache no hit | 10 |

Largest value counties: Randolph 2,488, Brunswick 1,300, Mecklenburg 1,252, Rutherford 1,116, Davidson 1,021, Macon 828, Surry 690, Yadkin 493. No layer query failed and none was truncated.

## Check before applying

1. **Implausible values are flagged, not removed.** 250 proposed values are under $1,000 (Brunswick 105 of them) and 27 are over $20M. Each carries `"suspect"` in its `market_value` entry. Suggest skipping those 277 on apply. Median proposed value is about $64K.
2. **106 rows share a `dedupe_key` with another proposed row** (flag `dedupe_key_shared_with_other_rows`). `row_id` is unique; apply by `row_id` and confirm the key still matches, or take one row per key.
3. **Overlap:** VM3's `backfill_gis_fill_boardwide` loop and VM1/VM3 `gis_attrs` loops work the same rows, and `_diff_patch` there deliberately does not write value fields. This list is the missing value-only patch. Coordinate before any apply; it is not applied here.
4. Parcel binding is by id only, not owner. The address-match card's caveat (a few owner mismatches) applies to parcel-id binding less, but a stale parcel id on a row would carry through.
5. Parcel_cache addresses (Marlboro, Charleston, Rowan) come from local cache files dated Sep to Dec 2026.
6. Apply step is not written; it needs `load_board()` and the board lock (`scripts/with_board_lock.sh`).
