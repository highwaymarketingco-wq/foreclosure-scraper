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
