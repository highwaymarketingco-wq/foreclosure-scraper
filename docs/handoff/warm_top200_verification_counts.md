# WARM top 200 verification, counts only (task t_2075458d, 2026-12-24)

No names, addresses, parcels or phones here. Detail is in the private file outside the repo. No board writes, no contact, 2.2 s between requests per host, open sources only. Rows = the 200 highest `distress_stack.score` WARM rows (scores 62 to 50; rows 201+ also score 50, tie broken by board id). 106 NC rows, 94 SC rows, 189 properties, 26 counties (SC: Berkeley 52, Williamsburg 24, Pickens 11; NC: Rutherford 21, Forsyth 17, Gaston 12, McDowell 12).

| Item | Result |
|---|---|
| Roll owner today (NC OneMap, county ArcGIS layers) | 168 of 200 read. 166 same as board owner, 1 differs, 1 not comparable (blank board owner). 139 of the 168 still name estate/heirs/life estate on the roll. 32 unchecked: Williamsburg 24 (no open live layer wired), Forsyth 4 + Guilford 1 + Spartanburg 1 (parcel not in layer), Madison 1 (no parcel id), Charleston 1 (layer endpoint 404, not retried) |
| Current county tax balance, read live today | 75 of 200. 45 have 2+ completed delinquent years (levy 2025 and earlier), 12 have 1, 15 have none (paid, or only the not-yet-due 2026 bill), 3 are on a county tax-sale list with years not stated |
| Of the 75: already sold at tax sale per the county | 20 (Williamsburg 18, Spartanburg 2). These are past the delinquent-lead stage; redemption status not read |
| Tax unchecked | 125. Berkeley 52 (paystar portal HTTP 403 on first request, rested), Randolph 8 (host refused connections), Rutherford 21 (Avalon API 403 earlier, not retried), McDowell 12, Bertie 7, Gates 2, Pickens 6 (not on current county list), plus 17 others with no live open lookup (Burke, Cleveland, Colleton, Madison, Buncombe 2, Person, Guilford, Surry 2, Spartanburg 1, Williamsburg 6 page-capped, etc.) |
| Deed-of-record pointer (assessor book/page, read today) | 143 read. 57 none: owner layer not read (32) or layer carries no deed field for the county (Pickens, Spartanburg, Colleton) or blank. Assessor pointer, not the recorded deed; register images not opened |
| Death proven (two sources or a vital/court record) | 0 of 171 estate rows. All unproven (county roll names heirs/estate, no date of death). 29 rows are not estate rows |
| Probate file | 0 of 200 checked. NC eCourts and SC Public Index are walled; not touched |
| Open mortgage | 0 confirmed. 1 searched, none found; 66 unknown (name-only candidates); 133 never swept. Nothing recorded as "no mortgage" beyond that 1 |
| Adverse lien | 46 searched, none found (name index, window limited); 21 unknown; 133 never swept |
| Contact candidates | 173 rows carry a roll mailing address; 20 carry a board phone (candidate only, no DNC scrub, none verified living). 0 verified living contacts. Nobody contacted |

Bottom line: no WARM row is proven dead, none has a probate file found. Tax is current-confirmed on 75 of 200; of those 45 meet the 2+ completed years rule and 20 are already sold at tax sale. Blockers: Berkeley paystar (403), Rutherford Avalon (403), Randolph host down, probate courts walled. Method scripts: scratch only (`~/.hermes/cache/scratch/wv/`), reuse the `verification.registry` tax_lien verifiers via a Fetcher that rests a host on the first 401/403/429.
