#!/bin/bash
# Standalone loop: export the board database to docs/, then run the existing git
# checkpoint, on a repeating interval -- so docs/, GitHub and the dashboard stay
# current now that writers are database-routed (BOARD_DB set) and no longer touch
# docs/ directly. Preferred over a new cron line (stage 6 of the Mac board_db
# cutover plan): a standalone loop needs no crontab edit and is easy to stop.
#
# Usage: BOARD_DB=/path/to/board.db nohup caffeinate -i bash scripts/unattended_board_db_export.sh &
set -u
cd /Users/cashhigh/foreclosure-scraper

: "${BOARD_DB:?BOARD_DB must be set}"
LOCKFILE=/tmp/unattended_board_db_export.lock
LOGFILE=logs/unattended_board_db_export.log
INTERVAL_S="${BOARD_DB_EXPORT_INTERVAL_S:-1800}"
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

    echo "$(date) export+publish starting" >> "$LOGFILE"
    sh scripts/board_db_publish.sh --every 0 --wait 900 -- \
        .venv/bin/python3 scripts/checkpoint_board_commit.py --wait 600 >> "$LOGFILE" 2>&1
    rc=$?

    if [ "$rc" -eq 0 ]; then
        fail_count=0
        echo "$(date) export+publish ok" >> "$LOGFILE"
    elif [ "$rc" -eq 75 ]; then
        echo "$(date) export skipped, board lock busy the whole wait (not counted as a failure)" >> "$LOGFILE"
    else
        fail_count=$((fail_count + 1))
        echo "$(date) export+publish exited $rc (consecutive failures: $fail_count)" >> "$LOGFILE"
        if [ "$fail_count" -ge "$MAX_FAILS" ]; then
            echo "$(date) $MAX_FAILS consecutive failures, stopping" >> "$LOGFILE"
            break
        fi
    fi

    sleep "$INTERVAL_S"
done

rm -f "$LOCKFILE"
echo "$(date) loop exited, pid $$" >> "$LOGFILE"
