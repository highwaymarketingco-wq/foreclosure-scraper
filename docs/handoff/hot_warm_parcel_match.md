# HOT/WARM rows with no parcel id: address / point match (dry run)

Task t_1a698712. Read-only: `board.db` opened `mode=ro` and iterated by cursor; no board write, no network, no captcha/login source. Script: `scripts/match_hot_warm_parcels.py` (`--plan-out F` writes a keys-only plan of listing id to parcel id; `--county X` for one county). Summary json: `data/hot_warm_parcel_match_summary.json`. Plan file: `data/hot_warm_parcel_match_plan.json` (not applied).

## Result

- Rows: **5,295** (all WARM, 0 HOT) with a blank parcel_id, tier read from `raw.distress_stack.tier`.
- **Matched by exact address to exactly one parcel: 522** (9.9%).
- Ambiguous, rejected: 361 (188 different parcels at one address; 173 several id spellings, probably one parcel, not collapsed because the canonical id is unknown).
- Address present, no hit in the cache: 487. No cache table for the county: 21.
- **No usable street address: 3,904 (74%).** These are name-only or parcel-number-only rows; there is nothing to match on.
- **Point match: not possible from the cached layers.** `data/parcel_cache/*.sqlite` hold id/owner/address/values only, no polygons or centroids. 309 of the no-address rows carry a lat/lon; they would need a parcel polygon layer (not cached) for a point-in-polygon test.

## Where the matches are

| county | rows | matched | ambiguous | no hit | no address |
|---|---|---|---|---|---|
| SC Richland | 438 | 427 | 8 | 3 | 0 |
| NC Polk | 96 | 63 | 18 | 13 | 2 |
| NC Cleveland | 20 | 11 | 1 | 2 | 6 |
| SC Beaufort | 12 | 8 | 3 | 1 | 0 |
| SC Union | 9 | 4 | 0 | 5 | 0 |
| SC Lexington | 6 | 4 | 0 | 2 | 0 |
| SC Horry | 7 | 2 | 2 | 2 | 1 |
| NC Cumberland | 6 | 1 | 4 | 1 | 0 |
| SC GEORGETOWN | 1 | 1 | 0 | 0 | 0 |
| SC Georgetown | 1 | 1 | 0 | 0 | 0 |
| NC Beaufort | 1201 | 0 | 0 | 2 | 1199 |
| NC Guilford | 1111 | 0 | 0 | 14 | 1097 |
| NC Pitt | 673 | 0 | 6 | 6 | 661 |
| NC Hyde | 539 | 0 | 0 | 0 | 539 |
| SC Oconee | 308 | 0 | 0 | 304 | 4 |
| NC Madison | 283 | 0 | 56 | 26 | 201 |
| NC Gates | 118 | 0 | 14 | 12 | 92 |
| NC Henderson | 78 | 0 | 7 | 3 | 68 |
| NC Surry | 41 | 0 | 41 | 0 | 0 |
| NC Person | 37 | 0 | 35 | 2 | 0 |
| SC Anderson | 26 | 0 | 10 | 13 | 3 |
| SC Spartanburg | 24 | 0 | 16 | 5 | 3 |
| NC Buncombe | 20 | 0 | 15 | 5 | 0 |

Richland (427) is 82% of all matches; Polk 63, Cleveland 11, Beaufort SC 8. The four big name-only counties (Beaufort NC, Guilford, Pitt, Hyde: 3,524 rows) have a usable address on 1.5% of rows, so they cannot be fixed here.

## Caveats

- Precision spot check on the 522 matches: board owner present on 75 of them; 66 share a name word with the parcel owner, 9 do not (could be a sale since the cache date, or a wrong match). The other 447 have no board owner to compare. Treat the matches as candidates and verify owner on apply for those 9-in-75 style mismatches (suggest: apply only when owner overlaps, or when the row has no owner and the address match is unique).
- Ambiguity is strict: more than one distinct parcel id at the same house number, street and suffix rejects the row. Condos and multi-parcel lots land here, as do id-spelling variants (Person 35 of 37, Surry 39 of 41, Buncombe 14 of 20). A cheap follow-up is collapsing id spellings per county, which would recover some of the 173.
- Oconee (304 rows, 0 matched): the cache has no address column filled and `parcel_inventory.db` situs has no house numbers, so address matching cannot work there.
- Caches are dated Sep to Dec 2026 and not re-fetched; a stale cache can miss newer parcels or split lots.
- Rows with the address embedded in the description text (e.g. 'Parcel ...' summaries) were not parsed; only `street_address` is used.

## Not done / next

- Apply step is not written: needs the board lock and `load_board()` rules; the plan file is keyed by `listings.id`, so it must be re-checked against `dedupe_key` before any write.
- Not repeated: VM1/VM3 backfills and county tax-portal scrapes. Done-ledger had nothing on this topic.
