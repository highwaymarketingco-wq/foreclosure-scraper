# Audit: duplicate ingestion from landwatch / landandfarm

Read-only. Streamed with `board_stream.iter_board_rows()` (no `load_board`), full published board, 2026-12-20. No writes.

## Scope
Sources `national.landwatch` (975 rows) and `national.landandfarm` (796 rows): 1,771 rows, NC 1,096 / SC 675.

## Premise check
The task says these rows have no parcel_id or street_address. Not true on the published board, because enrichment fills them in after ingest:

| source | rows | parcel_id | street_address | lat/lon |
|---|---|---|---|---|
| landwatch | 975 | 99 (10%) | 648 (66%) | 611 |
| landandfarm | 796 | 183 (23%) | 636 (80%) | 444 |

Every row has a `source_url` carrying a stable numeric listing id (landwatch `/pid/<id>`, landandfarm trailing `-<id>/`).

## Likely mechanism (inferred from `Listing.dedupe_key`, not tested)
`dedupe_key` falls back to `url:<source_url>` when a fresh row has no parcel or address. After enrichment the stored row's key becomes `parcel:` or `addr:`. The next scrape yields `url:...`, which no longer matches, so a new row is appended. Evidence consistent with this: duplicate groups share an identical `source_url`, but their `parcel_id` or `street_address` differs inside the group in 2 to 22 groups per source.

## Measured duplicates (grouped by source + listing id)

| | landwatch | landandfarm | total |
|---|---|---|---|
| distinct listings | 742 | 673 | 1,415 |
| duplicate groups | 166 | 103 | **269** |
| rows inside dup groups | 399 | 226 | 625 |
| excess (removable) rows | 233 | 123 | **356** (20% of the 1,771) |
| largest group | 5 | 4 | |
| group sizes | 2:105 3:56 4:4 5:1 | 2:86 3:14 4:3 | |

By state (excess rows): landwatch NC 122 / SC 111; landandfarm NC 67 / SC 56. No group spans two states. Excess rows first appear in 2026-10 and 2026-12 mostly, so each re-scrape run adds more. Groups with different `opening_bid` across copies: 23 (landwatch) and 18 (landandfarm), so those are price changes, not different properties.

Candidate keys that do not work: lat/lon (collapses unrelated listings, groups up to 24 rows), description prefix and county+city+price+acreage (both miss or over-merge). `source_url` alone matches the id key for landwatch, apart from 1 id that has two URLs, and for landandfarm.

## Proposed dedupe key
`land:<source>:<listing_id>` where the id is regex-extracted from `source_url`: `/pid/(\d+)` (landwatch) or `-(\d{6,})/?$` (landandfarm). Extraction hit 1,771 of 1,771 rows. Use it ahead of the parcel and address branches for these two sources only, so enrichment can no longer change a row's identity.

On merge, keep the newest copy for price and status, keep the earliest `first_seen`, and keep non-null enrichment fields (parcel, address, lat/lon, owner) from any copy. `Listing.merge` already prefers non-null values.

## Suggested follow-ups (not done, need a board writer)
1. Add the key branch in `models.py` `dedupe_key` plus a test with a row before and after enrichment.
2. One-off cleanup through `load_board()` under `with_board_lock.sh`: collapse the 269 groups (-356 rows).
3. Re-run this audit afterward; expect 0 groups.

## Caveats
- Counts are from the published slim board during an active writer run (`listings.json.*.tmp` was present), so they can shift slightly.
- Only these two source slugs were matched (`landwatch` / `landandfarm` substrings of `source`). Other land-type sources were not checked.
