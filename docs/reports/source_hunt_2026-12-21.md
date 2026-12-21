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

## #2 SC Pickens `lien_priority` (607 rows) — built and verified, NOT yet landed (blocked on a pipeline decision)

Checked first per the new "nothing gets redone" rule: `git log` on `rod/enrich.py` and the
acclaim modules, `docs/HANDOFF.md`, `declined_registry.json`. Nothing declines this column for
Pickens; HANDOFF item 692 documents Harris AcclaimWeb already wired for Pickens/Horry via a
*different* module (`enrichment_generic_rod.py`, producing `raw['rod_chain']`) — not the same
thing gap_matrix is asking for here, which is specifically `raw['lien_priority']`, produced only
by `rod/enrich.py`.

`rod/enrich.py`'s `VENDORS` dict dispatches by `(state, county)` to one of 4 register-vendor
modules (CCHS, Aumentum, Cott, Kofile) plus, since a prior session's fix (`5702d857f`), a 5th
for Gates NC (`nc_ccs_name_search.py` — a working reader that existed but was never registered).
Found the exact same bug class a second time: `rod/acclaim_names.py` already implements the
required `search_by_name(state, county, name, max_docs)` interface for Horry and Pickens SC
(built for `enrichment_generic_rod.py`'s use, fully `RodDoc`-compatible) but was **never
registered in VENDORS either**.

**Live-verified 2026-12-21** (not just read the code): walked the real AcclaimWeb session flow
by hand (disclaimer, form, name-tree, grid) and confirmed the site structure is unchanged since
the module's 2026-10-07 docstring claim. Along the way found a second real bug:
`check_search_reply()` only recognized two error shapes (`"No names found"` and a wrapped
`ShowError('...')` call) — but Pickens' real "too broad" response is a bare plain-text sentence
("The number of results exceeded the maximum limit, please change your search criteria."),
which fell through as `None` (looks like a name list), got parsed as zero names, and was
reported as a clean "searched, found nothing" — a silent false negative on every common surname
or institutional name (confirmed with "Pickens County" and bare "Smith"), not just an edge case.
Fixed with a 2-line pattern addition; the caller's own `too many|exceed|narrow` truncation check
already existed and now actually fires.

With that fixed, ran a real narrow-window query (`SMITH AARON`, since `owner_query()` needs a
real first+last pair to match the register's per-person tree nodes) and got back 5 real,
correctly-parsed instruments (a DEED, a MORTGAGE, two POAs, book/page/instrument numbers, a real
parcel ID `4163-00-49-8266`) recorded December 2024 through September 2026. `compute_priority()`
on these produced a sensible `LienPosition` ("1st-position foreclosure, clean title — junior
liens get wiped out"). Wired `acclaim_names` into `VENDORS` for `("SC","Pickens")` and
`("SC","Horry")` (built from `ACCLAIM_NAME_COUNTIES` itself, not a hand-copied list, so a county
added there later is picked up automatically). Added `tests/test_rod_enrich_vendors.py` (no
existing test coverage for `VENDORS` at all) and a case in `tests/test_rod_acclaim_names.py` for
the `check_search_reply` fix. Full affected suite (35 tests) passes.

**NOT landed — blocked on a decision, not a bug.** `main.py` gates the entire `rod.enrich`
pipeline behind `ROD_ENRICH_ON=1`, OFF by default since 2026-06-16, with its own comment: "the
CCHS/Aumentum/Cott/Kofile vendor portals migrated to iframe apps and currently match 0 (27 min
for 0 hits)... gated off by default so it doesn't burn wall-clock." I did not flip this flag or
touch `main.py`: doing so would also re-enable 4 vendors I have not re-verified today (that
comment is 6 months stale), adding real wall-clock cost to every future `main.py` run on a
decision that is the owner's to make, not mine to make unilaterally on a shared pipeline file
multiple other sessions are concurrently touching. The acclaim_names path itself is fast (a few
seconds per name, confirmed above) and independent of the other 4 vendors' iframe problem, so
splitting the gate (run acclaim_names unconditionally, keep the other 4 behind `ROD_ENRICH_ON`)
would be the natural next step once someone signs off on touching `main.py`'s enrichment gating.

Flagged the `main.py` gating decision to the parent.

## #3 SC Spartanburg `lien_priority` (559 rows) — built and verified, same gating block

Checked first per the "nothing gets redone" rule: git log on `rod/sc_lookup.py` and `rod/
enrich.py`, HANDOFF.md (item 693 already documents a Spartanburg chain reader, but that is
`enrichment_generic_rod.py`'s `rod_chain` output, a different `raw` key -- not this column),
`declined_registry.json` (nothing declines it).

The exact same bug a third time: `rod/sc_lookup.py` ("The Lookup", Logan Systems' newer
DataTables build, built for `enrichment_generic_rod.py`'s `rod_chain` output) already implements
`search_by_name(state, county, name, max_docs)`, the interface `rod/enrich.py`'s `VENDORS` needs,
but was never registered there either.

**Live-verified 2026-12-21.** A narrow-window query (`SMITH JOHN`, date-bounded to mid-2024
onward) returned 19 real instruments, truncated (more exist outside the window) -- deeds,
mortgages, a cancellation, real book/page/instrument numbers, dates through December 2026. A
second check against the real production call shape (`search_by_name` with no date bound at
all, the way `rod/enrich.py`'s dispatch actually calls it) took about 35 seconds for this common
name but returned 10 correctly-parsed real documents -- slower than AcclaimWeb (Pickens' lookup
answers in a couple of seconds), since this platform pulls the full pick list across the site's
entire historical range when no date is given, but bounded and correct, not hanging.

Wired `sc_lookup` into `VENDORS` for `("SC","Spartanburg")`, built from `SC_LOOKUP_COUNTIES`
itself. Extended `tests/test_rod_enrich_vendors.py` to cover both this and the Pickens/Horry
wiring generically (one loop over each module's own county constant, not two near-duplicate
test bodies). Full set of tests importing the touched modules (31 total) passes; whole-repo
`pytest --collect-only` (16,986 tests) shows no import breakage.

**Same landing block as Pickens:** this is also gated off by `main.py`'s `ROD_ENRICH_ON=1`
default-off switch, for the same reason -- not touched this session, flagged to the owner
alongside the Pickens decision.

## Remaining ranked items (85 + 22 rows): checked, not built -- real builds, not wiring fixes

Checked what each remaining `lien_priority` item actually needs before starting any of them,
per the "nothing gets redone" rule:

- **NC McDowell (48) / Transylvania (25) / Mitchell (12), 85 rows.** All three are configured in
  `rod/logan.py`'s `LOGAN_COUNTIES` -- but that module only has `discover_recent_nods()` and
  image-fetch helpers for its own NOD-sweep purpose, no `search_by_name()`. This is NOT the same
  "built reader, never wired" bug as Pickens/Spartanburg/Gates: a name-search adapter for these
  three would be a real build from scratch, not a one-line VENDORS registration.
- **SC Laurens (10).** "Online Record System" (NameSearch.php/NamePick.php, the repo's own
  `rod/logan.py` comment calls this "older Logan" -- a different, older platform from "The
  Lookup"). No existing adapter found.
- **SC Union (7).** Cott Systems RecordRoom -- a different flavor from the already-wired
  `rod/cott.py` (`COTT_COUNTIES`, which covers a different Cott product). No existing adapter
  found for RecordRoom specifically.
- **SC Anderson (5).** ACPASS (county-built CGI), to 2026-02-20 (HANDOFF item mentions ACPASS
  elsewhere for a different purpose, `tests/test_rod_anderson_acpass.py` exists) -- worth a closer
  look next, since infrastructure may already partly exist, but not checked in depth this session.

All six also share the identical `main.py` `ROD_ENRICH_ON` landing block as Pickens/Spartanburg
either way, so none of them produce board rows without that decision regardless of whether a
reader gets built.

## Owner decision (2026-12-21): land via a standalone backfill, not the gate

Do not flip `main.py`'s `ROD_ENRICH_ON` and do not touch its gate: the full pipeline hasn't had a
complete run since October, so flipping it lands nothing today regardless, and it would also
re-attempt the 4 vendors (CCHS/Aumentum/Cott/Kofile) already confirmed broken in June. Instead,
`scripts/backfill_rod_lien_priority.py` runs ONLY the three newly-wired vendors (acclaim_names for
Pickens/Horry, sc_lookup for Spartanburg) directly against board rows that already satisfy
lien_priority's own `has_rod` gate (raw['rod'] or raw['liens'] already true) but have no
raw['lien_priority'] yet. It writes through `patch_existing_rows` under `with_board_lock.sh`,
records a truncated search (query matched too many names) as not-searched rather than a false
negative, and is idempotent (a second run selects zero already-done rows). See
`docs/DONE_LEDGER.md` for landing status and row counts once the real run completes.

## Correction: McDowell/Transylvania/Mitchell/Laurens/Union/Anderson are NOT missing adapters

The original survey below said these 6 items "checked, not built -- real builds, not wiring
fixes" because `rod/logan.py`'s `LOGAN_COUNTIES` has no `search_by_name()`. That check stopped at
the wrong module. `enrichment_generic_rod.py`'s `ROD_CONFIG` (the registry that drives raw['rod']
production, dispatched by a dynamic `importlib.import_module()` that doesn't show up in a plain
grep for `import <module>`) already has all 6 counties assigned to a module that DOES implement
`search_by_name()`: McDowell/Transylvania/Mitchell -> `rod/nc_lookup.py`; Laurens ->
`rod/sc_online_record_system.py`; Union -> `rod/sc_recordroom.py`; Anderson ->
`rod/anderson_acpass_rod.py`. This is the exact same "built reader, never wired into rod/enrich.py's
VENDORS for lien_priority" pattern as Pickens/Horry/Spartanburg -- a wiring fix, not a new build.
Owner decision 2026-12-21: skip these for now anyway, too small (107 rows combined: 48+25+12 NC,
10+7+5 SC) to build today; the correction is recorded so a future session doesn't re-derive "needs
a new adapter" and actually try to build one from scratch.

## Sweep: other built-but-never-called reader modules (owner request, 2026-12-21)

`scripts/pipeline_wiring.py`'s `unwired()` (the codebase's existing dead-module checker) does not
cover this layer at all -- it only tracks top-level `enrichment_*`/scraper modules reached from
`main.py`'s own call tree, and every one of the 24 `rod/*.py` + `nc_ccs_name_search.py` modules
with a `search_by_name()`-shaped reader is a leaf imported by dynamic string (either
`rod/enrich.py`'s literal `from . import` list, which `unwired()` does see, or
`enrichment_generic_rod.py`'s `ROD_CONFIG` dynamic `importlib.import_module()` dispatch, which it
does not). Manually swept all 24: beyond the 3 fixed today (acclaim_names, sc_lookup; Gates
NC/nc_ccs_name_search was the 2026-12-16 precedent) and the 4 wiring-not-build gaps above, every
other module is already registered somewhere -- `ROD_CONFIG` covers 17 of them directly. Three
(`nc_harris`, `nc_logan_remote`, `nc_logan_blazor`) are registered in `ROD_CONFIG` but deliberately
disabled by default (a 3rd tuple element `"0"`), covering non-core NC counties (Mecklenburg,
Carteret, Moore, Davie, Yadkin, Vance, Martin, Cherokee-NC, Bladen, Ashe, Northampton, Warren,
Swain, Catawba, Cumberland, Union-NC, Cabarrus, Chatham, Sampson, Wilkes) -- gated off on purpose,
not forgotten, and outside the 18-county core footprint this source hunt targets. `rod/logan_render.py`
looked orphaned by the same grep (no `from . import logan_render` or dotted-call match) but is
actually imported directly by `enrichment_spartanburg_rod.py` -- a slower, separate headless-
browser path for Spartanburg that `rod/sc_lookup.py`'s own module docstring says it was built to
replace (`sc_lookup.py`: "~25s and one Chromium per owner... the browser is not needed"). No
genuinely-orphaned ROD reader modules remain beyond what was already fixed today.

## Next: re-ranking toward tens-of-thousands-of-rows sources

Per the owner's follow-up (2026-12-21): after lien_priority's 3 counties land, rank by size using
`docs/reports/fleet_audit_2026-12-21.md`'s column table rather than continuing county-by-county.
Columns with NO running loop anywhere, board-wide (not core-footprint-limited): `atty_rod_lien_
checked` 797,980 cells, `liens` 796,868, `repeat_tax_loss` 669,721, `vacant_lot` 643,418, `atty_
deed_ref` 563,762, `atty_legal_description` 479,077, `marriage_license` 385,823, `email` 357,580,
`code_enforcement` 357,493. GIS-attribute-fed columns (beds_baths/sqft/lot_size/assessed_value)
sit at 1,656,390 cells moving 1k-3k rows/day. `liens`/`atty_rod_lien_checked` look like they may be
the SAME underlying `raw['rod']`/`raw['liens']` field `enrichment_generic_rod.py` already produces,
just not running board-wide (ROD_CONFIG only covers ~40 counties with per-county lookup caps) --
worth checking whether that's a scale-up of existing machinery rather than a new source, before
assuming a brand-new statewide portal is needed. Not yet investigated past reading the audit table;
picking this up next once the backfill lands.
