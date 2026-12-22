#!/bin/zsh
# Land-records refresh: fill lrcpwa addresses/values/photos deferred by the API rate
# limit, recompute tags, commit + push. Scheduled at 08:00 by
# deploy/mac/com.highway.foreclosure.lrcpwa.plist (it was 12:00 and lost every day the
# 09:30 vision job ran long; see docs/ops_fixes_2026-09-21.md O6).
set -uo pipefail
# launchd hands a job a minimal PATH. dailycourt failed 31 days in a row with
# "uv: command not found" (audit O10/O12), so every wrapper sets it and checks.
export PATH="$HOME/.local/bin:/opt/homebrew/bin:$PATH"
ROOT="${FORECLOSURE_ROOT:-$HOME/foreclosure-scraper}"; cd "$ROOT" || exit 1
mkdir -p "$ROOT/logs"
LOG="$ROOT/logs/lrcpwa_refresh.log"          # was /tmp, which a reboot empties (audit O10)
exec >> "$LOG" 2>&1
echo "=== lrcpwa_refresh $(date) ==="

. "$ROOT/scripts/job_event.sh"
JOB_EVENT_ROOT="$ROOT"
job_event_begin lrcpwa
trap 'job_event_finalize' EXIT INT TERM

if ! command -v uv >/dev/null 2>&1; then
  echo "!! uv not found on PATH ($PATH)"; job_event_end failed "" "uv_not_found"; exit 127
fi

# NO BOARD LOCK HERE (2026-12-22, same restructuring as run_daily_vision.sh's
# 2026-12-22 fix). It used to be a real lock held across the whole
# load_board -> mutate -> write_artifact -> COMMIT span (what used to be here was a
# pgrep list, and it was TOCTOU-racy by construction: a check taken BEFORE the
# critical section can always lose to a writer that starts after it; see git blame
# for that history). On 2026-08-10 this pass resolved 1,064 parcels, filled 343
# county values, tagged 410 absentee owners, wrote 38,500 listings and pushed — and
# the 09:30 vision job wrote its 09:33 board back at 13:36 and reverted every one of
# them. That incident predates the board_db cutover: it was a load_board() ->
# write_artifact() race, which the board-routed patch_existing_rows() write
# lrcpwa_refresh.py now makes is not exposed to the same way.
#
# lrcpwa_refresh.py now owns its own locking end to end: no lock during the lrcpwa
# network lookups below, a short board_lock() around just the final patch write, and
# the git commit+push (docs/parcel_photos only -- board.db is gitignored) under
# git_commit_lock, all inside the script itself (see its publish()). It also guards
# against two lrcpwa_refresh runs overlapping each other via its own
# logs/.lrcpwa_refresh.lock flock, replacing the overlap protection this shell lock
# used to provide as a side effect.
#
# FOUND 2026-11-23: every run since at least 11/16 resolved real parcels (78-80/night
# address-filled) then lost ALL of it at the final write -- patch_existing_rows()'s own
# size-proportional-cost ceiling (board now 5.68GB, over the 2300MB default) refuses the
# write every time, rc=1, nothing committed. Same ceiling family as the vision-cache fix
# (run_daily_vision.sh); patch_existing_rows is "measurably cheap per row" per its own
# docstring, unlike load_board() -- safe to override here, already proven safe tonight.
export BOARD_PATCH_ALLOW_LARGE=1
job_run "${LRCPWA_TIMEOUT:-3300}" uv run python scripts/lrcpwa_refresh.py
RC=$JOB_RUN_RC
if [ "$RC" -ne 0 ]; then
  echo "pass failed rc=$RC"; job_event_end failed "" "rc=$RC"; exit 1
fi
job_event_end ok
echo "=== done $(date) ==="
