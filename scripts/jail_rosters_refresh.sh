#!/bin/zsh
# Daily launchd wrapper for backfill_jail_rosters.py --apply (added 2026-11-23, first
# real --apply landed as bdddd45 after the board_lock wait= fix in b2a1a32). The script
# acquires its own board_lock internally (wait=1800, poll=10) -- this wrapper does NOT
# also take board_lock_acquire, that would be redundant with/conflict against it.
#
# Once-daily, not a 5-min supervisor: the script does one full 33-county pass per
# invocation and exits; there is nothing to "relaunch if dead" the way incarceration/
# bop_federal (continuous paced loops) need.
set -u
ROOT=/Users/cashhigh/foreclosure-scraper
cd "$ROOT" || exit 1
LOG="$ROOT/logs/jail_rosters_refresh.log"
mkdir -p "$ROOT/logs"

# MEMORY GUARD (2026-12-22): --apply used to build one scoped_by_county dict from a single
# board scan covering every usable county before any batch ran, holding every targeted
# county's rows in memory for the whole run -- hit 24GB RSS on this 24GB Mac (pid 92230,
# 01:33 UTC) and pushed swap 6GB -> 10GB before the owner killed it. Fixed in
# backfill_jail_rosters.py (scan once per checkpoint batch instead of once for all counties),
# marked with the literal string STREAMING_FIX_MARKER. Refuse to launch if a rollback or a
# stale checkout somehow lost that fix, rather than silently repeating the OOM -- a guard
# here, not a crontab edit, since this is a launchd job, not cron, and the check belongs next
# to the thing it protects.
if ! grep -q "STREAMING_FIX_MARKER" "$ROOT/scripts/backfill_jail_rosters.py" 2>/dev/null; then
  echo "=== jail_rosters_refresh $(date): REFUSING to start -- backfill_jail_rosters.py is missing the 2026-12-22 streaming fix (STREAMING_FIX_MARKER not found). Known to OOM the whole machine; fix it before running again. ===" >> "$LOG"
  exit 1
fi

. "$ROOT/scripts/job_event.sh"
job_event_begin jail_rosters
trap 'job_event_finalize' EXIT INT TERM

echo "=== jail_rosters_refresh $(date) ===" >> "$LOG"
job_run "${JAIL_ROSTERS_TIMEOUT:-3600}" "$ROOT/.venv/bin/python3" scripts/backfill_jail_rosters.py --apply >>"$LOG" 2>&1
RC=$JOB_RUN_RC
if [ "$RC" -ne 0 ]; then
  echo "=== jail_rosters FAILED rc=$RC ===" >> "$LOG"
  job_event_end failed "" "rc=$RC"
  exit 1
fi
job_event_end ok ""
