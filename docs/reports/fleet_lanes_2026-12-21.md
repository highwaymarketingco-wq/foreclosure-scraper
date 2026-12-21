# Fleet lanes, 2026-12-21 (evening, updated with the no-loop-column follow-up)

Scope: what each machine is running right now, which county/source/field each lane
targets, and the three new lanes added this session. Builds on the independent,
more thorough audit at `docs/reports/fleet_audit_2026-12-21.md` (taken ~17:30-18:40
UTC today) rather than re-deriving its duplication/pace findings — that report is
the authority on what is reworking rows or saving nothing; this one is the authority
on what was added after it and verified live via direct `ps aux`/SSH checks around
18:30-19:10 UTC.

## Per-machine inventory (live-checked ~18:30-19:10 UTC)

### Mac (cashhigh@Desktop, docs/listings.json.gz file board, 987,081 rows)
Cron (`crontab -l`): `supervise_incarceration_backfill.sh` (SC+NC, */5min),
`supervise_bop_federal_backfill.sh` (*/5min), `supervise_verify_sweep_combined.sh`
(*/5min, 13 signals incl. comps), `supervise_comps_verify.sh` (*/5min, deliberate
no-op since 12/15 per fleet_audit), `supervise_gaston_rod_batch.sh` (ROD lien check,
*/10min, exhausted per fleet_audit), `checkpoint_board_commit.py` (4h, git push),
`sync_vm3_patch_exports.py` (3h, merges VM3's `patch_export/`), `run_sc_sos_entity.py`
(4h, max 10 targets).
Standalone (not cron): **`unattended_vm2_loop.sh`** — Greenville SC comps, compute
on VM2 / apply on Mac via `with_board_lock.sh`. Restarted by the peer session at
12:59 today, expires 12/28. 36+ rounds landed today, ~1,940 rows/round,
running total well past 206k since this campaign started.

### VM1 (opc@129.146.168.104, 19GB free of 183GB — tight)
No crontab. Running at check time: `backfill_gis_attrs_boardwide.py`,
`backfill_deed_chain_v2.py`, `backfill_mecklenburg_gis_attrs.py`,
`backfill_mecklenburg_tax.py`, `backfill_mecklenburg_code_enforcement.py`,
`backfill_greenville_tax.py`, `backfill_comps.py --counties Mecklenburg:NC`.
**Off-limits to me** (owner's list): VM1's database/sync move. Per fleet_audit,
VM1's own file board has NOT synced to the Mac since 12/17 (336 files, 795MB
backed up) — a real, already-flagged problem, not mine to fix.

### VM2 (opc@161.153.104.219, 5.7GB free of 30GB — has no local board at all;
every lane here must ship patches back to the Mac to write anything)
Running at check time: only the Greenville comps matching job from the Mac's
`unattended_vm2_loop.sh`. **New this session:** `unattended_vm2_wake_loop.sh` (see
below) — independent pidfile/log, runs concurrently.

