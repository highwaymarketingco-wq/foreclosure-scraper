# Parcel ids that no county layer finds: Forsyth, Guilford, Duplin, Beaufort, Hyde (task t_daf3adaf)

Dry run only. `board.db` opened `mode=ro`, rows streamed, nothing written to the board. Open NC OneMap parcel layer only, batched queries 2.5 s apart. No names or addresses here. Script: `scripts/parcel_id_format_fix_dryrun.py`.

## Why they are not found
The layer keys parcels by `parno` (and a county-specific `altparno`). Four different causes, one per source:

| county / source | stored id | layer key | cause | rows | fix |
|---|---|---|---|---|---|
| Forsyth `nc_ptscloud_delinquent_tax` | `NNNN-NN-NNNN.000` | `NNNN-NN-NNNN.00` | suffix one digit too long (3 vs 2) | 5,329 (2,039 WARM) | drop last char |
| Guilford `guilford_tax_foreclosures` | `NNNNNNNNNN` | `NNNNNNNNNN-000` | `-000` suffix dropped | 956 (592 WARM) | append `-000` |
| Hyde `nc_ptscloud_delinquent_tax` | 1 to 5 digits | `altparno` (county account), not `parno` | stored a county account number | 1,059 (59 WARM) | look up `altparno`, take its `parno` |
| Duplin `nc_its_public_tax` | `NN-NNNN--` | none | tax account, not a PIN; layer has no altparno for Duplin | 3,337 (922 WARM) | none from the layer |
| Beaufort `nc_ptscloud_delinquent_tax` | 3 to 8 digits | none | bill/account number; layer altparno is the PIN `NNNN-NN-NNNN` | 2,979 (139 WARM) | none from the layer |
| Guilford `nc_ptscloud_delinquent_tax` | 4 to 6 digits | none | account number | 2,751 (46 WARM) | none from the layer |

Probe (30 distinct ids per shape, live): Forsyth trimmed 27/30 found (as stored 0/30); Guilford `-000` 30/30 (as stored 0/30); Hyde 3 digit 29/30, 4 digit 23/30, 5 digit 16/30 by `altparno` (as `parno` 0). Duplin 0/150 by either field. Beaufort short ids 0/120 by either field. Heir-estate rows (`nc_heir_estate_parcels`) in all five counties already use a layer key: 30/30 found in Forsyth, Guilford, Hyde; Beaufort heir ids are the `altparno` form (30/30), the `parno` form carries a `37013_` prefix (30/30). Not wrong, only two key shapes to handle in lookups.

## Dry run (keys only, `parcel_id` field only)
A correction is accepted only if the new key hits exactly one layer parcel and the board owner tokens overlap the layer owner (>= 50%).

| rule | candidates | accepted | no layer hit | owner differs | owner missing | ambiguous |
|---|---|---|---|---|---|---|
| Forsyth drop last char | 5,329 | 4,699 | 629 | 0 | 1 | 0 |
| Guilford add `-000` | 956 | 945 | 0 | 11 | 0 | 0 |
| Hyde account to `altparno` | 1,059 | 801 | 254 | 0 | 1 | 3 |
| **Total** | **7,344** | **6,445** | | | | |

Accepted by tier: WARM 2,033 + 585 + 50 = **2,668**, COLD 3,777. Of the WARM rows in these three rules, 2,668 of 2,690 are fixable (5 + 9 no hit, 7 owner differs, 1 owner missing). The 11 Guilford owner-differs rows are left alone: the id is right but the owner changed since scrape, which is the transfer signal from the accuracy audit, not a key problem.
The 629 Forsyth and 254 Hyde "no layer hit" are mostly COLD rows (624 and 245); not a format issue I could find (parcel retired or renumbered since the list). Not corrected.

Files in `data/`:
- `parcel_id_format_fix_dryrun_2026-12-24.json`: list of `{id, county, rule, old, new, tier}`, 6,445 entries.
- `parcel_id_format_fix_undo_2026-12-24.json`: `{field: "parcel_id", undo: {row id: old parcel_id}}`, same 6,445 rows. Applying it restores the stored values exactly.

## Not fixable from the open layer (left as is, counted)
- Duplin ITS accounts: 3,337 rows (922 WARM). Beaufort ptscloud bill numbers: 2,979 (139 WARM). Guilford ptscloud accounts: 2,751 (46 WARM). Hyde ptscloud dash-style account ids (`NNNNN-A9-NN`): 526 COLD. Bridge needs a county-side account to PIN table. Not looked for here (no open one found in the layer; counties' own portals are another card).
- No id at all: Beaufort ptscloud 3,301 (1,201 WARM), Guilford ptscloud 3,464 (1,108 WARM), Hyde ptscloud 1,303 (95 WARM), Hyde Albemarle Observer 1,007 (444 WARM). Belongs to the no-parcel point-in-polygon card (t_2937e30f).
- `data/parcel_cache/beaufort_nc.sqlite` and `hyde.sqlite` have junk ids (`37013`, `0` repeated), so the offline cache cannot find any Beaufort or Hyde parcel. Rebuild from the layer is a separate job.

## Applying it (not done)
Needs the board lock and `web_artifact.load_board()`; set `parcel_id` only, from the dry-run file, and keep the original in `raw.parcel_id_original` or use the undo file. Fix the readers too (`nc_ptscloud_delinquent_tax` Forsyth suffix and Hyde account lookup; `guilford_tax_foreclosures` suffix), otherwise the next scrape rewrites the old shapes.
