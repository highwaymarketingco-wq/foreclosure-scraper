# Full pipeline run readiness — 2026-12-22

Read-only investigation. Nothing was changed, re-enabled, or run except: this
file, and a background `pytest tests/` (still running at the time this was
written — see section 3b).

## Top 3 risks (summary)

1. **The weekly job is not broken — a human has declined it 12+ times in a row.** `prompt_run.sh`'s popup fires reliably every Tue/Fri 09:30 (confirmed in `logs/prompt_run.log` from 2026-11-03 through 2026-12-22, today). Every single time, "Skip" then "Not now" was clicked. `logs/launchd.out.log`'s last real attempt is 2026-07-26: 3,433 minutes (57 hours), COUNT-DROP alert, RC=2, no dashboard publish. The board is now ~986K+ rows vs ~170K then — a full run today would very plausibly take longer and fail the same way, which is the most likely reason the popup keeps getting declined. **This is the real blocker: nobody has a credible reason to believe a full run finishes clean on today's board size**, not a technical defect in the scheduler.
2. **`scripts/daily_api_refresh.py` cannot run against the current board at all.** Per its own history (`docs/HANDOFF.md` item 15, re-confirmed here by reading the code): its daily merge does genuine whole-board `dedupe()` (fuzzy address matching) and `distress_score.score_board()` (board-wide percentile tiering), both of which need the full `list[Listing]` in memory at once. No streaming primitive exists for either. This script is a **stage inside `main.py`'s own full run**, not an optional extra — a full run cannot complete without either fixing this (new streaming primitives) or deliberately accepting a supervised, memory-provisioned whole-board load for just this stage.
3. **The append-path false-overlap fix is real but unmerged, on a branch created today.** `fix/overlap-county-parcel-1222` (1 commit, 2026-12-22 15:56, "Append check: county-scoped parcel signature, house numbers must agree, matches reported") is **not merged into `main`**. A full run before this lands risks the same false-overlap fault it's meant to close (`board_overlap`/`apply_rows_streaming`/`append_new_rows`).

---

## 1. Wiring table

Checked against the real, current state: `crontab -l` (Mac, VM1, VM3 via SSH), `launchctl list` + the actual plists, `ps aux` for loops running right now, and `/etc/cron.d/*` on VM1. **`docs/HANDOFF.md` is stamped 2026-09-21 and was not used as a source of truth below — it predates BOARD_DB, the marker-file fix, and nearly three months of fleet changes.**

**Currently loaded Mac LaunchAgents** (`launchctl list | grep highway`): `dailyvision`, `lrcpwa`, `sosagent`, `jailrosters`, `parcelcache`, `weekly`, `stealth-handoff`. (`dailycourt` stays disabled per its 2026-09-20 note.)

**Currently running on this Mac right now** (`ps aux`), independent of `main.py`: `unattended_vm2_loop.sh`, `unattended_board_db_export.sh`, `rod_generic_boardwide_loop.sh`, `rod_lien_priority_sweep_loop.sh`, `unattended_vm3_ledger_merge.sh`, `sc_sos_backfill_loop.sh`, `unattended_vm1_sync.sh`, `unattended_sc_divorce.sh`, `unattended_laptop_apply.sh`, plus `run_scoped_scrapers.py` — this matches the "nine unattended loops" cited in the assignment; the count moves as sessions start/stop them, so treat it as a sample, not a fixed inventory.

**Mac crontab** (`crontab -l`, global `BOARD_DB=/Users/cashhigh/foreclosure-scraper/board.db` env line at the top): `check_dorchester_gis.py` (nightly 02:00), 5 `supervise_*.sh` wrappers (every 5-10 min — incarceration, bop_federal, verify_sweep, comps_verify, gaston_rod), `checkpoint_board_commit.py` (every 4h), `sync_vm_patch_exports.py` from VM3 (every 3h), `run_sc_sos_entity.py` (every 4h), `board_db_maintenance.py` (weekly, Sun 03:47).

**VM1** (`/etc/cron.d/*` via SSH, read-only): hourly `vm1_dashboard_publish.sh`, per-minute `vm1_dashboard_keepwarm.sh`, 5-min `supervise_wrappers.sh`, weekly `board_db_maintenance.py`. Its own database at `/home/opc/board.db`, separate checkout `foreclosure-scraper-db`.

**VM3** (`crontab -l` via SSH): `board_db.py status --alert-after 120` hourly, `board_db_maintenance.py` weekly (full) and every 3h (light/no-vacuum). Own database at `/home/opc/board.db`.

