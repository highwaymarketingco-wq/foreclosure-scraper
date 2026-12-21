# Source hunt, 2026-12-21

Standing job from the owner (via the parent session): rank the core footprint's (18 counties,
Western NC + Upstate SC per `config.py`'s `SC_COUNTIES`/`NC_COUNTIES`) remaining gaps by rows
affected, find free public sources for the top ones, verify live before building, land through
the normal scraper/enricher + `run_scoped_scrapers.py` + `with_board_lock.sh` pipeline. HUD, SC
voter data and NC judicial-sale law excluded. CAPTCHA-walled finds go to Hermes, not built here.

## Ranking (fresh `gap_matrix` regen, 2026-12-21, 987,081-row board)

Regenerated `gap_matrix_2026-12-21.json` rather than trusting the 12-16 snapshot. Filtered to
the 18-county core footprint, `sourced-not-built` class (a free source is already identified,
nothing built yet), ranked by `est_rows_affected`:

| # | County/State | Column | Rows | Source named by gap_matrix |
|---|---|---|---:|---|
| 1 | SC Union | `vacant_lot` | 1554 | county parcel layer (ArcGIS) |
| 2 | SC Pickens | `lien_priority` | 607 | Harris AcclaimWeb register adapter |
| 3 | SC Spartanburg | `lien_priority` | 559 | Logan Systems "The Lookup" (newer deployment), search.spartanburgdeeds.com |
| 4 | NC McDowell | `lien_priority` | 48 | Logan Systems "The Lookup" PHP, search.mcdowelldeeds.com |
| 5 | NC Transylvania | `lien_priority` | 25 | "The Lookup" (repo's `rod/logan.py`) |
| 6 | NC Mitchell | `lien_priority` | 12 | Logan Systems "The Lookup" PHP, search.mitchelldeeds.com |
| 7 | SC Laurens | `lien_priority` | 10 | "Online Record System" (NameSearch.php/NamePick.php) |
| 8 | SC Union | `lien_priority` | 7 | Cott Systems RecordRoom, recordroom.cottsystems.com |
| 9 | SC Anderson | `lien_priority` | 5 | ACPASS (county-built CGI) |

The `no source known` class for the core footprint (storm_damage across 13 counties,
jail_booking_new for McDowell/Mitchell) was cross-checked against `docs/HANDOFF.md` (items 121
and the mid-Dec jail_booking_new note) and `declined_registry.json` and confirmed ALL already
closed dead ends despite large `est_rows_affected` numbers — not reopened, per "skip the
dead-ends list unless you have a new angle." None of the 9 `sourced-not-built` rows above
overlap any existing `declined_registry.json` entry.

## #1 SC Union `vacant_lot` (1554 rows) — REJECTED, and a real bug found along the way

**Disposition: not built. The "source" gap_matrix and `parcel_cache.py` pointed at was wrong
county data. Config entry removed; question reopened as genuinely unresearched.**

`parcel_cache.py`'s `SC_DUAL_LAYERS["Union"]` (added 2026-11-29, relocated 2026-12-14) pointed
`resolve_layer_cfg("Union", "SC")` at
`https://services8.arcgis.com/7YUdLQ8pDBKU1XYI/arcgis/rest/services/Parcels/FeatureServer/4`.
The existing code's own "JOIN PROBLEM" comment said the parcel-id join
(`scripts/backfill_union_vacant_lot.py`) found zero matches against the 1,496 Union SC board
rows (different id schemes entirely) and suggested an address-based join as the next thing to
try (the `enrichment_bt_parcel_info.py` precedent, via `verification/core.py`'s
`address_key()`/`address_relation()`).

Built a one-off prototype of that address join (bucketed by `address_key()`'s `(number, name)`,
confirmed via `address_relation() == "match"`) against the real cached `union_sc.sqlite`
(118,653 id-variant rows) and 932 Union SC board rows with a usable `street_address`. Yield: only
14 real address matches (792 board rows had no matching address bucket in the cache at all —
spot-checked several, genuinely different streets, not a normalization bug). Of the 14, the
existing vacant/improved signal gate (`has_other_signal` / `sqft==0`) gave 7 vacant, 7 improved.

**Before trusting those 7, inspected the actual owner names and values** (CLAUDE.md's "Silent
success" discipline — check content, not just match counts). One: `315 N CHURCH ST`,
owner `WEST SHORE WAXHAW LLC`, `market_value=$61,587,000`, `acreage=9.321`, flagged "vacant"
purely because `living_sqft=0`. A $61.5M "vacant lot" is implausible. The other owners included
`MARSHVILLE UNITED METHODIST CHURCH`, `WINGATE UNIVERSITY INC`, `TOWN OF MARSHVILLE` — all real,
specific Union County **NORTH CAROLINA** names (Marshville and Wingate are towns near Monroe,
NC, nowhere near SC).

Verified directly against the live ArcGIS service: every sampled row has `CURR_STATE="NC"`,
`CURR_CITY` values are all real NC towns (Marshville, Oakboro, Concord, Cornelius, Indian Trail,
Matthews — all near Charlotte), and the layer's own spatial reference is wkid 102719 (NC State
Plane). **This "Union SC" parcel layer is Union County, North Carolina's data.** The 2026-11-29
session that added it reached the URL by guessing a services8.arcgis.com org rather than from
the county's own site, and never checked CURR_STATE/CURR_CITY before trusting it.

No board rows were corrupted by this: the parcel-id join (the only thing ever run against it)
found zero matches, since the two id schemes never overlapped. But the address-based join this
session was prototyping DOES match real addresses (14 of 932) and would have been the first
thing to actually write NC parcel data (market values, acreage, sqft) onto SC board rows under
a `vacant_lot` label, had it been built without this check.

**Fix applied (not yet merged — see below):**
- Removed the broken `SC_DUAL_LAYERS["Union"]` entry from `parcel_cache.py`, replaced with a
  comment documenting the finding so it can't silently resurface. `resolve_layer_cfg("Union",
  "SC")` now correctly returns `None` again (the pre-2026-11-29, pre-bug behavior); the
  bare-name NC OneMap fallback (`resolve_layer_cfg("Union")`) is unaffected and still correct
  (confirmed by test).
- Quarantined the local `data/parcel_cache/union_sc.sqlite` cache file (moved to
  `data/parcel_cache/_quarantined_2026-12-21/union_sc.sqlite.WRONG_COUNTY_is_union_nc` on the
  main checkout) so no `lookup()`/`lookup_with_tier()` call can silently read wrong-county data
  from the stale file even after the config is removed (reads go straight to the sqlite file by
  path, not through the config).
- Removed one `declined_registry.json` entry whose reasoning depended on this wrong layer's
  schema: `SC/Union/lt_elderly_disabled` ("DESC1_DESC is institutional, not personal
  exemption") — that conclusion was drawn from Union County NC's tax-exemption codes, not SC's.
  Reopened as genuinely unresearched (not silently re-declined off a guess). Checked every
  other SC Union declined_registry entry (`lt_tax_sale_overage`, `code_enforcement`,
  `condemned`, `vacancy`, `vacant`, `comps`) — none of the others depend on this layer; their
  research is independent and stands.
- Updated two test files that pinned the (wrong) layer's shape
  (`tests/test_parcel_cache_union_vacant_lot_2026_12_02.py`,
  `tests/test_parcel_cache_new_sources_2026_10_07.py`) and one that referenced it in a docstring
  (`tests/test_lt_elderly_disabled_round14_2026_12_02.py`) to instead pin the corrected state
  (no SC Union parcel_cache entry exists; `resolve_layer_cfg("Union","SC")` is `None`;
  `resolve_layer_cfg("Union")` still correctly falls back to NC OneMap). Full affected suite
  (125 tests across these + `test_nc_onemap_parcels.py` + `test_prior_correction_points.py`)
  passes.

**Still open:** no known working free source for SC Union's own parcel-level owner/value/sqft
data. `unionsc.wthgis.com` (WTH tgis platform, dsid=984, confirmed genuinely Union SC's own data
on 2026-11-29) is real but its `getftr.aspx` detail response carries only a bare CAMA ID — no
owner/value fields — and its name-search endpoint returns an empty ASP.NET WebForms shell; not
revisited this round given time already spent. SC Union `vacant_lot` and the reopened
`lt_elderly_disabled` question both stay unbuilt pending a real source.

## Next

Continuing down the ranked list: #2 SC Pickens `lien_priority` (607, Harris AcclaimWeb) next.
