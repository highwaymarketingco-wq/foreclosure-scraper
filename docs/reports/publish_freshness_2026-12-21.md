# Publish & data-freshness audit — 2026-12-21

Read-only investigation first, then one push (Mac → origin, clean fast-forward).
All times UTC unless marked EST. Checked ~19:00–19:15 UTC 2026-12-21.

## 1. GitHub sync — Mac / VM1 / VM3

**Mac → origin/main:** was 5 commits ahead, 0 behind. Pushed cleanly:
`3c75e324a..fa4767fc4`. Mac and origin/main are now identical at the commit level
(working tree still has the usual uncommitted live board-data churn, which the
4-hourly checkpoint job will pick up — see §2).

**VM1** (`opc@129.146.168.104`): git fetch from VM1 to GitHub hangs (the known
git-protocol-hang on this VM; killed after ~20s, did not touch anything on VM1).
VM1's locally-known `origin/main` ref is `9179356e4` (2026-12-18 12:40 EST) — **133
commits stale**, i.e. VM1 has not actually fetched from GitHub in ~3 days. VM1 has
exactly 2 commits of its own past that point: `93fda0fea` (preflight disk guard in
`patch_existing_rows`) and `2c228785c` (skip the post-write guard when preflight
already ran). **Both are already on origin/main in a more complete form**: origin's
`patch_existing_rows` already calls `_disk_guard(listings_path)` before the first
part is written (the exact torn-board fix VM1 re-invented), and origin's
`_count_guard_and_backup()` already takes `disk_checked=True` and is called that way
at *two* sites (VM1's version only wired one). Nothing from VM1 needs to be ported.
No VM1 state was restarted or changed, per instruction (a DB cutover is in progress
there).

**VM3** (`opc@137.131.50.151`): same git-fetch hang, same handling. VM3's known
`origin/main` is `e242b1946` (2026-12-17 12:48 EST) — further behind. 10 commits are
VM3-only. Two (`75af1bec`, `1cfbd5bd`) are themselves explicit "sync from Mac/origin"
commits — already equivalent to what's on origin. One (`b51249e0`) is a board-data
checkpoint, not code — already reconciled onto the live board via the comps patch
pipeline (not git; see prior recovery work). The remaining five
(`8511e4cc`/`3bb6ab2e` self-healing cron supervisors, `fe76b004` Greenville SC
addition, `fcba3c88`/`828beecb` nc_ecourts_divorce landing script,
`ca2acb7a` nc_ecourts_lis_pendens time-budget fix) **all already exist on origin**,
usually from independent parallel work — e.g. origin has its own commit
`93edb5682` with the identical description "nc_ecourts_lis_pendens was dropping
60% of its corpus to a stale time budget." Confirmed present: both supervisor
scripts, Greenville SC in `run_comps_sweep.sh`, both landing scripts, and the fixed
time-budget constant. **Nothing from VM3 needs to be ported either.**

**Net: GitHub is now fully current with the Mac's commit history. VM1 and VM3 each
carry a handful of local commits, all of which are superseded by equivalent or more
complete code already on origin — this is parallel reinvention, not missing work.**

## 2. GitHub's board data vs. the live Mac board

- Last commit to `docs/board.manifest.json` on origin: **987,081 rows**, `written_at`
  2026-12-21T16:40:27Z (commit `3c75e324a`, "board checkpoint... 12:08" EST).
- Live Mac board right now: **1,008,840 rows**, `written_at` 2026-12-21T19:00:43Z.
- **Stale by 21,759 rows / ~2h33m**, which is normal and expected — not a problem.

**What publishes it:** `scripts/checkpoint_board_commit.py --wait 600`, run by cron
`0 */4 * * *` (i.e. at :00 past every 4th hour — 00, 04, 08, 12, 16, 20 UTC-adjusted
to the cron's local clock). It commits + pushes the current board snapshot. Next
run due ~20:40 local (within the hour from now). The job already exists and is on
schedule; no new job is needed to keep this current — the ~2–4h lag is this job's
normal cadence, not a failure.

## 3. board.highwaymarketing.co (served from VM1) vs. the boards

- VM1's own raw board (`docs/board.manifest.json` on VM1, read live): **990,233
  rows**, `written_at` 2026-12-21T19:01:02Z — essentially real-time, consistent with
  the DB-cutover work happening there right now.
- `board.highwaymarketing.co` `/api/stats`: **`total: 853,157`**.
- `board.highwaymarketing.co` `/api/listings`: same total, `853,157`.

**What each number means:** VM1's raw board (990,233) is every row physically on
VM1. The dashboard API's 853,157 is a **scored/eligible subset** — rows that passed
the triage/scoring pipeline (`by_triage` breaks it into `clean` 727,591 + `caution`
122,942 + `hard_stop` 2,624 = 853,157). The gap, **137,076 rows (13.8% of VM1's
board), never qualified for the scored dashboard** — not a sync failure, a filter.
(Note: an earlier note in this project's memory cited the API total as "~549K" —
that's now stale; the live figure is 853,157. Memory has been corrected.)

Chain, oldest→freshest: **GitHub (987,081, ~2.5h stale) → VM1 raw board (990,233,
live) → VM1 scored/API (853,157, a filtered subset of VM1's own board, live) → Mac
live board (1,008,840, the real "source of truth," ~18,607 rows ahead of VM1's raw
board)**. No cron/script was found on Mac or VM1 that syncs Mac's board to VM1 (no
VM1 crontab at all; `sync_vm_patch_exports.py` on Mac is wired to VM3, not VM1) — the
Mac→VM1 freshness mechanism is either manual or owned by the in-progress DB-cutover
work. Flagging, not fixing, per the no-touch-VM1 instruction.

**`assets.highwaymarketing.co` — confirmed NXDOMAIN** from both the Mac and VM3.
This is a real, active dependency, not a dead reference: `docs/dashboard.js` (the
**GitHub Pages**–hosted dashboard, a separate page from board.highwaymarketing.co,
live at the default `github.io` URL, HTTP 200) hardcodes
`DATA_BASE = "https://assets.highwaymarketing.co/"` and fetches every large board
payload (listings parts, detail shards, parcel photos) from there — added 5 days ago
(commit `3642c9855`, 2026-12-16) because GitHub Pages' own 950MB build-size limit
can no longer hold those files. `docs/RUNBOOK_VM3_BOARD_DB.md` says an hourly check
is supposed to alert if that domain stops updating — no evidence that alert exists
or has fired. **Net effect: the GitHub Pages dashboard's big board view is currently
broken** (small same-origin files like `run_meta.json` still load fine). This is a
DNS record that was never created (or was removed) for a domain the live code
depends on — needs the DNS record pointed at wherever the payloads are actually
served from.

## 4. Staleness summary and keep-current jobs

| What | Stale by | Job that keeps it current | Status |
|---|---|---|---|
| GitHub commit history (code) | 0 — just pushed | none needed (direct push) | current |
| GitHub `docs/` board snapshot | 21,759 rows / ~2.5h | `0 */4 * * * ... checkpoint_board_commit.py --wait 600` | **exists, on schedule** |
| VM1's known `origin/main` ref | 133 commits / ~3 days | VM1 never fetches — no cron found | **no job; VM1 untouched per instruction** |
| VM3's known `origin/main` ref | more commits / ~4 days | same — no cron found on VM3 | **no job; not a problem since VM3's local commits are all superseded already** |
| VM1 board vs. Mac live board | ~18,607 rows | none found (no VM1 crontab; `sync_vm_patch_exports.py` targets VM3, not VM1) | **unclear — likely manual or owned by the active DB-cutover work** |
| `assets.highwaymarketing.co` | indefinite (never resolved) | none — DNS record missing | **broken dependency, needs a DNS fix, not a cron** |

No crontab was edited. Lines quoted above (`0 */4 * * * ...checkpoint_board_commit.py`)
are already live on the Mac's crontab — nothing to add there. The one real gap found
is the missing `assets.highwaymarketing.co` DNS record.