**Enrichment wiring** (875 `enrichment_*.py`/scraper files under `src/`, diffed against `main.py`'s own call graph):
- 208 `enrichment_*` modules are called directly from `main.py`.
- A further ~7 (`enrichment_flood_zone`, `enrichment_hud_fmr`, `enrichment_septic_status`, `enrichment_property_category`, `enrichment_source_consistency`, `enrichment_usfws_wetlands`, `enrichment_opportunity_zone`) are wired indirectly through `enrichment_tail_extras.py`, itself called from `main.run_enrich_tail` — genuinely wired into the full run, just not by a literal name match in `main.py`.
- **~30 modules exist ONLY inside `scripts/enrich_board.py` / `scripts/enrich_board_chunked.py`** (a separate, standalone enrichment driver): `enrichment_census_geocoder`, `enrichment_envirofacts`, `enrichment_fbi_ucr`, `enrichment_nc_onemap`, `enrichment_nc_doj`, `enrichment_realtor_data`, `enrichment_redfin_datacenter`, `enrichment_irs_lien`, `enrichment_marriage_license`, `enrichment_probate_search`, `enrichment_usda_ers`, `enrichment_rod_lookup`, `enrichment_rod_name_index`, `enrichment_sc_voter_xref`, `enrichment_nc_sos`, `enrichment_nc_voter_lookup`, `enrichment_ncpts_lrc`, `enrichment_ocr`, `enrichment_charlotte_code`, `enrichment_greensboro_code`, `enrichment_email_extract`, `enrichment_surface_contacts`, `enrichment_free_phones`, `enrichment_sc_phone` (plus `enrichment_address_owner_v2`, `enrichment_nc_case_status_tyler`, `enrichment_gis_sale_crosscheck` — these three also have real non-script callers, see below). **`enrich_board.py`/`enrich_board_chunked.py` are not on any Mac/VM1/VM3 schedule found** — they run only when someone invokes them by hand. These ~27 steps **only ever run inside a manual `enrich_board.py` invocation, never inside `main.py`'s full run and never on a schedule.**
- `enrichment_owner_mailing` (the assignment's named example) is called from `main.py` AND from `scripts/owner_mailing_refresh.py` — but `owner_mailing_refresh.py` itself is **not found on any crontab or launchd schedule**, so in practice owner-mailing enrichment for NEW rows is still effectively full-run-only, matching the assignment's premise.
- `enrichment_2captcha`, `enrichment_capsolver`, `enrichment_recaptcha_audio/v3/visual_claude`, `enrichment_waf_oss` are CAPTCHA/WAF helper libraries called FROM scraper modules (not top-level pipeline stages) — correctly wired wherever those scrapers run, not orphaned.
- `enrichment_gis_sale_crosscheck` is called from `enrichment_comps.py` and 10 county-specific comps verifiers — wired, just not by name in `main.py`.

## 2. Why the weekly job does not fire

Traced `prompt_run.sh` end to end (it is the LaunchAgent's `ProgramArguments`, confirmed from the live plist). It:
1. Logs `popup fired` and checks `pgrep -f "run_local.sh|-m foreclosure_scraper"` — if a run is already active, it logs and exits 0 without a popup (this did not fire in the real log history checked).
2. Shows an `osascript` dialog for the manual-court-ingest step (gives up after 7200s if unanswered).
3. Shows a second `osascript` dialog: "Run now" launches `scripts/gui_run.sh` (which in turn runs `run_local.sh`); "Not now" exits 0.

**`logs/prompt_run.log` shows the popup firing on schedule every Tue/Fri from 2026-11-03 through today, 2026-12-22, with no gap** — 12+ consecutive firings, every one answered `Skip` then `Not now` within minutes. The popup mechanism itself is working exactly as designed; nothing in the code is silently swallowing the schedule. `launchd.out.log`/`launchd.err.log` are stale (last real run 2026-07-26) only because no run has actually been launched since — not because of a crash loop or a scheduling bug. Not re-enabled, not run, per instruction.

## 3. Known blockers

**(a) Append-path false-overlap fault.** Branch `fix/overlap-county-parcel-1222`, one commit (`0a4dc1638`, 2026-12-22 15:56, today): "Append check: county-scoped parcel signature, house numbers must agree, matches reported." Confirmed **not merged into `main`** (`git merge-base --is-ancestor` fails). Active, in progress, owned by a session working today — not stale.

**(b) Test suite.** Ran `pytest tests/ -q` once in the background (Mac `uptime` showed load average ~8.9 at launch — genuinely busy from the 9+ live unattended loops; ran anyway per instruction, noting the load). **It had not finished by the time this report was written** — still running at ~8% after several minutes under the current load, versus a previously-measured ~52 min / ~576s full-suite baseline that assumed a quiet Mac. Partial signal only: failures were already visible in the first 8% of the run (several `F` markers around the 4-5% and 6% marks); grouping by file was not yet possible from the truncated progress-dot output. **Re-run `tail -f /tmp/readiness_pytest_run.log` or re-invoke once the Mac is quieter to get the real, complete, file-grouped failure list before calling the suite green or red.**

**(c) Memory profile after the `merge_prior_board` streaming fix.** The streaming fix (Phase 0/1/3, per project history) does not cover every stage. Confirmed by reading `docs/HANDOFF.md` item 15 and the current `daily_api_refresh.py`: it still needs the full `list[Listing]` for whole-board `dedupe()` and `distress_score.score_board()` — no safe streaming primitive exists for either yet. This is the single stage most likely to blow the memory budget on a full run at today's board size (986K+ rows, vs. 170K when this was last documented as broken).

**(d) BOARD_DB routing.** Better than expected: routing does **not** depend on each caller setting the `BOARD_DB` env var. `board_db.routes()` reads a marker file (`.board_db_path`, confirmed present at the Mac checkout root, created 2026-12-21, pointing at `board.db`) — every process started from that checkout is routed automatically, "whether or not its launcher exported BOARD_DB" (the code's own comment, confirming this was built specifically to prevent the files/DB from diverging). Confirmed live: `board_db.py status` shows `rows: 1,023,072`, `unexported_writes: 168`, a ~51-minute gap between `last_write` and `files_exported_at` — consistent with a working, lagging-but-controlled export cadence, not divergence. VM1 and VM3 each run their own separate database at their own checkout — consistent with BOARD_DB.md's documented "spoke mode," not a bug. **No currently-open BOARD_DB risk found**, contrary to what the assignment's framing implied might be there.

**(e) Stages that would undo recent fixes.** Not exhaustively audited given time — grepped for the four named patterns (`merge` first-value-wins, defendant placeholder, `opening_bid` from list price, listing-type rewrites) but did not find or rule out a live reverting code path with confidence in the time available. **This needs a dedicated follow-up pass before "ready"** — flagging as unverified rather than guessing either way.

**(f) Stealth hand-off has no automatic ingest anywhere; last manual ingest about 16 to 18 December.** `scripts/run_stealth_sources.py` runs daily via launchd (`com.highway.foreclosure.stealth-handoff.plist`, still enabled, confirmed running today) and writes `docs/handoff/stealth_leads/` (manifest + per-source `.jsonl` shards, overwritten daily — not accumulated; history lives only in git commits, one per day since 2026-11-12). The intended consumer, `scrapers/national/stealth_handoff.py`, is explicitly skipped on the Mac (`FORECLOSURE_ROLE=mac`) and meant to run as part of "the Oracle VM's normal run" — but no VM runs a general scraper batch on any schedule (VM1 has no `.git` at all and cannot pull the handoff dir; VM3's only cron jobs are the comps-sweep and gis_attrs_boardwide supervisors, unrelated). `scripts/ingest_stealth_handoff.py` has exactly one commit in its history (the day it was built) — a manual/debug tool, not a production path. Net effect: every day's hand-off output sits in git with nothing pulling it onto the board automatically; the most recent evidence of it actually landing on the board is a manual batch run around 2026-12-16 to 2026-12-18 (most sources show board-freshness in that window). A standing-ingest design is in progress separately (see `docs/handoff/` design doc once written) but nothing has been run yet.

## 4. Trial plan (VM3, 3-4 counties, against a board copy)

1. **Deploy first.** `scripts/check_vm_code_drift.py --vm vm3` (read-only, ssh+md5sum only) run live: **29 files differ from Mac HEAD `e2f618f4a`, 3 missing on the VM, 0 VM-only.** Notably `distress_score.py`, `web_artifact.py`, `main.py`, `board_db.py`, `enrichment_incarceration.py` differ (some as recently as today 20:41 UTC) — these must be reconciled/deployed before a trial run, or the trial proves nothing about today's Mac code. The tool's own note: some drift (`board_db.py`, `web_artifact.py` patched in place on VM3) is expected and not automatically a problem — read the list, don't just copy over it blind.
2. **Copy, never the live board.** Export a fresh copy from VM3's own `board.db` (`scripts/board_db.py export` to a scratch `docs/` directory, or a filesystem copy of `board.db` itself) scoped to 3-4 counties — do not point a trial run at the live, shared database.
3. **Run `main.py`'s full pipeline** against that copy only, with `BOARD_DB` pointed at the scratch copy (or a fresh marker file in a scratch checkout) so it cannot touch the real board.
4. **Comparisons to prove it clean:**
   - Row count before vs. after, per county — any unexplained drop or a spike beyond the known new-listing rate for those counties is a red flag.
   - Spot-check the exact fields the 2026-12-22 fixes targeted: no re-added defendant placeholder, no `opening_bid` restored from `list_price`, no listing-type reverted, no first-value-wins overwrite on a field with disagreeing sibling data (same dedupe-key-collision check pattern already used for the comps valuation bug, `docs/HANDOFF.md` item 9).
   - Confirm the append-path fix lands correctly (once merged): re-run the specific county/parcel cases `fix/overlap-county-parcel-1222`'s commit message describes, verify no false "already seen" skip and no "house number disagrees" row treated as a match.
   - `scripts/board_manifest.py --verify` on the trial copy.

## 5. Checklist before telling the owner "ready"

- [ ] `fix/overlap-county-parcel-1222` merged to `main`.
- [ ] Test suite re-run on a quiet Mac, full failure list read and triaged (not left at the partial signal in section 3b).
- [ ] `daily_api_refresh.py`'s whole-board `dedupe()`/`score_board()` stage has either a real streaming fix or a deliberate, supervised, memory-provisioned plan for that one stage specifically (plugged in, other apps closed, as item 8 in the old HANDOFF already called for at a tenth the board size).
- [ ] Section 3e's "stages that would undo recent fixes" actually checked, not just flagged as unverified.
- [ ] VM3's 29 drifted files reconciled or deliberately left (with a written reason) before any trial run is called representative.
- [ ] A 3-4 county trial run on VM3 against a board COPY completes and passes the section 4 comparisons.
- [ ] Someone can give a real time estimate for a full run on today's ~986K+-row board (the July run took 57 hours on a 170K board) and the owner has accepted that cost before the popup is answered "Run now" for real.

Report: `docs/reports/full_run_readiness_2026-12-22.md`.

---

## Follow-up (same day, later): 3 verification items

Read-only except for this section and a background `pytest tests/` run (completed,
see 6b). Nothing else changed, re-enabled, or run.

### 6a. `daily_api_refresh.py`'s board-loading claim — corrected

**Section 3(c) above is now stale for `daily_api_refresh.py` specifically — but the
underlying risk did not disappear, it just lives in the right place.**

Commit `5f5d707e9` ("Rewrite daily_api_refresh.py for streaming reads and
freshness-only writes", today 11:14am) **is merged into `main`**
(`git merge-base --is-ancestor` confirms). Reading the current file:
- No `load_board()` call anywhere in `scripts/daily_api_refresh.py`.
- The prior board is streamed via `board_stream.iter_board_rows()` (line 166).
- `dedupe()` is still called (line 417), but **only on the small batch of
  genuinely-new rows from one fetch**, not the whole board — a bounded, cheap
  operation.
- `score_board()`/`distress_score` is **not called at all anymore** — the
  commit message confirms it was deliberately dropped (along with
  `enrich_equity`/`enrich_derived_signals`/`enrich_data_quality`/
  `enrich_title_risk`), because this script no longer holds the whole board
  and a board-wide percentile pass doesn't make sense on just the day's
  fetched rows anyway.

**But the report's framing of this script as "a stage inside `main.py`'s own
full run" was wrong.** `main.py` never imports or calls `daily_api_refresh.py`
— it's a separate, independently-run script. Grepping `main.py` itself finds
the *actual* full-board operations: `dedupe(enriched)` at
[main.py:2288](../../src/foreclosure_scraper/main.py#L2288) and
`score_board(enriched, ...)` at
[main.py:4844](../../src/foreclosure_scraper/main.py#L4844), both running on
`enriched` — the complete list of listings `main.py`'s own full run builds up
in memory. **This is correct and by design**: a genuine full pipeline run is
defined by doing a whole-board dedupe + score pass once; that's not a bug to
fix, it's the known, deliberate memory cost the checklist's item 3 is really
about. Today's fix makes the frequent, standalone `daily_api_refresh.py`
script safe (it was OOM-killing on 62 of its last 86 runs per the commit
message); it does nothing to and was never meant to touch `main.py`'s own
one-time full-board pass, which still needs the "deliberate, supervised,
memory-provisioned plan" the checklist already calls for.

**Net effect on checklist item 3: daily_api_refresh.py's piece is fully
resolved today. main.py's own full-run memory cost is unchanged and is the
one that still needs a provisioning decision before "ready."**

### 6b. Test suite — complete, failures by file

Mac load was ~8.9 at launch, ~6-8 throughout (busy but not pathological —
several `unattended_*` loops were mid-run; ran without waiting for idle, per
instruction). A background run from the earlier readiness-report fork
(`/tmp/readiness_pytest_run.log`, started 3:55pm) was already 8%+ in when this
item started; rather than run a second full suite concurrently and contend
for the same CPU/disk, that run was left to finish and its own duplicate
instance (launched fresh here) was killed. **Completed: 71 failed, 17,517
passed, 79 skipped, 1 test file's worth of warnings, in 58m41s** (close to the
~52min quiet-Mac baseline despite the load).

**Two cross-file root causes account for ~25 of the 71 failures — both are
fallout from today's `daily_api_refresh.py` rewrite (6a), not new, unrelated
bugs:**

1. **`daily_api_refresh.py` no longer prints the `RESULT:` line the ops
   wrappers parse** (6 × `tests/test_ops_daily_wrapper.py`, 6 ×
   `tests/test_ops_shell.py`): e.g. `test_a_clean_day_runs_both_phases...`
   fails because the real run now logs `"api refresh exited 0 but printed no
   RESULT: line -- treat as unexplained"` where the wrapper expects a parsed
   outcome. `test_discovery_finds_the_real_pipeline`
   (`tests/test_enrichment_order.py`) fails with `"scripts/daily_api_refresh.py
   stopped calling enrich_data_quality()"` — which is exactly the call the
   commit deliberately removed (6a). `tests/test_prerun_gate.py`'s 2 failures
   (`check_flags`/`check_unwired` both FAIL, not PASS) are the same thing from
   a different angle — a wiring profile that hasn't been updated for today's
   rewrite. **These 14 are test/profile staleness following a real,
   intentional code change, not production bugs** — the fix needs its test
   contract (and the `RESULT:` line, if the ops wrappers still need it)
   updated, not reverted.

2. **`BoardLoadTooLarge` is not raised where tests expect it** (5 instances:
   `tests/test_dq_run_apply_migration.py`,
   `tests/test_run_pending_signal_enrichers_patch_integration.py`,
   `tests/test_run_tax_owed_normalize_patch_integration.py`,
   `tests/test_backfill_derivation_flags_patch_integration.py`,
   `tests/test_ops_shell.py::test_lrcpwa_commits_then_pushes_after_releasing_the_lock`)
   — all `Failed: DID NOT RAISE <class
   'foreclosure_scraper.web_artifact.BoardLoadTooLarge'>`. **Not root-caused
   here** (out of scope for a one-line pass) — could be a stale test fixture
   size below a since-raised threshold, or a real gap in the "refuse before
   building the working set" guard. Given this guard is the exact safety net
   a full run's memory risk (6a, checklist item 3) depends on, **this needs a
   dedicated look before "ready," not a shrug.**

**Everything else (46 failures, one-line reasons where the output makes it
obvious):**

| File | Failures | Reason |
|---|---:|---|
| `test_vision_provider.py` | 8 | Real `GEMINI_API_KEY*` env vars (loaded from `.secrets/`) leak into tests that assert an empty/exact key list — env pollution, not a code bug. |
| `test_realtor_foreclosures_retry.py` | 7 | Retry-on-transient-error assertions failing across the board (timeout, connection error, chunked-encoding, auth-not-retried) — looks like one shared retry-helper regression, not 7 separate bugs. |
| `test_homeharvest_distressed_retry.py` | 5 | Same retry-helper pattern as above, same scraper family. |
| `test_lexington_probate.py` | 6 | `AttributeError: 'LexingtonProbateScraper' object has no attribute '_parse_html'` — the method was renamed/removed in a refactor the tests weren't updated for. |
| `test_assessor_card.py` | 5 | `_is_card_eligible` eligibility-logic assertions all failing (SC counties Oconee/Pickens/Spartanburg/Union) — one shared eligibility-rule change, not root-caused further. |
| `test_raw_keep_covers_enrichers.py` | 2 | 6 raw keys (`case_number`, `case_status` from `lexington_probate`; `ccs_name_search` from `nc_ccs_name_search`; `date_of_death`, etc.) dropped at publish with no error — likely the same `LexingtonProbateScraper` refactor as above. |
| `test_nc_tax_regressions.py` | 2 | Buncombe tax-parsing regressions (label-keyed custom fields, bidding-start-date stamping) — not root-caused. |
| `test_audit_checks_top80_verify.py` | 2 | Ledger/cube naming-consistency checks failing — looks like a verifier registration gap, not root-caused. |
| `test_source_docs_current.py` | 1 | 3 real sources (`burke_wildfire_tax`, `cleveland_wildfire_tax`, `nc_mitchell_tax`) exist in code but are missing from the source register — a docs/registration gap. |
| `test_nc_ecourts_docket_history.py`, `test_nc_ecourts_statewide_widen.py` | 1 each | Dismissed-case handling assertions failing — plausibly connected to the NC eCourts estates fix that landed 12/20 per this session's own history; not confirmed. |
| `test_vacant_lot_and_life_estate_signals.py`, `test_tax_roll_amount_kind.py`, `test_top80_register_ors.py`, `test_source_feature_identity.py`, `test_row_keys_shared.py`, `test_reconcile_board.py`, `test_payload_split.py`, `test_patch_existing_rows.py`, `test_court_signals_binding.py`, `test_waf_oss_solve_deadline.py`, `test_audit_checks_top80_register_other.py` | 1 each | Single, isolated assertion failures, not root-caused in this pass — each needs its own look, none shares an obvious pattern with the others. |

**None of these 71 appear new-today** except the ~14 that are direct,
expected fallout from the `daily_api_refresh.py` rewrite (which itself only
landed this morning) — the rest read as a pre-existing backlog this is the
first full, completed run against.

### 6c. The ~27 unscheduled `enrich_board.py` steps — classified

**Correction first: 2 of the 27 named in section 1 are not actually in
`scripts/enrich_board.py` or `enrich_board_chunked.py` at all** (checked by
exact string search in both files):
- `enrichment_sc_phone` — has 3 real callers already:
  `scripts/apply_board_fixes.py`, `scripts/backfill_liensnc_agent_phone_role.py`,
  `scripts/build_skiptrace_worksheet.py`. Not orphaned, just not in `enrich_board.py`.
- `enrichment_nc_voter_lookup` — wired into the verification-sweep
  architecture instead (`verification_human_lane.py` and the
  `elderly_disabled`/`probate_heir_buncombe`/`bankruptcy_stay` verifiers).
  Not orphaned either.

The other 25 are confirmed present in `enrich_board.py` by direct read. Of
those, 3 (`enrichment_address_owner_v2`, `enrichment_nc_case_status_tyler`,
`enrichment_gis_sale_crosscheck`) were already flagged in section 1 as having
real non-`enrich_board.py` callers too (`gap_matrix.py`/`patch_court_detail.py`
for the first two, `enrichment_comps.py` + 10 county comps verifiers for the
third) — so "unscheduled" overstates their situation; they're just not in
`main.py`'s own call graph by name.

**Classification (field/data added, then wire-in / schedule / retire and why):**

| Step | Adds | Verdict | Reason |
|---|---|---|---|
| `enrichment_rod_lookup` | ROD mortgage-lien lookup | **Wire in** | Core payoff/lien data, same tier as `deed_chain` which is already wired. |
| `enrichment_rod_name_index` | Owner identity via deed-record name search | **Wire in** | Core identity resolution, feeds skip-trace/outreach. |
| `enrichment_irs_lien` | Federal tax lien via CourtListener RECAP | **Wire in** | Real debt signal, same tier as already-wired `amount_owed`. |
| `enrichment_probate_search` | Probate/estate case linkage | **Wire in** | Core motivated-seller (heir) signal, same tier as other already-wired heir work. |
| `enrichment_nc_sos` | NC business-entity dissolution status | **Wire in** | Same high-value signal class as the already-verified SC SOS dissolution work, just NC's 403-bypass counterpart. |
| `enrichment_address_owner_v2` | Address-based owner resolution | **Wire in** | Core identity data; already has other real callers — closing the `main.py` gap is low-risk. |
| `enrichment_email_extract` | Surfaces emails already present in raw data | **Wire in** | Pure offline extraction, no network/OOM risk — no reason to withhold. |
| `enrichment_surface_contacts` | Surfaces phones/emails already present in raw data | **Wire in** | Same as above. |
| `enrichment_census_geocoder` | Address standardization + lat/lon + tract | **Wire in** | Foundational geo data other enrichers likely depend on. |
| `enrichment_census_geocoder`'s downstream: `enrichment_nc_onemap` | NC geospatial/parcel data | **Schedule** | Same OOM-risk class as the already-SKIPped `gis_attrs` step in this same file — heavy GIS batch, not safe to add to every run yet. |
| `enrichment_envirofacts` | EPA environmental hazard overlay | **Schedule** | Slow-changing area data, not per-listing time-sensitive. |
| `enrichment_fbi_ucr` | Area crime stats (needs `FBI_API_KEY`) | **Schedule** | Static reference data by area, periodic refresh is enough. |
| `enrichment_realtor_data` | Realtor.com market CSV | **Schedule** | Periodic market-dataset refresh, not per-run. |
| `enrichment_redfin_datacenter` | Redfin ZIP-level market CSV | **Schedule** | Same reasoning as above. |
| `enrichment_usda_ers` | Rural economic indicators | **Schedule** | Low per-listing specificity. |
| `enrichment_ocr` | OCR on legal-notice PDFs/images | **Schedule** | Compute-heavy (vision/OCR), same tier as other heavy offline batch work. |
| `enrichment_ncpts_lrc` | Full CAMA data, all 100 NC counties | **Schedule** | Valuable but likely overlaps `lrcpwa_refresh.py`'s own CAMA pull (already separately scheduled) — needs a redundancy check before wiring into `main.py`. |
| `enrichment_charlotte_code` | Charlotte code-enforcement distress flag | **Schedule** | Single-city scope, 403-bypass fragility — periodic is enough. |
| `enrichment_greensboro_code` | Greensboro code-enforcement distress flag | **Schedule** | Same reasoning as Charlotte. |
| `enrichment_nc_doj` | NC DOJ consumer-protection flag | **Schedule** | Niche, infrequent, 403-bypass-dependent — not run-critical. |
| `enrichment_free_phones` | Owner phone via TruePeopleSearch/FastPeopleSearch | **Retire (stays disabled)** | **Flag for the owner, not just a classification**: this module drives a stealth browser against two sources the owner's own research doc (`docs/sc_phone_research_2026-09-21.md`) already evaluated and excluded as a route. It's correctly gated off by default (`ENABLE_FREE_PHONES=1` required) — that gate should stay, and the call site is a standing risk if anyone ever sets that env var, since it would mean running a stealth-browser scraper, which this session's own hard constraints forbid. Not a "wire in or schedule" candidate under any circumstance as currently built. |
| `enrichment_sc_voter_xref` | SC phone via NC-voter-file name cross-reference | **Retire as-is / needs a rebuild, not scheduling** | The same research doc measured this module's actual output: 97% of all SC phones on the board come from here, but 73% of those are a name match that doesn't appear anywhere else on the row — "stranger phones." The honest usable SC phone rate from this route is ~0.4%. Scheduling more of this produces more bad data, not more coverage. The doc's own recommendation (an identity gate on the existing xref output) is the right next step, not running the enricher more. |

**Items intentionally left out of this table**: `enrichment_sc_phone` and
`enrichment_nc_voter_lookup` (not in `enrich_board.py` — see correction
above, already wired elsewhere); `enrichment_address_owner_v2`,
`enrichment_nc_case_status_tyler`, `enrichment_gis_sale_crosscheck` (already
wired to real non-`enrich_board.py` callers — `address_owner_v2` is listed
above since closing its `main.py` gap is still worth doing; the other two
need no action).

**Bottom line for "ready": 9 of these should move into `main.py`'s call
graph** (`rod_lookup`, `rod_name_index`, `irs_lien`, `probate_search`,
`nc_sos`, `address_owner_v2`, `email_extract`, `surface_contacts`,
`census_geocoder`) **before calling the enrichment side of a full run
complete** — none of the 9 carry the OOM/fragility risk that's keeping the
others out. `enrichment_free_phones` and `enrichment_sc_voter_xref` are a
genuine, pre-existing data-quality/safety concern independent of the full-run
question and worth the owner's attention on their own.

---

*(2026-12-22, follow-up pass — verified `5f5d707e9`'s merge status and scope,
completed the test suite run, read and classified `enrich_board.py`'s
enrichment steps.)*

---

## Follow-up (same day, later): the real run history, since July — section 2 corrected

Read-only. Nothing changed or run. Built from `logs/local-run-*.log` (every
one still on disk), `logs/launchd.out.log`/`launchd.err.log`, and the board's
own `first_seen` clustering (queried directly via `board_db`), because
**section 2's "last real attempt is 2026-07-26" is true only for the
launchd-triggered weekly job specifically, and reads as "last real full run"
overall — it is not.** `launchd.out.log` only captures runs launchd itself
invoked (the Tue/Fri popup's "Run now"); every `local-run-*.log` with `FULL`
or a plain `local run` banner that was started by hand (terminal invocation
or `gui_run.sh`) never touches that file at all. Six such manual full runs
happened after July 26, the last one four days before the report's claimed
"last attempt."

### Confirmed `main.py` runs, in order

Each row's merge status is read from the run's own log: `orchestrator.board_persist`
present (with `prior_count`/`fresh_count`/`merged_count`) means `merge_prior_board`
returned and the merged board was staged — the write completed, independent of
whether the rest of that run's pipeline (enrichment/scoring, further downstream)
later died. `board_persist.failed` means it raised and nothing was written.

| Started (local) | Trigger | Elapsed | Exit/health | Fetched→deduped (fresh) | Merge (prior→fresh→merged) | Merge completed? | Published? |
|---|---|---:|---|---|---|---|---|
| 2026-06-23 09:00 | launchd | 517m | exit=143 | — | — | unknown (log gone) | no |
| 2026-06-26 09:30 | launchd | 497m | exit=0 | — | — | unknown (log gone) | **yes** |
| 2026-06-30 09:30 | launchd | 574m | exit=137 | — | — | unknown (log gone) | no |
| 2026-07-03 / 07-07 / 07-10 / 07-14 09:30 (×4) | launchd | — | **no exit ever logged** | — | — | unknown — logs no longer on disk, `launchd.out.log` shows each start immediately followed by the next scheduled start with no exit line between them (consistent with each being superseded/killed before it could log one, not with a clean finish) | no |
| 2026-07-24 09:30 → 07-26 18:43 | launchd | 3433m (57.2h) | exit=0, COUNT-DROP, RC=2 | — | — | unknown (log gone — this is the run section 2 calls "the last real attempt"; its own `local-run-20260724T093002.log` no longer exists, so its merge step can't be directly confirmed either way) | no |
| 2026-08-16 20:31 → 08-18 01:28 | manual | 2033m (33.9h) | exit=0 | 72,145 → 42,251 | 38,409 → 42,251 → 49,174 | **yes** | **yes** |
| 2026-08-28 14:36 → 08-29 05:45 | manual (`FULL`) | 1329m (22.2h) | exit=0 | 68,380 → 30,308 | 94,384 → 30,308 → 78,301 | **yes** | **yes** |
| 2026-08-29 22:23 → 08-30 08:52 | manual (`FULL`) | 922m (15.4h) | exit=137 (killed) | 85,534 → 39,858 | 94,384 → 39,858 → 87,920 | **yes, before the kill** | no |
| 2026-09-08 20:43 → 09-09 07:00 | manual | 902m (15h) | exit=0, COUNT-DROP, RC=2 | 120,696 → 40,551 | 94,384 → 40,551 → 80,789 | **yes** | no |
| 2026-09-22 15:53 → 09-23 04:50 | manual | 1056m (17.6h) | exit=0 | 195,089 → 121,367 | 183,808 → 121,367 → 223,689 | **yes** | **yes** — the run the source-hunt note found; the most recent run of any kind that both completed its merge and published |
| 2026-09-24 01:27 → 09-25 00:55 | manual | 1751m (29.2h) | exit=137 (killed) | 202,893 → 126,488 | 192,805 → 126,488 → 223,940 | **yes, before the kill** | no |
| *(nothing on disk or in any log between 2026-09-25 and 2026-12-10)* | | | | | | | |
| 2026-12-10 18:38 → 20:50 | manual | 132m (2.2h) | exit=1 | 572,132 → 488,403 | — | **no — `BoardLoadTooLarge`: board source 6565 MB, over the 1200 MB ceiling** | no |
| 2026-12-15 22:20–22:21 (×4) | manual | seconds | refused at start | — | — | n/a — blocked by the "board-writer active" guard before scraping began | no |
| 2026-12-15 22:21:50 → 12-16 00:23 | manual | 121m (2h) | exit=1 | 606,459 → 529,997 | — | **no — `BoardLoadTooLarge`: board source 7206 MB, over the 1200 MB ceiling** | no |

**Net: the last `main.py` run that both completed its merge and published is
2026-09-22→09-23 — not July 26.** But the more important correction is what
comes after it: the Sept 24–25 run died mid-pipeline (merge done, published
never happened), and then **nothing attempted a full run again for eleven
weeks** until Dec 10. Both December attempts got further than "declined" —
they launched, scraped for ~2 hours each, and failed at the exact spot
section 3(b)/3(d)'s `BoardLoadTooLarge` guard already named as a risk. That
risk is no longer hypothetical: it has now concretely blocked two real,
supervised attempts, at 6565 MB and 7206 MB respectively, both far over the
1200 MB ceiling. **The board has had zero `main.py` full-pipeline passes
(the whole-board `dedupe()` + `score_board()` + grandfather-guard sequence)
applied to it since Sept 23 — everything it has gained since then (roughly
224K rows then to ~1,023K rows now, per section 3(d)'s live check) came from
the standalone per-source append/backfill scripts and unattended loops listed
in section 1, never from a full run.** Item 1 of the Top 3 risks list
understated this: it isn't that a full run today "would very plausibly take
longer and fail the same way" as July — two of them already did, four months
later, in December, for a documented reason (`BoardLoadTooLarge`), not a
guess.

### The foreign PTS Cloud record: which runs wrote it

Per the dupes-and-noops session's note
(`ptscloud_url_fallback_contamination_2026-12-22.md`, shared-notes folder):
11,029 rows across 7 counties carry one single Guilford parcel's PTS Cloud tax
block, foreign to their own county, because of a weak `url:`-keyed
`dedupe_key()` collision that `url_key_conflict()` fails to catch when either
side is missing owner_name/county. Querying those 11,029 rows' own top-level
`first_seen` directly gives exactly the 17 distinct timestamps the note's
count implies, clustering into four dates:

| Date (first_seen) | Rows written with the foreign block | Is this a `main.py` run? |
|---|---:|---|
| 2026-09-22 15:37 (3 micro-timestamps) | 466 | **Yes** — lands inside the confirmed 2026-09-22→09-23 `main.py` run above (its own `orchestrator.collected` timestamp, 15:53, is minutes after these). |
| 2026-09-28 09:14 | 1 | No — no `main.py` run exists on or near this date in any log; single row, likely incidental. |
| 2026-10-06 17:57–17:58 (7 micro-timestamps) | 8,986 | **No** — there is no `local-run-*.log`, no `launchd.out.log` entry, and no `orchestrator.board_persist` anywhere for this date. The same date shows a 10,917-row first_seen spike for `nc_ptscloud_delinquent_tax` alone (full source histogram below) — almost the whole day's PTS Cloud volume is contaminated, consistent with a bulk re-ingest of just this one source. |
| 2026-10-15 06:40–06:41 (6 micro-timestamps) | 1,576 | **No** — same profile as Oct 6: no run log, no `main.py` trace, a same-day 1,602-row PTS-Cloud-only first_seen spike. This is the date named in the task that prompted this follow-up. |

(An 18th value, `raw.first_seen_run`, is uniform across all 11,029 rows at a
single timestamp, `2026-10-16T19:51:41Z` — that field was evidently stamped
retroactively in one pass, not per-run, so it is not usable as a run marker;
the per-row top-level `first_seen` above is the real signal.)

`counties_nc.nc_ptscloud_delinquent_tax`'s full first_seen histogram shows
the same three real spikes (7,152 on 09-22; 10,917 on 10-06; 1,602 on 10-15)
plus two more with no equivalent `main.py` evidence: 288 rows on 11-19, and
9,065 rows on **12-16** — the same calendar day the second December attempt
died at `BoardLoadTooLarge`, but before `board_persist` ever ran, so those
9,065 rows cannot be from that attempt's own (nonexistent) merge. **None of
the Oct 6 / Oct 15 / Nov 19 / Dec 16 batches came from a `main.py` full run —
each landed through some other write path that bypasses
`merge_prior_board`/`board_persist` entirely**, which is also, mechanically,
why the weak-url collision guard never caught them: that guard runs inside
the same merge step these never went through. The likeliest mechanism found
by reading the code: `scripts/run_remaining.py` lists
`counties_nc.nc_ptscloud_delinquent_tax` among its `SCRAPERS_TO_RUN`, but
that script only ever dumps results to `/tmp/mega_batch_leads.json` — it
does not itself touch the board, so each of these four events implies a
separate, unlogged manual apply step after it ran, not a single reproducible
script. Not root-caused further here — flagging for whoever owns the PTS
Cloud repair, since it means the four undocumented dates are session-driven
backfills with no surviving record of who ran them or how they were applied,
not a scheduled job that can simply be found and fixed in one place.

## 6. Ptscloud reset candidate-selection audit + single-point-of-failure enrichment inventory (added 2026-12-22, late)

### 6.1 Will the normal enrichment loops pick up the 11,028 ptscloud-reset rows?

Tonight a concurrent session cleared a broadcast-contaminated enrichment payload from
11,028 `nc_ptscloud_delinquent_tax` rows (vision, fullmer, bop_federal, condition_tier,
condition_source, entity_type, qa_flags, data_quality, grade, calc, equity,
signal_stack, and others — fully absent now, not reset-to-default; `deed_chain` was
explicitly left untouched on these rows). The question: does any enrichment loop key
on something OTHER than its own field's presence, so it would wrongly keep treating
these rows as already done (the same failure class as the comps-backfill-loop bug
fixed earlier today)?

| Enricher | Candidate check | Picks up the reset rows? |
|---|---|---|
| vision (`scripts/backfill_vision.py`) | `not li.raw.get("vision")` | **Yes** — absence check |
| bop_federal (`enrichment_bop_federal.py`) | `if (li.raw or {}).get("bop_federal"): continue` | **Yes** — absence check |
| condition_tier (`enrichment_cama_condition.py`) | seeds only `if not vt and not li.raw.get("condition_tier")` | **Yes** — absence check |
| entity_type (`enrichment_entity_type.py`) | none — docstring: "Idempotent and unconditional: it always (re)computes and overwrites" | **Yes** — no skip logic exists |
| qa_flags (`enrichment_board_qa.py`) | none — recomputes for every listing passed in | **Yes** — no skip logic exists |
| data_quality (`enrichment_data_quality.py`) | none — recomputes for every listing passed in | **Yes** — no skip logic exists |
| fullmer (`fullmer_rank.rank_board`) | none — docstring: "Removes nothing... count in must equal count out" | **Yes** — no skip logic exists |

**No instance of the comps-loop bug found here.** Every one of these six either checks
for absence of its own just-cleared field, or never skips based on presence at all.
The real open question is not candidate selection but *reach*: `entity_type`,
`qa_flags`, `data_quality`, and `fullmer_rank` all run inside `main.py`'s full
orchestrator or the unscheduled `scripts/enrich_board.py` (ties to section 3's finding
that the weekly job hasn't completed since July and `enrich_board.py`'s ~25 steps run
on no schedule at all) — so these four will get correct values whenever next run over
these rows, but "whenever" is currently undefined. `vision`, `bop_federal`, and
`condition_tier` run on their own Mac cron/launchd cadences (`run_daily_vision.sh`
daily, `supervise_bop_federal_backfill.sh` every 5 min) and will reach these rows on
their normal next pass.

One related design note, not itself a bug right now: `backfill_bop_federal.py` has a
time-bounded "resting" mechanism (`idle_marker`, default `rest_hours=6`) that skips a
whole pass if the last one found nothing left — checked `logs/backfill_bop_federal.idle`
directly, no marker currently exists, so it is not resting and will pick up the reset
rows on its next 5-minute cron tick. Worth knowing this pattern exists elsewhere, since
it is the same shape as the comps bug but time-bounded (hours) rather than permanent.

### 6.2 Single-point-of-failure enrichment inventory

Checked Mac crontab + launchd, VM1 `/etc/cron.d` + `supervise_wrappers.sh`, and VM3
crontab directly (read-only, SSH key `~/.ssh/oracle_vm_correct` only).

| Enrichment | Runs only on | Can a row that exists only elsewhere ever reach it? |
|---|---|---|
| `deed_chain_v2` | VM1 (`supervise_wrappers.sh` loop) | **No, structurally.** `scripts/unattended_vm1_sync.sh` carries VM1's *results* back to Mac fine — the gap is upstream: nothing pushes a Mac-only row onto VM1's own board first. `scripts/central_board_push.sh` (Mac→VM1) only feeds the public dashboard's separate display copy (`rsync`'s to `$REMOTE/incoming/`, built by `vm1_central_board_accept.py`) — confirmed NOT the same board VM1's cron scans. Confirmed gap (see section 4/5 and the parallel dry-run task). |
| `gis_attrs_boardwide`, `backfill_mecklenburg_gis_attrs/code_enforcement/tax` | VM1 (`supervise_wrappers.sh` loop) | Same locality dependency as `deed_chain_v2` — needs the row to exist on VM1's board first, which it may never. **Note:** this is a separate mechanism from whatever populates `raw.gis.queried` (confirmed earlier today to run on VM3 and sync to Mac at ~49% via patch-export) — two differently-named "gis" enrichments exist in this codebase; worth the owner's attention so they aren't conflated. |
| `verification_sweep.py --signal tax_lien` | VM1 (`supervise_wrappers.sh`) | Mac also runs a "combined" verify sweep (`supervise_verify_sweep_combined.sh`, cron, every 5 min) — **not confirmed** whether tax_lien specifically is covered by the Mac combined version too; flagging as unconfirmed rather than assuming single-point. |
| `sos_agent_refresh` (NC SoS, `raw.sos_agent`) | Mac only (`com.highway.foreclosure.sosagent.plist`, daily) | Yes — Mac holds the authoritative/published board, so any row there is reachable. |
| `run_sc_sos_entity.py` (SC SoS) | Mac only (crontab, every 4h) | Yes, same reason. **Correction to an earlier audit pass today:** this does NOT appear in VM1's `supervise_wrappers.sh` — it is Mac-cron-only, not VM1-cron. |
| `incarceration`, `bop_federal`, `comps_verify`, `gaston_rod_batch` backfills | Mac only (cron) | Yes, Mac is authoritative. |
| Vision (daily Gemini pass), `jailrosters`, `lrcpwa`, `parcelcache` | Mac only (launchd) | Yes, Mac is authoritative. |
| `board_db_maintenance` | Runs independently on Mac, VM1, and VM3, each against its own local board/DB | N/A — per-machine housekeeping, not a shared-reach risk. |

**Bottom line for the readiness checklist:** the reach problem is narrower than "VM1
enrichments are blind" — it is specifically that nothing currently pushes a row that
first appears on the Mac onto VM1's own board copy, so VM1-only jobs (`deed_chain_v2`,
the boardwide/Mecklenburg GIS jobs) can never work it. Mac-only and VM3-synced jobs are
all confirmed reachable. Fixing deed_chain_v2 (per the owner's stated lean) by running
it on the Mac directly, scoped to the affected rows, sidesteps this gap entirely
without needing a new Mac→VM1 row-sync mechanism.

## Appendix 2026-12-23: age of patch_existing_rows()'s identity-collision refusal, vs. the original Guilford broadcast bug

`patch_existing_rows()`'s refusal to write a patch whose dedupe_key matches more than one
board row (`unsafe_identity_skipped`) was added `88bdb1731` (2026-11-12), then refined from a
crude `url:`-prefix heuristic to real multiplicity detection by `a22865767` (2026-11-23). The
original Guilford/Rodriguez broadcast-contamination bug -- the one that put a foreign
`nc_ptscloud_delinquent_tax` tax block onto 11,029 other rows, discovered and reset
2026-12-22 -- is described in the source-hunt session's own repair script
(`ptscloud_repair_script_2026-12-22.py`) as "a pre-2026-10-06 fallback-point-parcel broadcast
bug," with the contamination event itself timestamped 2026-10-16T19:51:41Z.

So the guard postdates the bug by about a month: it was not there to catch it the first
time. Verdict on whether it would catch a repeat today: **partially**. If a future broadcast
bug wrote through `patch_existing_rows()` with a shared/weak dedupe_key (the exact
mechanism of the original bug), today's guard refuses it outright (confirmed live this
session: Population A of this same incident's 11,028 affected rows all share one
dedupe_key, from one generic `bcpwa.ncptscloud.com` bare-root URL, and
`patch_existing_rows()` correctly refused to patch any of them as ambiguous). But the
repair script's own docstring says the original contamination "arrived via a hand-run
dump-apply path outside main.py" -- i.e. it did not go through `patch_existing_rows()` at
all. A hand-run script that writes to board_db directly (or that uses
`patch_rows_by_id()`, which trusts an `_expect_key` the caller supplies rather than
re-deriving or checking it against other rows) still bypasses this specific guard
entirely. The guard is real protection against a repeat of the specific failure mode
(one dedupe_key broadcast to many rows via the normal patch path), not a general
guarantee against every way a bad hand-run script could corrupt the board.
