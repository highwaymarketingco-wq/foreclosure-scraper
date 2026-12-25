# HOT/WARM leads missing a county value or a street address: free fill per county

Task t_fefde7cc. Read-only: board.db was read through SQLite (no writes, no whole-board load); the dry run wrote nothing. Counts are from 2026-12-24 against `board.db` (HOT/WARM = `raw.distress_stack.tier`). No names or addresses appear here.

## Definitions (these reproduce the owner's figures)

- **No county value**: `assessed_value`, `market_value` and `tax_value` all empty. Total **27,792** (owner said about 27,800).
- **No usable address**: `street_address` empty (9,087), has no digit (4,836) or does not start with a street number (1,828). Total **15,751** (owner said about 15,800). Empty alone is only 9,087.
- Tier split: 76 HOT, 70,598 WARM (70,674 total). Almost every gap is a WARM row.
- Counties with a trailing ` County` label were folded into the plain county (about 15 stray single rows). One NC row has a blank county.

## Findings (read these first)

1. **The value gap is mostly one NC fix, and the VM3 loop deliberately does not write it.** `scripts/backfill_gis_fill_boardwide.py::_diff_patch` excludes `assessed_value`/`market_value`/`acreage` on purpose (they were left to `backfill_gis_attrs_boardwide.py`), but `apply_one` still stamps `raw.gis_fill.value = "found"`. On this board **16,897 of the 27,792 value-gap rows carry that "found" stamp (NC OneMap, 12/22-12/24) and still have no value.** A "found" stamp is not evidence a value was written. The gis_attrs lane has already run these rows (`raw.gis_attrs.matched` true, value None), so the county layer it reads has no value, but NC OneMap `parval` does (dry run below: 47/50 Brunswick, 50/50 Randolph, Davidson, Rutherford, Surry, Haywood, Stanly, 49/50 Mecklenburg, Macon, Yadkin).
2. **Free fill available now, by the dry run: about 19,400 of 27,792 value gaps** (NC OneMap `parval` through `gis_fill.fetch_nc`; the value is the county's own assessed/parcel value, never ARV). Nothing needs a new source. What is missing is a value-only writer: re-run `gis_fill` for rows whose `raw.gis_fill.value == "found"` but whose value fields are empty, patching `market_value` only, missing-only. Not run here (read-only task). It overlaps VM3's gis_fill/gis_attrs loops on the same rows, so coordinate before starting it.
3. **Parcel_cache fills almost nothing for value** (offline, 0/50 in nearly every county; Cleveland 50/50 is the exception). Cache values are withheld when a county cache is older than `CACHE_VALUE_MAX_AGE_DAYS`.
4. **Address is a different problem: about 1,200 of 15,751 are fillable.** Best fills: Burke 441, Columbus 161, Buncombe 124, Marlboro 116, Charleston 94, Rutherford 53, Cleveland 28, Lincoln 27. 3,902 address gaps have no parcel id at all (Beaufort 1,199, Guilford 1,097, Pitt 661, Hyde 539, Madison 201, and others), so no parcel route can bind them; they need the parcel-from-address resolver or a different source, not a layer lookup. Most of the rest are parcel-bound rows whose layer carries no usable situs (Randolph, Brunswick, Davidson, Macon, Harnett: 0/50).
5. **No free route found** (value gap 100 or more, 0 filled by either route): Scotland NC 1,203, Pickens SC 1,022, Duplin NC 912, Colleton SC 862, Chowan NC 520, Richland SC 430 (no parcel id), Lancaster SC 256, Florence SC 191, Craven NC 141, Oconee SC 126, McCormick SC 119, Spartanburg SC 118, Gates NC 118 (no parcel id), Camden NC 103. Colleton, Florence, Lancaster, Oconee, Spartanburg are in the walled-verdict list (qPublic Cloudflare card). Those are CAPTCHA/wall sources and were not touched. Pickens has a parcel_cache file but it returned no value in 50 of 50; its own parcel layer is not in `SC_FILL`.
6. Both owner totals reproduce: 27,792 value gaps, 15,751 address gaps (9,087 empty + 4,836 no digit + 1,828 no leading street number). Only 76 HOT rows exist; the gaps are WARM. Count of value-gap rows with no parcel id: 1,360.

Caveats: samples are 50 rows per county per gap type (smaller where fewer gap rows exist), so a rate on a small county is rough. "SC `n/a (nospec)`" means the county is not in `gis_fill.SC_FILL`. Horry rows are on the board (excluded by owner decision for new work); they are counted in the gaps but nothing here adds Horry. Scratch files: `tmp/gapscan.py`, `tmp/dryrun.py`, `tmp/mkreport.py`, `tmp/gaps.db` (ids and counts only).

## Already running: not repeated

`scripts/check_done_ledger.py` shows VM1 and VM3 running `backfill_gis_attrs_boardwide.py`, VM3 running `backfill_gis_fill_boardwide.py` (loop `vm3_gis_fill_boardwide_loop.sh`) and VM1 running `backfill_mecklenburg_gis_attrs.py`. Everything below is a dry run over a 50-row sample and does not duplicate them. The gis_fill column is what that VM3 loop would fill if it reaches the county; it is not a new job.

## Method

For each county, up to 50 random gap rows with a parcel id (seed 20261224), once for value and once for address. Two free routes, both existing code:
- **parcel_cache**: `parcel_cache.lookup()` on the local county sqlite (offline). Counts as a fill only if it returns a market or tax value (value gap), or an address starting with a street number (address gap). Note it withholds values from caches older than `CACHE_VALUE_MAX_AGE_DAYS`.
- **gis_fill**: live `gis_fill.fetch_nc` (NC OneMap statewide parcels, `parval`, `siteadd`) or `fetch_sc` (the `SC_FILL` county layer), bypassing the screened-recently stamp. Nothing applied.

## Per county (sorted by total gap rows)

fill = sample rows the route would fill / sample size. Projected = rows with a parcel id x best route's rate. Rows with no parcel id cannot be bound by either route.

| state | county | value gap | of which no parcel id | parcel_cache | gis_fill | projected value fill | address gap | no parcel id | parcel_cache | gis_fill | projected address fill |
|---|---|---|---|---|---|---|---|---|---|---|---|
| NC | Randolph | 2498 | 0 | 0/50 | 50/50 | 2498 | 1038 | 0 | 0/50 | 0/50 | 0 |
| NC | Brunswick | 1389 | 11 | 0/50 | 47/50 | 1295 | 408 | 0 | 0/50 | 0/50 | 0 |
| NC | Scotland | 1203 | 1 | 0/50 | 0/50 | 0 | 544 | 0 | 1/50 | 0/50 | 11 |
| NC | Columbus | 308 | 0 | 0/50 | 8/50 | 49 | 1339 | 0 | 6/50 | 6/50 | 161 |
| NC | Davidson | 1023 | 0 | 0/50 | 50/50 | 1023 | 447 | 0 | 0/50 | 0/50 | 0 |
| NC | Mecklenburg | 1284 | 4 | 0/50 | 49/50 | 1254 | 170 | 0 | 0/50 | 0/50 | 0 |
| NC | Beaufort | 65 | 39 | 0/26 | 21/26 | 21 | 1338 | 1199 | 0/50 | 0/50 | 0 |
| NC | Macon | 838 | 1 | 0/50 | 49/50 | 820 | 474 | 0 | 0/50 | 0/50 | 0 |
| NC | Duplin | 912 | 0 | 0/50 | 0/50 | 0 | 288 | 0 | 0/50 | 0/50 | 0 |
| NC | Rutherford | 1135 | 7 | 0/50 | 50/50 | 1128 | 57 | 3 | 49/50 | 49/50 | 53 |
| NC | Harnett | 841 | 1 | 0/50 | 27/50 | 454 | 340 | 0 | 0/50 | 0/50 | 0 |
| SC | Colleton | 862 | 3 | 0/50 | n/a (nospec) | 0 | 318 | 0 | 0/50 | n/a (nospec) | 0 |
| NC | Guilford | 17 | 13 | 0/4 | 3/4 | 3 | 1159 | 1097 | 0/50 | 0/50 | 0 |
| SC | Pickens | 1022 | 0 | 0/50 | n/a (nospec) | 0 | 92 | 0 | 1/50 | n/a (nospec) | 2 |
| NC | Hyde | 470 | 446 | 0/24 | 24/24 | 24 | 545 | 539 | 0/6 | 0/6 | 0 |
| NC | Pitt | 230 | 10 | 0/50 | 50/50 | 220 | 676 | 661 | 1/15 | 1/15 | 1 |
| NC | Surry | 731 | 41 | 0/50 | 50/50 | 690 | 1 | 0 | 1/1 | 1/1 | 1 |
| NC | Yadkin | 497 | 0 | 0/50 | 49/50 | 487 | 215 | 0 | 0/50 | 0/50 | 0 |
| NC | Person | 351 | 37 | 0/50 | 31/50 | 195 | 218 | 0 | 0/50 | 0/50 | 0 |
| NC | Cleveland | 363 | 7 | 50/50 | 50/50 | 356 | 179 | 6 | 2/50 | 8/50 | 28 |
| NC | Stanly | 331 | 1 | 0/50 | 50/50 | 330 | 208 | 1 | 0/50 | 0/50 | 0 |
| NC | Haywood | 398 | 1 | 0/50 | 50/50 | 397 | 134 | 1 | 0/50 | 0/50 | 0 |
| NC | Chowan | 520 | 0 | 0/50 | 0/50 | 0 | 6 | 0 | 0/6 | 0/6 | 0 |
| NC | Onslow | 443 | 5 | 0/50 | 50/50 | 438 | 38 | 0 | 0/38 | 0/38 | 0 |
| NC | Burke | 14 | 2 | 0/12 | 12/12 | 12 | 451 | 1 | 0/50 | 49/50 | 441 |
| SC | Sumter | 96 | 1 | 50/50 | 50/50 | 95 | 367 | 1 | 1/50 | 0/50 | 7 |
| SC | Berkeley | 41 | 0 | 0/41 | 0/41 | 0 | 409 | 0 | 0/50 | 0/50 | 0 |
| SC | Williamsburg | 3 | 1 | 0/2 | n/a (nospec) | 0 | 444 | 1 | 1/50 | n/a (nospec) | 9 |
| NC | Orange | 1 | 0 | 0/1 | 1/1 | 1 | 446 | 0 | 0/50 | 0/50 | 0 |
| NC | Granville | 389 | 0 | 0/50 | 50/50 | 389 | 54 | 0 | 0/50 | 0/50 | 0 |
| SC | Richland | 430 | 430 | - | - | 0 | 0 | 0 | - | - | 0 |
| NC | Bertie | 348 | 0 | 0/50 | 50/50 | 348 | 4 | 0 | 0/4 | 0/4 | 0 |
| NC | Jones | 255 | 1 | 0/50 | 50/50 | 254 | 91 | 0 | 0/50 | 0/50 | 0 |
| NC | Union | 335 | 0 | 0/50 | 50/50 | 335 | 10 | 0 | 8/10 | 8/10 | 8 |
| SC | Spartanburg | 118 | 13 | 0/50 | n/a (nospec) | 0 | 220 | 3 | 5/50 | n/a (nospec) | 22 |
| NC | Alamance | 271 | 0 | 0/50 | 50/50 | 271 | 53 | 0 | 0/50 | 0/50 | 0 |
| NC | Catawba | 299 | 0 | 0/50 | 50/50 | 299 | 17 | 1 | 0/16 | 0/16 | 0 |
| NC | Nash | 262 | 0 | 0/50 | 50/50 | 262 | 35 | 0 | 0/35 | 0/35 | 0 |
| NC | Madison | 47 | 0 | 0/47 | 47/47 | 47 | 246 | 201 | 0/45 | 0/45 | 0 |
| NC | Moore | 12 | 0 | 0/12 | 12/12 | 12 | 272 | 0 | 0/50 | 0/50 | 0 |
| NC | Warren | 194 | 0 | 0/50 | 50/50 | 194 | 80 | 0 | 0/50 | 1/50 | 2 |
| NC | Johnston | 271 | 0 | 0/50 | 40/50 | 217 | 0 | 0 | - | - | 0 |
| NC | Pender | 264 | 2 | 0/50 | 49/50 | 257 | 4 | 0 | 0/4 | 0/4 | 0 |
| SC | Lancaster | 256 | 0 | 0/50 | 0/50 | 0 | 3 | 0 | 0/3 | 0/3 | 0 |
| SC | Charleston | 32 | 12 | 0/20 | n/a (nospec) | 0 | 215 | 1 | 22/50 | n/a (nospec) | 94 |
| NC | Lee | 247 | 1 | 0/50 | 50/50 | 246 | 0 | 0 | - | - | 0 |
| SC | McCormick | 119 | 0 | 0/50 | n/a (nospec) | 0 | 117 | 0 | 0/50 | n/a (nospec) | 0 |
| NC | Currituck | 157 | 1 | 0/50 | 50/50 | 156 | 65 | 0 | 0/50 | 0/50 | 0 |
| NC | Durham | 218 | 2 | 0/50 | 50/50 | 216 | 0 | 0 | - | - | 0 |
| NC | Wake | 216 | 0 | 0/50 | 50/50 | 216 | 0 | 0 | - | - | 0 |
| NC | Gates | 118 | 118 | - | - | 0 | 92 | 92 | - | - | 0 |
| NC | Graham | 83 | 0 | 0/50 | 50/50 | 83 | 124 | 0 | 0/50 | 0/50 | 0 |
| NC | Pasquotank | 205 | 1 | 0/50 | 25/50 | 102 | 1 | 0 | 0/1 | 0/1 | 0 |
| NC | Iredell | 169 | 0 | 0/50 | 48/50 | 162 | 26 | 0 | 0/26 | 0/26 | 0 |
| SC | Florence | 191 | 1 | 0/50 | n/a (nospec) | 0 | 1 | 1 | - | - | 0 |
| NC | Forsyth | 172 | 1 | 0/50 | 47/50 | 161 | 13 | 0 | 7/13 | 7/13 | 7 |
| NC | Bladen | 76 | 0 | 0/50 | 49/50 | 74 | 107 | 0 | 0/50 | 0/50 | 0 |
| NC | Wilson | 179 | 0 | 0/50 | 50/50 | 179 | 0 | 0 | - | - | 0 |
| NC | Craven | 141 | 5 | 0/50 | 0/50 | 0 | 35 | 0 | 0/35 | 0/35 | 0 |
| NC | Cumberland | 174 | 1 | 0/50 | 50/50 | 173 | 0 | 0 | - | - | 0 |
| NC | Martin | 167 | 0 | 0/50 | 50/50 | 167 | 2 | 0 | 0/2 | 0/2 | 0 |
| NC | New Hanover | 165 | 6 | 0/50 | 47/50 | 149 | 2 | 0 | 2/2 | 2/2 | 2 |
| NC | Northampton | 165 | 0 | 0/50 | 50/50 | 165 | 0 | 0 | - | - | 0 |
| NC | Chatham | 162 | 0 | 0/50 | 50/50 | 162 | 2 | 0 | 0/2 | 0/2 | 0 |
| NC | Halifax | 164 | 0 | 0/50 | 50/50 | 164 | 0 | 0 | - | - | 0 |
| NC | Buncombe | 38 | 5 | 2/33 | 2/33 | 2 | 124 | 0 | 50/50 | 50/50 | 124 |
| NC | Wayne | 148 | 2 | 0/50 | 50/50 | 146 | 0 | 0 | - | - | 0 |
| NC | Watauga | 99 | 0 | 0/50 | 50/50 | 99 | 49 | 0 | 0/49 | 0/49 | 0 |
| NC | Henderson | 64 | 3 | 48/50 | 47/50 | 59 | 83 | 68 | 11/15 | 14/15 | 14 |
| NC | Gaston | 119 | 4 | 46/50 | 45/50 | 106 | 27 | 0 | 0/27 | 0/27 | 0 |
| SC | York | 2 | 0 | 2/2 | 2/2 | 2 | 141 | 0 | 0/50 | 0/50 | 0 |
| NC | Washington | 141 | 0 | 0/50 | 50/50 | 141 | 0 | 0 | - | - | 0 |
| SC | Horry | 12 | 3 | 0/9 | 6/9 | 6 | 128 | 1 | 0/50 | 0/50 | 0 |
| NC | Rockingham | 140 | 0 | 0/50 | 49/50 | 137 | 0 | 0 | - | - | 0 |
| NC | Dare | 138 | 3 | 0/50 | 50/50 | 135 | 0 | 0 | - | - | 0 |
| SC | Oconee | 126 | 13 | 0/50 | n/a (nospec) | 0 | 9 | 4 | 0/5 | n/a (nospec) | 0 |
| NC | Transylvania | 2 | 1 | 1/1 | 1/1 | 1 | 131 | 0 | 0/50 | 0/50 | 0 |
| SC | Dillon | 73 | 0 | 0/50 | n/a (nospec) | 0 | 54 | 0 | 1/50 | n/a (nospec) | 1 |
| NC | Robeson | 125 | 0 | 0/50 | 50/50 | 125 | 1 | 0 | 0/1 | 0/1 | 0 |
| NC | Hertford | 117 | 0 | 0/50 | 50/50 | 117 | 0 | 0 | - | - | 0 |
| SC | Marlboro | 0 | 0 | - | - | 0 | 116 | 0 | 50/50 | n/a (nospec) | 116 |
| NC | Lincoln | 5 | 5 | - | - | 0 | 105 | 2 | 2/50 | 13/50 | 27 |
| NC | Jackson | 109 | 1 | 0/50 | 50/50 | 108 | 1 | 1 | - | - | 0 |
| NC | Pamlico | 107 | 0 | 0/50 | 50/50 | 107 | 0 | 0 | - | - | 0 |
| NC | Greene | 104 | 0 | 0/50 | 48/50 | 100 | 0 | 0 | - | - | 0 |
| NC | Camden | 103 | 0 | 0/50 | 0/50 | 0 | 0 | 0 | - | - | 0 |
| NC | Anson | 85 | 7 | 0/50 | 50/50 | 78 | 15 | 0 | 0/15 | 0/15 | 0 |
| SC | Barnwell | 1 | 0 | 1/1 | 0/1 | 1 | 93 | 0 | 0/50 | 0/50 | 0 |
| NC | McDowell | 12 | 2 | 10/10 | 10/10 | 10 | 82 | 0 | 18/50 | 25/50 | 41 |
| NC | Montgomery | 85 | 0 | 0/50 | 50/50 | 85 | 0 | 0 | - | - | 0 |
| NC | Alleghany | 41 | 0 | 0/41 | 0/41 | 0 | 40 | 0 | 0/40 | 0/40 | 0 |
| NC | Caswell | 80 | 0 | 0/50 | 50/50 | 80 | 0 | 0 | - | - | 0 |
| NC | Caldwell | 78 | 1 | 0/50 | 44/50 | 68 | 0 | 0 | - | - | 0 |
| SC | Laurens | 70 | 7 | 0/50 | n/a (nospec) | 0 | 7 | 0 | 0/7 | n/a (nospec) | 0 |
| NC | Carteret | 65 | 4 | 0/50 | 49/50 | 60 | 10 | 2 | 0/8 | 0/8 | 0 |
| NC | Mitchell | 67 | 0 | 50/50 | 50/50 | 67 | 6 | 0 | 0/6 | 0/6 | 0 |
| NC | Ashe | 63 | 0 | 0/50 | 50/50 | 63 | 1 | 0 | 0/1 | 0/1 | 0 |
| NC | Tyrrell | 63 | 0 | 0/50 | 48/50 | 60 | 0 | 0 | - | - | 0 |
| SC | Chesterfield | 1 | 0 | 0/1 | n/a (nospec) | 0 | 57 | 0 | 0/50 | n/a (nospec) | 0 |
| SC | Anderson | 14 | 12 | 0/2 | n/a (nospec) | 0 | 35 | 3 | 2/32 | n/a (nospec) | 2 |
| NC | Yancey | 49 | 0 | 0/49 | 0/49 | 0 | 0 | 0 | - | - | 0 |
| NC | Rowan | 20 | 0 | 0/20 | 3/20 | 3 | 29 | 0 | 29/29 | 4/29 | 29 |
| SC | Kershaw | 41 | 0 | 40/41 | n/a (nospec) | 40 | 7 | 0 | 1/7 | n/a (nospec) | 1 |
| SC | Aiken | 0 | 0 | - | - | 0 | 42 | 0 | 0/42 | 0/42 | 0 |
| NC | Sampson | 25 | 0 | 0/25 | 25/25 | 25 | 14 | 0 | 0/14 | 0/14 | 0 |
| NC | Stokes | 34 | 0 | 0/34 | 34/34 | 34 | 0 | 0 | - | - | 0 |
| NC | Wilkes | 32 | 0 | 0/32 | 32/32 | 32 | 0 | 0 | - | - | 0 |
| NC | Vance | 5 | 0 | 0/5 | 0/5 | 0 | 26 | 0 | 0/26 | 0/26 | 0 |
| SC | Newberry | 24 | 0 | 0/24 | n/a (nospec) | 0 | 5 | 0 | 0/5 | n/a (nospec) | 0 |
| SC | Orangeburg | 13 | 3 | 0/10 | 0/10 | 0 | 11 | 1 | 0/10 | 0/10 | 0 |
| NC | Polk | 19 | 18 | 1/1 | 1/1 | 1 | 2 | 2 | - | - | 0 |
| SC | Greenwood | 17 | 0 | 0/17 | 17/17 | 17 | 3 | 0 | 0/3 | 0/3 | 0 |
| NC | Davie | 1 | 1 | - | - | 0 | 14 | 0 | 0/14 | 0/14 | 0 |
| SC | Cherokee | 11 | 10 | 0/1 | n/a (nospec) | 0 | 2 | 1 | 0/1 | n/a (nospec) | 0 |
| SC | Dorchester | 5 | 2 | 0/3 | n/a (None) | 0 | 5 | 2 | 2/3 | n/a (None) | 2 |
| SC | Union | 9 | 7 | 0/2 | n/a (nospec) | 0 | 0 | 0 | - | - | 0 |
| SC | Beaufort | 9 | 9 | - | - | 0 | 0 | 0 | - | - | 0 |
| SC | Fairfield | 4 | 4 | - | - | 0 | 4 | 4 | - | - | 0 |
| SC | Lee | 3 | 0 | 0/3 | n/a (nospec) | 0 | 3 | 0 | 0/3 | n/a (nospec) | 0 |
| NC | Cherokee | 2 | 0 | 0/2 | 2/2 | 2 | 4 | 0 | 4/4 | 4/4 | 4 |
| SC | Greenville | 0 | 0 | - | - | 0 | 6 | 0 | 0/6 | 0/6 | 0 |
| SC | Calhoun | 1 | 0 | 1/1 | n/a (nospec) | 1 | 4 | 0 | 0/4 | n/a (nospec) | 0 |
| NC | Cabarrus | 3 | 1 | 0/2 | 2/2 | 2 | 2 | 0 | 0/2 | 0/2 | 0 |
| SC | Georgetown | 1 | 1 | - | - | 0 | 4 | 0 | 0/4 | n/a (nospec) | 0 |
| SC | Edgefield | 2 | 0 | 0/2 | n/a (nospec) | 0 | 2 | 0 | 0/2 | n/a (nospec) | 0 |
| SC | Darlington | 0 | 0 | - | - | 0 | 2 | 0 | 0/2 | 0/2 | 0 |
| SC | Lexington | 0 | 0 | - | - | 0 | 2 | 0 | 0/2 | 0/2 | 0 |
| NC | Edgecombe | 2 | 0 | 0/2 | 2/2 | 2 | 0 | 0 | - | - | 0 |
| NC | Perquimans | 1 | 1 | - | - | 0 | 1 | 1 | - | - | 0 |
| SC | Clarendon | 1 | 1 | - | - | 0 | 1 | 1 | - | - | 0 |
| SC | Jasper | 0 | 0 | - | - | 0 | 1 | 0 | 0/1 | 0/1 | 0 |
| NC | Hoke | 1 | 0 | 1/1 | 0/1 | 1 | 0 | 0 | - | - | 0 |
| SC | GEORGETOWN | 1 | 1 | - | - | 0 | 0 | 0 | - | - | 0 |
| NC | (blank county) | 1 | 1 | - | - | 0 | 0 | 0 | - | - | 0 |
| NC | Richmond | 1 | 0 | 0/1 | 1/1 | 1 | 0 | 0 | - | - | 0 |

Projected from samples (not a promise): about **19,374** of 27,792 value gaps and **1,210** of 15,751 address gaps.