### VM3 (opc@137.131.50.151, 93GB RAM / 81GB available, 127GB free of 183GB disk,
BOARD_DB=/home/opc/board.db sqlite board, 985,244 rows)
Crontab: only `board_db.py status --alert-after 120` (hourly health check).
Standalone continuous loops (`while true; sleep N; done`, not cron, started by
hand): `backfill_qpaybill_multiyear_sweep.py` (**off-limits**, per fleet_audit
saving 0 for 150+ passes), `backfill_tax_aging.py` (**off-limits**, per fleet_audit
stuck on the same 4 rows), `backfill_jail_rosters.py --apply` (not off-limits,
already running, left alone), `backfill_gis_attrs_boardwide.py` (**off-limits**;
also duplicates VM1's copy of the same lane per fleet_audit), and the rotating
multi-county `run_comps_sweep.sh` (comps field, cycles York/Spartanburg/sweep-all;
per fleet_audit, Greenville/Mecklenburg get `AuthenticationError` there and
Mecklenburg/Wake/York hit 100% dedupe collisions — only Spartanburg is actually
landing rows there, ~102/cycle). **New this session:** two standalone loops, see
below.

### 16GB laptop
Not inventoried directly by me (owned by a separate session's "fleet revival"
work — three fetch loops there feed periodic Mac applies; per fleet_audit the
apply side of that was off since 10:39 EST today, re-adding the same 67 rows
each pass before that). Left alone; not mine to touch.

## Owner rule, effective this session (no redo)

Before starting any new lane, confirm from logs/board state that the county+field
isn't already done elsewhere and that the lane selects only rows still missing the
field; a `docs/DONE_LEDGER.md` + `scripts/check_done_ledger.py` checker is coming to
main to enforce this going forward (not landed yet at time of writing). Acted on
below: retired the Wake lane rather than let it violate this, and fixed a real stop
-condition bug in the Gaston loop for the same reason (details in each section).

## New lanes added this session

Picked from `project_rate_limit_diagnosis_2026-12-08`'s 7 lanes proven to scale
with more compute and zero real server pushback, filtered to ones not already
running anywhere in the fleet (confirmed via the `ps aux` sweep above) and with a
real, freshly-measured backlog (not the stale fleet_audit/gap-matrix numbers —
counted directly against the live board just before launch):

| Lane | Machine | County | Field | Naive backlog (rows missing field, ~18:40 UTC) | Real eligible (script's own criteria) | Outcome |
|---|---|---|---|---|---|---|
| `backfill_gaston_multiyear_tax.py` | VM3 | Gaston, NC | `gaston_multiyear_tax` | 27,751 | 865 | Done — 733 attempted, 6 qualified, loop self-stopped |
| `backfill_rowan_multiyear_tax.py` | VM3 | Rowan, NC | `rowan_multiyear_tax` / `two_year_delinquent` | 5,273 | 582 across 2 invocations | Done — 332 written, loop self-stopped |
| Wake rollback_exposure | VM2→Mac | Wake, NC | `rollback_exposure` | 5,806 | ~2,940 (static OneMap candidate list, not a per-row backlog) | **Retired, not run as a loop** — see below |

The large gap between "naive backlog" and "real eligible" for Gaston and Rowan is
expected and not a bug: most rows missing the field fail the script's own
eligibility gate (no GIS match, insufficient tax history, parcel not found on the
county portal) before ever being attempted. The naive count was only used to rule
a lane in as worth trying, never as the number reported done.

Deliberately NOT picked, to avoid duplicating rows another machine is already on:
Harnett multiyear tax (script is a one-shot full-county fetch, not loop-friendly,
and would contend with nothing — just not a fit for a continuous loop); Mecklenburg
rollback_exposure (18,552 backlog, largest of the `rollback_exposure` family, but
Mecklenburg already has 4 VM1 lanes on it — more contention there is the opposite
of the ask); any `gis_attrs`/`qpaybill`/`tax_aging` county — explicitly off-limits.

### VM3: Gaston + Rowan multiyear tax — both done, both self-stopped

Both are live per-parcel scrapers against their own county tax portals
(tax.rowancountync.gov, Gaston's own multiyear tax module), already proven safe at
volume (rate-limit memory). Launched as detached `nohup` loops (not cron — the
owner's instruction forbids crontab edits), each with its own pidfile
(`var/{gaston,rowan}_multiyear_tax_loop.pid`), log
(`logs/backfill_{gaston,rowan}_multiyear_tax_continuous.log`), and stop condition
(a touch-file `var/stop_{gaston,rowan}_multiyear_tax`, plus auto-stop after 5
consecutive empty-backlog cycles).

Two real bugs found and fixed:
1. Gaston's script gates its size check on an `--allow-large` CLI flag, not just
   the `BOARD_PATCH_ALLOW_LARGE` env var — the loop REFUSED for ~6 minutes until
   the flag was added.
2. **No-redo bug, caught after the owner's new ledger rule arrived.** Gaston's
   loop checks the backfill script's stdout for the substring `"nothing left
   eligible"` to decide when to stop — but the script actually prints `"nothing
   to write."` when a batch finds zero eligible rows. The mismatch meant the loop
   would have run forever at zero yield once the real backlog (865 rows) was
   exhausted, re-invoking the scraper every ~15s for nothing. Fixed the grep
   pattern on VM3, killed and relaunched the loop; confirmed the next empty
   iteration logged `empty streak 1/5` correctly, so it will now self-stop as
   designed instead of looping forever.

**Verified:**
- `/proc/<pid>/environ` on both scripts' Python child confirmed
  `BOARD_DB=/home/opc/board.db` and `PATCH_EXPORT_DIR=/home/opc/foreclosure-scraper/patch_export`.
- Gaston: real eligible pool was 865 (not the 27,751 naive "missing field" count
  — most of that was `insufficient_history`, parcels with no multi-year tax record
  to check). Processed in 3 real batches (300+300+133): `board_db.patched
  applied=733 existing=985244`, of which 6 rows newly qualified as
  multi-year-delinquent and 727 were checked and correctly found not to qualify.
  Loop is now running with the fixed stop condition and will exit cleanly once it
  logs `empty streak 5/5`.
- Rowan: two invocations, 582 real eligible rows checked total (300+300+282-some
  overlap as the backlog shrank), landing `board_db.patched applied=318` in the
  first and 14 more `two_year_written` in the second. Second invocation's round 2
  found 0 eligible left and logged `backlog exhausted, stopping` — **the loop
  already exited on its own**, pidfile gone, no process running. This is the
  no-redo rule working exactly as intended: real backlog consumed, then stop,
  not an infinite 0-yield loop.
- `board_db.py status` baseline during the run: `write_seq=457, rows=985244,
  last_write=2026-12-21T18:56:40Z, unexported_writes=66`.
- Manually triggered the Mac's `sync_vm3_patch_exports.py` to prove the
  VM3→Mac pickup path rather than waiting for its 3h cron; it queued behind
  another session's large VM1 catch-up sync (795MB backlog per fleet_audit) that
  held the board lock for over an hour and never released it before my 20-minute
  wait budget ran out — not a failure of the pipeline, just real, legitimate lock
  contention from someone else's larger job. `BOARD_DB` writes themselves are
  already proven independently via the `board_db.patched` log lines above, which
  don't depend on the Mac sync at all; the Mac-side merge will still happen on its
  normal 3h cadence regardless of my manual attempt.

### VM2: Wake NC rollback_exposure — retired, not kept as a loop

Built the full extract-on-Mac/compute-on-VM2/apply-on-Mac pipeline (same shape as
the Greenville comps loop): `unattended_extract_wake_rollback.py`,
`vm2_wake_rollback_runner.py`, `unattended_apply_wake_rollback.py`,
`unattended_vm2_wake_loop.sh`. Launched it, and it ran two real rounds end to end
(extract 1,500 → ship to VM2 → match → ship patches back → apply) with zero
mechanical errors.

**Why it's retired rather than left running:** `rollback_exposure` for Wake isn't
actually a backlog that shrinks as you grind it, unlike Gaston/Rowan tax or
Greenville comps. The real producer (`enrichment_rollback_deferral.py`) matches
board rows against a small, static, ~2,940-parcel OneMap candidate list and does
a live Account.asp top-up only for matches — the existing one-time script
(`backfill_wake_rollback_exposure.py`) documents finding only 26 real matches
across the full 12,941-row county. Both of my two rounds matched 0/1,500. Because
my extractor's eligibility filter is "`raw.rollback_exposure` not already a
dict," a non-match never gets stamped as checked, so every subsequent round would
re-select the *same* already-checked, still-non-matching rows forever — a direct
violation of the owner's new no-redo rule, not a one-off fluke. Stopped the loop
(`kill` on the script pid and its orphaned per-round `with_board_lock.sh` waiters)
rather than add a sentinel-value workaround under time pressure. If this lane is
wanted later, the right fix is a one-time full-county pass (like the existing
script already does), not a continuous loop — it doesn't fit VM2's "grind a real
backlog" pattern the other two lanes used.

## Verification status (rows advance, not re-fetch) — final

- **Rowan (VM3): DONE, self-stopped.** Invocation 1 — round 1 selected 600
  eligible/searched 300 (ok=47, not_found=253); round 2 selected a DIFFERENT 300
  (ok=285, not_found=15); round 3 found 0 eligible left, `board_db.patched
  applied=318`. Invocation 2 (run later, confirming the backlog kept shrinking
  rather than resetting) — round 1 found only 282 eligible left (down from 600+
  at the start), searched all 282 (ok=14); round 2 found 0 eligible,
  `backlog exhausted, stopping`. Loop process exited on its own — pidfile gone,
  nothing running. Real backlog (582 eligible, 332 written) fully worked through.
- **Gaston (VM3): DONE for the current real backlog, now correctly self-stopping.**
  3 real batches (300+300+133=733 attempted) landed `board_db.patched
  applied=733`, 6 newly qualified. Caught a no-redo bug (wrong stop-string match,
  see above) that would have looped forever at zero yield; fixed, confirmed the
  fixed loop logs `empty streak N/5` correctly and will exit once it hits 5.
- **Wake (VM2): retired, not run as a continuous loop** (see rationale above) —
  mechanically proven end-to-end (2 full rounds, extract→ship→match→ship-back→
  apply, zero errors) but 0/1,500 matched both times against the tiny static
  candidate list, and re-running would just re-check the same non-matching rows
  forever. Stopped deliberately rather than let it violate the no-redo rule.
- **Sync-to-Mac pickup:** manually triggered rather than waiting for the 3h cron;
  it queued behind another session's VM1 catch-up sync which held the board lock
  for over an hour and never released it inside my 20-minute wait budget — real
  contention, not a pipeline failure. `BOARD_DB` writes themselves are already
  proven directly via the `board_db.patched` log lines above (that proof doesn't
  depend on the Mac sync); the Mac-side merge will land on its normal 3h cron
  regardless.

## Rows/hour (final readings)

- Greenville comps (VM2→Mac, running since before this session): ~1,940
  applied/round, rounds every ~25-50min depending on lock-queue wait → roughly
  1,900-3,500 rows/hour. Still running, unaffected by this session's work.
- Rowan (VM3): 332 total applied across ~15-20 minutes of real scraping time
  (two invocations) → order of 1,000-1,300 rows/hour while eligible rows
  remained; now 0/hour since the real backlog (582 rows) is exhausted and the
  loop has stopped.
- Gaston (VM3): 733 attempted (6 qualified) in ~27 minutes of real scraping
  across 3 batches → roughly 1,600 rows/hour checked while eligible rows
  remained; now approaching 0/hour as its real backlog (865 rows) nears
  exhaustion and the fixed loop self-stops.
- Wake (VM2): not applicable — retired before producing a sustained rate; its
  one-time full-county equivalent (the existing `backfill_wake_rollback_exposure.py`)
  already documents ~26 real matches/county, found in about a minute, which is
  the real ceiling for this field regardless of machine or loop design.
- Gaston and Rowan (VM3) are now both fully self-stopped: `empty streak 5/5,
  backlog exhausted, stopping` on both, pidfiles gone, nothing running. Their
  real backlogs are done, not just idle.

## Follow-up: the "no running loop" columns (fleet_audit's 45%-of-remainder list)

Checked, ranked by **real eligible rows measured live against the board**, not
the naive missing-field counts fleet_audit used to size the 45%:

| Column(s) | Naive missing-field count | Real eligible (live count) | Working backfill? | Action |
|---|---|---|---|---|
| `atty_deed_ref` + `atty_legal_description` (+ street_address as a free side effect) | 563,762 + 479,077 | **319,305** (`gis_fill.needs()`, live count, NC+SC combined) | Yes — `gis_fill.py`, one free statewide ArcGIS layer for all 100 NC counties plus 16 SC counties already in `SC_FILL` (Greenwood, Horry, Sumter, Berkeley, Darlington, York, Greenville, Lexington, Aiken, Barnwell, Dorchester, Hampton, Saluda, Orangeburg, Beaufort, Jasper); no CAPTCHA, no login. Never had a board-wide driver, only a 3-county SC-only one (`backfill_sc_county_gis_fill.py`) and dry-run proof scripts. | **Launched, running, and overlap-fixed** — see below. By far the largest real lane found this pass. |
| `liens` / `atty_rod_lien_checked` (register lien sweep) | 796,868 / 797,980 | **4,045** real eligible across the 14 named NC counties (`backfill_cchs_lien_sweep.py`'s own candidate scan, live-measured) | Yes for these 14 counties, but **VM3's IP is blocked by this vendor** (`courthousecomputersystems.com`-style CCHS host, confirmed HTTP 403 on all 14 counties from VM3; the exact same counties return real, unwalled data from the Mac's IP — tested Caldwell index_size=796, Rockingham=56, Watauga=130). Coverage for the rest of the 797K beyond these 14 is a patchwork of other mechanisms not fully mapped. | **Run on the Mac, not VM3** — launched (queued behind the Mac's board-lock contention, see below), one-shot script (no loop needed; writes once at the end and naturally exits). |
| `repeat_tax_loss` | 669,721 | **Effectively 0 currently addressable** | No live path right now. Its only two feed mechanisms both dead: (1) `enrichment_deed_chain.py`'s own distress_transfers found 0 losses on its first live run; (2) the 4-county `deed_index.db` sidecar sweep (Burke/Cleveland/Henderson/Lincoln NC, `scripts/backfill_deed_index.py`) is confirmed walled — `courthousecomputersystems.com` bootstrap endpoint returns HTTP 403 from **both** the Mac and VM (a genuine vendor wall, not an IP-block quirk, matching project memory's existing 2026-10-21 wall note for this same host). `--preview-board` live-confirmed 0 candidate rows board-wide right now. | **Hand to source-hunt** — not a dedicated-investigation gap, a confirmed dead end. |
| `vacant_lot` | 643,418 | **8,736 real new matches, live-measured** (SC Charleston 1,319, NC Rutherford 1,230, NC Surry 1,226, SC York 724, SC Spartanburg 700, NC Moore 654, NC Durham 587, SC Pickens 558, NC Yadkin 522, plus ~20 more smaller counties); 29,514 rows already stamped | Yes — `enrichment_vacant_landuse.py`'s `enrich_vacant_landuse()` is **pure-local, zero-network** (reads the already-bulk-downloaded `parcel_cache`), so there is no wall risk and no VM needed at all. No board-wide generic driver existed (`backfill_vacant_lot_counties.py` is scoped to 3 specific SC counties from an October round, not general). | **Applied directly on the Mac** (one-shot, instant — pure in-memory, done in under 20s of CPU time) — see below. The remaining ~634K of the naive count is very likely genuinely blank parcels (no vacant-land signal to find) or counties `parcel_cache` has no mapping for yet, not a hidden backlog. |
| `marriage_license` | 385,823 | Not counted | Almost entirely dead-ended — the ledger shows ~15+ NC counties on "The Lookup"/Logan/Cott platforms explicitly declined, no path (Wilkes, Haywood, Bertie, McDowell, Scotland, Catawba, Hoke, Avery, Clay, Columbus, Macon, Mitchell, Robeson, Yancey, Greene, and others). One real exception: Beaufort NC gets live marriage data as a side effect of the lien-sweep module above (~275/year, tiny). | **Hand to source-hunt** for anything outside Beaufort — this looks close to exhausted for free sources. |
| `email` | 357,580 | n/a | No — fleet_audit's own line 99 already calls this walled/no-source for free ("most phone and email... not fillable for free"); matches the owner's standing decision to hold skip-trace (paid) for last. | **Hand to source-hunt / skip-trace decision**, not a free-backfill candidate. |
| `code_enforcement` | 357,493 | n/a | No — same fleet_audit line 99 call (walled/no-source), and the ledger has 174 mentions of code_enforcement, almost all wall/dead-end entries. | **Hand to source-hunt**, not a free-backfill candidate. |

**Status after the second pass (this update):** gis_fill is running on VM3
with the overlap fix live; the CCHS lien sweep and the vacant_lot board-wide
apply both ran on the Mac (not VM3 — see below for why) and are either done
or queued behind the Mac's own board-lock contention; repeat_tax_loss is now
a confirmed dead end, not an open investigation; vacant_lot's real backlog
(8,736) turned out much smaller than its naive count but was free and
essentially instant to capture. marriage_license/email/code_enforcement are
unchanged from the first pass — still recommended for source-hunt hand-off.

### gis_fill / gis_attrs field-overlap, resolved

Checked as asked, with evidence, before the gis_fill loop ran much longer:
`backfill_gis_attrs_boardwide.py` and `backfill_mecklenburg_gis_attrs.py` both
import `enrichment_gis_attrs.enrich_gis_attrs` — a different module than
`gis_fill.py`. Grepping both modules' actual field-write lines: `gis_fill.py`
never writes `owner_name`/`living_sqft`/`year_built`/`land_use` (confirmed
absent, fully unique to gis_attrs); `enrichment_gis_attrs.py` never writes
`county_deed_ref`/`county_legal`/`street_address` (fully unique to gis_fill).
The real overlap was narrower: `gis_fill.py` also writes `assessed_value`,
`market_value` and `acreage` as a missing-only bonus, from the exact same
underlying ArcGIS parcel layer gis_attrs targets as its primary purpose —
same field, same source, on rows both lanes could reach.

**Fix applied, not a county split:** rather than partitioning counties
(which would have thrown away real, otherwise-safe gis_fill backlog),
`backfill_gis_fill_boardwide.py`'s own patch-diff step was changed to stop
ever writing `assessed_value`/`market_value`/`acreage` to the board at all —
keeping only `street_address` (which gis_attrs never touches) alongside
gis_fill's real, unique value (`county_deed_ref`/`county_legal`). Verified
with a 30-row dry run post-fix (13 patches staged, all `gis_fill` screen
stamps, zero value/acres fields) before shipping. Shipped to VM3, the
in-flight invocation was stopped and relaunched clean on the fixed script
(confirmed via a fresh `ps aux`: new pid, started after the fix landed), and
the very next round's write (`board_db.patched applied=354`) is confirmed
running the fixed code. Net effect: zero field-level overlap with
`enrichment_gis_attrs.py` (VM1's two lanes, and VM3's own prior gis_attrs
loop) from this point forward; gis_fill keeps its entire real value.

### CCHS lien sweep — real eligible count, and a VM3-specific wall found

`backfill_cchs_lien_sweep.py` targets 14 NC counties never swept for
`rod_lien_sweep`/`atty_rod_lien_checked`. Live board scan: **4,045** real
eligible rows (owner-named, no existing stamp) — Pasquotank 959, Rockingham
540, Person 388, Cleveland 380, Burke 325, Caldwell 316, Dare 246, Pender 188,
Watauga 152, Richmond 144, Caswell 126, Gates 106, Currituck 93, Perquimans
82.

A dry run from VM3 hit HTTP 403 on **all 14 counties**, contradicting the
script's own month-old "live-confirmed working" docstring note. Rather than
assume the vendor re-walled itself, I tested the identical counties directly
from the Mac: all worked (Caldwell index_size=796, Rockingham=56, Watauga=130,
zero errors). This is a VM3 datacenter-IP block by the vendor, not a real
wall — the same pattern worth checking before writing off any CCHS-platform
lane as dead from a VM-only test.

Since this script is a true one-shot (single board scan, one sweep pass per
county, one write at the end — not designed for a continuous loop), I ran it
directly on the Mac under the normal board lock rather than building a VM3
loop wrapper for it. It queued behind another session's long-running VM1
patch-export sync (which held the board lock for over an hour during this
pass) and will complete and write once that releases — no redo risk either
way, since a zero-candidate second run just prints "nothing to write" and
exits.

### vacant_lot — real count, and a free instant win applied

`enrichment_vacant_landuse.py`'s `enrich_vacant_landuse()` reads
`parcel_cache` only (no network) and stamps `raw['vacant_lot']` from each
county's own land-use/improvement-value fields. Ran it read-only against
every currently-unstamped board row: **8,736** new real matches out of
1,008,840 scanned (29,514 rows already had a stamp from earlier per-county
rounds). Top counties: SC Charleston 1,319, NC Rutherford 1,230, NC Surry
1,226, SC York 724, SC Spartanburg 700, NC Moore 654, NC Durham 587, SC
Pickens 558, NC Yadkin 522, NC Columbus 283, SC Aiken 241, plus ~15 more.

No general board-wide write driver existed for this (the one named-similarly
script, `backfill_vacant_lot_counties.py`, is scoped to 3 specific SC
counties from an October round, not all counties) — wrote a small one-shot
applier calling the exact same production `enrich_vacant_landuse()` function
against every unstamped row, staged all 8,736 patches, and wrote them under
the normal board lock (also queued behind the same VM1 sync as the lien
sweep above). Pure in-memory, no network, no VM needed — the whole scan took
under 20 seconds of real CPU time. The naive 643,418 count is therefore
almost entirely legitimate "no vacant-land signal" parcels or counties
`parcel_cache` hasn't mapped yet, not a hidden backlog this mechanism can
reach — matches the existing dead-end notes for the 27 counties already
tried and failed.

**Honest caveat:** given the size of this ask across both passes (9 original
columns plus the overlap check), the deepest work went to gis_fill (by far
the largest real lane, 319,305 rows) and to confirming/closing out
repeat_tax_loss and vacant_lot with real numbers rather than guesses. The
liens/atty_rod_lien_checked column beyond these 14 counties, and the exact
shape of the remaining 634K vacant_lot naive-count gap, still have room for
a deeper look if someone wants to spend more time there.

## Third pass: CCHS lien sweep landed, wall machine-retest, VM2 lane

### CCHS lien sweep (item 1) — landed, 13 of 14 counties

Ran `backfill_cchs_lien_sweep.py` on the Mac once the board lock cleared:
**2,524 patches applied** (found=6, possible=9, none_found=3000,
unmatchable=650), `board_manifest.py --verify` clean (`checked=1075,
count=1008840`). Cleveland excluded — a consistent
`RuntimeError: search reply HTTP 599 without a record count` reproduced 3x
over ~3 minutes (not a wall: `walled=None`, no 4xx/block signature). Logged
in `docs/DONE_LEDGER.md` as done-13/14 plus a separate open investigation
entry for Cleveland's parse bug.

### Wall machine-retest (item 2) — two tested, most of the list not yet swept

No structured "which machine tested this wall" field exists anywhere (not
in `wall_punchlist.json`, not in the ledger) — this is free-text across 181
ledger `wall` entries and 48 distinct `by_scraper_source` wall buckets in
`docs/handoff/wall_punchlist_summary.json`. Grepped the ledger for entries
that explicitly name a single tested machine and tested the two strongest
hits found this pass:

| Wall | Rows affected | Mac result | VM result | Verdict |
|---|---|---|---|---|
| Rutherford/Avalon CloudFront (`d1ebsyxxbc7tep.cloudfront.net`) | ~8,533 | **HTTP 403** (real POST against the production endpoint+payload, tested live this pass) | HTTP 403 (per existing 10/13 and 12/08 notes) | **Confirmed wall on both** — not machine-specific, no action |
| Charleston SC ROD reCAPTCHA (`docviewer.charlestoncounty.gov`) | ~27,200 | **Inconclusive** — page now shows a Login form (username/password + reCAPTCHA), not the anonymous search a prior note (11/30) described reaching results through | Fails identically on VM automation (nodriver, patchright) per the same note | **Needs a fresh look** — either the site added a login gate since 11/30, or the right entry path wasn't found this pass; no login attempted |

**Scope note:** this is 2 of ~48+ wall buckets. A full sweep is real
investigation time on its own — flagging as a candidate for a dedicated pass
rather than claiming this is exhaustive.

### VM2 lane (item 3) — found, not yet shaped for VM2 specifically

`scripts/backfill_fl_co_deed_ref.py` (Florence + Colleton SC, `atty_deed_ref`,
live SC ROD name search) — real, working, never run against the backlog.
Live-measured real eligible pool: **8,443 rows**. Dry-run sample (200
candidates): eligible=170, looked_up=31, filled=4, 35 patches staged,
no-redo-safe (every screened row gets stamped whether it matched or not).

Not yet deployed to VM2: the lane is rate-limited by the SC ROD server
itself (30 lookups/county/run, 60/run), not by local compute, so VM2's
compute advantage doesn't apply here the way it does for comps-matching —
and VM2 has no local board file, so running it there needs a new
extract-candidates-on-Mac / lookup-on-VM2 / apply-on-Mac split script (same
shape as the Greenville comps pipeline) that doesn't exist yet for this
lane. Self-looping it directly on the Mac gets the same real throughput
with far less engineering. Everything larger (gis_fill, the CCHS lien
sweep, vacant_lot) is already claimed or done — this was the next real,
verified lane available in the time spent searching.

### VM3: gis_fill board-wide (NC statewide + 16 SC counties) — launched

New script `scripts/backfill_gis_fill_boardwide.py` (streams the board, filters
via the existing `gis_fill.needs()`, batches up to 1,500 candidates, runs the
existing, unmodified `gis_fill.enrich_gis_fill()` once per round, patches only
what changed). No new source was built — this wires up an existing, already-
proven-live free ArcGIS REST module (NC OneMap statewide + SC's own 16-county
`SC_FILL` table) that simply never had a board-wide driver.

**No-redo-safe by construction:** `apply_one()` always stamps `raw['gis_fill']`
(a dated screen) on every row it touches, match or not, and `needs()` skips any
row screened within `RECHECK_DAYS` — unlike the Wake lane, a non-match here is
never re-selected next round. Verified with a 40-row dry run on the Mac before
shipping: 40/40 screened, 6 real `county_deed_ref` hits, 4 real `county_legal`
hits, 1 confirmed not in the layer, 29 screened-but-currently-blank (correctly
still the right verdict, not a bug).

Loop: `var/gis_fill_boardwide_loop.pid`, log
`logs/backfill_gis_fill_boardwide_continuous.log`, stop touch-file
`var/stop_gis_fill_boardwide`, auto-stop after 5 consecutive
`nothing left eligible.` cycles — same shape as Gaston/Rowan, learned from
their bugs (exact stop-string match verified against the script's own output
before shipping, not after).

Real eligible pool measured live: **319,305 rows** (NC Mecklenburg 39,340,
Gaston 24,874, Lincoln 18,432, Rutherford 13,051, Transylvania 11,770, Buncombe
9,115, plus SC Greenwood 41,465, Sumter 5,059, Horry 4,945, Berkeley 3,990, and
dozens more counties beyond the top 30).

**First full invocation (3 rounds) completed and verified:** 2,907 rows
screened, 2,518 real `county_deed_ref` hits, 2,630 real `county_legal` hits,
790 `assessed_value`/`market_value` hits, 1 acreage hit, in 672s of real network
time (~11.2 min) across 95 ArcGIS batch requests. `board_db.patched` confirmed
2,045 real rows applied this invocation (`existing=985244` unchanged, writes
landing correctly). Loop auto-advanced to its next invocation immediately after
(`=== iter ===` logged within 20s of the first finishing) — confirmed not
stuck, not re-picking: round 2's "scanned" count (4,886) and round 3's (5,819)
both grew from round 1's (3,690), meaning each round is streaming further into
the board, not restarting from the top.

**Rate: ~2,000-2,900 rows/hour** (screened or applied, same order of
magnitude) — by far the fastest of the 4 new lanes this session, 2-3x
Gaston/Rowan's pace. At this rate the real 319,305-row backlog is roughly a
1-day job if left running continuously, not weeks.

One real operational note: the process spent its first ~4 minutes in Linux
"D" (uninterruptible disk-wait) state before any log output appeared, which
read at first like a possible hang — it wasn't; it was normal ArcGIS-response
+ board-read I/O wait, confirmed once the round completed on schedule at the
242s mark (matching its own `budget_s=240`). VM3's load average (2.5-3.0) and
memory (86GB available, 0 swap used) were both healthy throughout — no sign
this lane is straining the box, despite being the 7th concurrent BOARD_DB
writer there.
