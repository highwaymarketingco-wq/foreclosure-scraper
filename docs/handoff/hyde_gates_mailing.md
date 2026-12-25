# Hyde and Gates WARM tax rows: mailing address source (dry run, 2026-12-24)

Task t_b93a950c. Read-only: board.db queried by SQL, no board writes, no names or addresses in this file. Scratch files with names stay in the Mac scratch dir, not the repo.

## Population (board.db, WARM, tax sources, empty parcel_id)
- Total 657 (the card said about 570): Hyde 539 (albemarle_observer_tax_lists 444, nc_ptscloud_delinquent_tax 95), Gates 118 (albemarle_observer_tax_lists).
- What a row carries to bind on: owner name always; a legal description that is mostly a place or road name; acreage in the text for about a quarter; a street for 26 Gates and 70-ish Hyde ptscloud rows. No assessed value on the observer rows. No mailing address anywhere.

## Source found: NC OneMap statewide parcel layer (open, no login, no CAPTCHA)
`https://services.nconemap.gov/secure/rest/services/NC1Map_Parcels/FeatureServer/0/query`
- County filter is case sensitive and title case: `cntyname='Hyde'` (upper case returns 0, which looks like "no coverage"; it is not).
- Hyde: 7,698 parcels, parcel id on all, owner and mailing address on 7,224 (94%).
- Gates: 8,014 parcels, parcel id and owner on about 99%, **mailing address on 0**. The layer has no owner mailing for Gates. A Gates mailing source is still open: the county bill portal is the old ITS 1.0 build that returns HTTP 500 (see DONE_LEDGER, Gates multi_year_delinquent_tax), so it is out of scope here.
- Paging: 2,000 per request with resultOffset, full pull of both counties took under a minute.

## Dry run (join in memory, nothing written)
Join key: normalized owner name, then corroborated by something other than the name (acreage from the row text within 15% of layer gisacres, or word overlap between the row's legal or street text and the layer's legal or site address).

| county / source | rows | owner found in layer | bound beyond name | unresolved (name-only or ambiguous) |
|---|---|---|---|---|
| Hyde observer | 444 | 340 | 17 (10 unique owner + text, 7 multi-owner resolved by text) | 323 |
| Hyde ptscloud | 95 | 77 | 6 | 71 |
| Gates observer | 118 | 103 | 71 (59 + 12) | 32 |

Hyde bound beyond name: 23 rows. Gates: 71 rows get a parcel id and no mailing (layer has none). About 94 of 657 (14%) bind by more than name. The Hyde layer has a mailing on 94% of its parcels, so most of the 23 should carry one; the exact count of mailed binds was not computed cleanly (an earlier tally also counted unresolved multi-owner rows), so check it in the landing card.
Also tested: owner plus acreage only binds just 4 Hyde rows; text corroboration adds the rest.

## Reading it
- The layer is the right open source for parcel id and (Hyde only) mailing, but the rows are too thin to bind: observer-list rows have a name and a place word. 213 Hyde and 74 Gates rows match exactly one parcel by owner name alone; that is a name-only match and should not be written (CLAUDE.md rule). Held.
- 108 Hyde and 29 Gates rows have several same-named parcels and no way to choose.
- 104 Hyde and 15 Gates observer rows and 21 Hyde ptscloud rows have no owner match at all (format, estates, or ownership changed).
- What would lift the rate: the original bill pages (ptscloud for Hyde) carry the parcel id the board rows dropped; re-reading those, not a name join, is the real fix for the 95 Hyde ptscloud rows. That is another card's lane (VM backfills), not done here.

## Recommendation
1. Land the 23 Hyde and 71 Gates corroborated binds as parcel_id plus (Hyde) owner mailing, source tag nc_onemap_parcels, in a separate card with a board lock and an undo file.
2. Keep the name-only matches as candidates, not facts.
3. Gates mailing needs a different source; none open found.

Script: `scripts/dryrun_hyde_gates_onemap_bind.py` (fetches the layer to scratch, prints counts only; reads rows from a SQL dump in scratch).
