# NC HOT/WARM rows with no parcel id: point-in-polygon dry run

Task t_2937e30f. Script: `scripts/dryrun_point_in_polygon.py`. Plan (keys only, listing id to parcel id): `data/point_match_plan.json`. Counts: `data/point_match_summary.json`.
Read-only: `board.db` opened `mode=ro`, cursor iteration, no board write. Source: NC OneMap `NC1Map_Parcels` FeatureServer **layer 1 (Parcels polys)**, open ArcGIS REST, live, 2.5 s pacing. No CAPTCHA, login or walled source.

## Result

- NC WARM rows (0 HOT) with blank parcel id and a lat/lon: **657** (card said 309; that was the no-address subset, 275 here have no street address). 249 distinct points.
- **Accepted: 110** (one polygon, county agrees, and owner or address agrees with the parcel): address+point 53, owner+address+point 50, owner+point 7.
- Rejected, 547 (buckets: 287 shared point, 125 no polygon, 74 multiple polygons, 24 county mismatch, 37 point-only):
  - 287 had one polygon but sit on a point shared by 2+ rows (421 rows share 13 points in total). Those are town/ZIP centroids from the geocoder, not parcel locations (Madison 162 rows on one point, Henderson 68, Polk 58). 286 had no owner/address agreement; 1 agreed on owner but was rejected for the shared point.
  - 125 no polygon at the point (centroid fell on road or gap).
  - 74 more than one polygon at the point (overlaps/condos).
  - 24 polygon in a different county than the row.
  - 37 unique point, one polygon, but neither owner nor address agrees (point-only, not trusted).
- Point-only never accepted. Rule: a name-only or location-only match is not evidence.

## Where the 110 are
Polk 33, Buncombe 13, Cleveland 7, Mecklenburg 6, Cumberland 4, Wake 4, Madison 4, Rutherford 4, Henderson 3, Lincoln 3, Gaston 3, Carteret 3, Person 2, Forsyth 2, Nash 2, Rockingham 2, remainder 1 each. Madison (283 rows) and Henderson (76) yield almost nothing: their points are centroids and mostly name-only rows.

## Caveats
- The first run queried layer 0 (parcel **points**) and returned 0 hits for all 657 rows; caught because every row said "no polygon", fixed by switching to layer 1 and confirming a control point returns its own parcel.
- Overlap with `hot_warm_parcel_match.md` (address match, 522 incl. SC) not de-duplicated; where both give an id they should be compared before apply.
- Plan is keyed by `listings.id`; apply step not written. It needs the board lock and `load_board()` rules, and a recheck against `dedupe_key`.
- Owner check is a token overlap (2+ words), so a shared surname plus a first name could pass; the 7 owner-only accepts are the weakest.
