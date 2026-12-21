#!/bin/bash
# Standalone loop: export the board database to docs/ on a repeating interval -- so
# docs/ (and from there GitHub and the dashboard) stays current now that writers are
# database-routed (BOARD_DB set) and no longer touch docs/ directly. Preferred over a
# new cron line (stage 6 of the Mac board_db cutover plan): a standalone loop needs no
# crontab edit and is easy to stop.
#
# Export-only, deliberately -- it does NOT run checkpoint_board_commit.py. That cron
# job (every 4h, already in crontab) is the sole committer/pusher: checkpoint_board_commit.py
# never mutates the board and skips cleanly with nothing staged, so running it from here
# too would not corrupt anything, but it WOULD double the commit frequency the repo-size
# tradeoff in its own docstring already chose 4h for (each docs/*.json.gz commit is a full
# new blob, not a diffable delta -- see GitHub issue #131 / OPERATIONS.md section 8). One
# owner, one commit cadence: this loop only keeps docs/ itself current; the existing cron
# commits it.
#
# `board_db.py export --if-stale 0` (called via board_db_publish.sh below) already skips
# cleanly -- no file rewrite, near-instant lock hold -- whenever unexported_writes is 0,
# so the 2-hour interval here is how often we even ASK, not a separate skip check.
#
# Usage: BOARD_DB=/path/to/board.db nohup caffeinate -i bash scripts/unattended_board_db_export.sh &
set -u
cd /Users/cashhigh/foreclosure-scraper

: "${BOARD_DB:?BOARD_DB must be set}"
LOCKFILE=/tmp/unattended_board_db_export.lock
LOGFILE=logs/unattended_board_db_export.log
INTERVAL_S="${BOARD_DB_EXPORT_INTERVAL_S:-7200}"
EXPIRE_EPOCH=$(date -j -f "%Y-%m-%d %H:%M:%S" "2026-12-28 10:00:00" "+%s")

mkdir -p logs

if [ -f "$LOCKFILE" ]; then
    oldpid=$(cat "$LOCKFILE" 2>/dev/null)
    if [ -n "$oldpid" ] && kill -0 "$oldpid" 2>/dev/null; then
        echo "$(date) already running as pid $oldpid, exiting" >> "$LOGFILE"
        exit 1
    fi
fi
echo $$ > "$LOCKFILE"
echo "$(date) unattended_board_db_export loop started, pid $$, expires $(date -r "$EXPIRE_EPOCH"), interval ${INTERVAL_S}s" >> "$LOGFILE"

fail_count=0
MAX_FAILS=3

while true; do
    now_epoch=$(date "+%s")
    if [ "$now_epoch" -ge "$EXPIRE_EPOCH" ]; then
        echo "$(date) reached expiry, stopping" >> "$LOGFILE"
        break
    fi

    echo "$(date) export starting" >> "$LOGFILE"
    t0=$(date +%s)
    sh scripts/board_db_publish.sh --every 0 --wait 900 >> "$LOGFILE" 2>&1
    rc=$?
    held_s=$(( $(date +%s) - t0 ))

    if [ "$rc" -eq 0 ]; then
        fail_count=0
        echo "$(date) export ok, lock held ${held_s}s (near-instant if it only skipped; see the JSON line above for which)" >> "$LOGFILE"
    elif [ "$rc" -eq 75 ]; then
        echo "$(date) export skipped, board lock busy the whole wait (${held_s}s waited; not counted as a failure)" >> "$LOGFILE"
    else
        fail_count=$((fail_count + 1))
        echo "$(date) export exited $rc after ${held_s}s (consecutive failures: $fail_count)" >> "$LOGFILE"
        if [ "$fail_count" -ge "$MAX_FAILS" ]; then
            echo "$(date) $MAX_FAILS consecutive failures, stopping" >> "$LOGFILE"
            break
        fi
    fi

    sleep "$INTERVAL_S"
done

rm -f "$LOCKFILE"
echo "$(date) loop exited, pid $$" >> "$LOGFILE"
