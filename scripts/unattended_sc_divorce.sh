#!/bin/bash
# Detached round-chain for backfill_sc_divorce.py while Claude is unavailable.
# Single instance via lockfile, expires by a fixed deadline, stops after 3
# consecutive failures. No crontab changes -- this is a plain nohup'd loop.
set -u
cd /Users/cashhigh/foreclosure-scraper

LOCKFILE=/tmp/unattended_sc_divorce.lock
LOGFILE=logs/unattended_sc_divorce.log
EXPIRE_EPOCH=$(date -j -f "%Y-%m-%d %H:%M:%S" "2027-01-24 10:00:00" "+%s")

mkdir -p logs
# Off switch (2026-12-28): every pass dropped all patches as key collisions, and it was
# restarted after being stopped. Remove the file to turn the loop back on.
STOPFILE=logs/unattended_sc_divorce.stop
[ -f "$STOPFILE" ] && { echo "$(date) stop file present, not starting" >> "$LOGFILE"; exit 0; }

if [ -f "$LOCKFILE" ]; then
    oldpid=$(cat "$LOCKFILE" 2>/dev/null)
    if [ -n "$oldpid" ] && kill -0 "$oldpid" 2>/dev/null; then
        echo "$(date) already running as pid $oldpid, exiting" >> "$LOGFILE"
        exit 1
    fi
fi
echo $$ > "$LOCKFILE"
echo "$(date) unattended_sc_divorce loop started, pid $$, expires $(date -r "$EXPIRE_EPOCH")" >> "$LOGFILE"

fail_count=0
round=0

while true; do
    [ -f "$STOPFILE" ] && { echo "$(date) stop file present, stopping" >> "$LOGFILE"; break; }
    now_epoch=$(date "+%s")
    if [ "$now_epoch" -ge "$EXPIRE_EPOCH" ]; then
        echo "$(date) reached expiry, stopping" >> "$LOGFILE"
        break
    fi

    round=$((round + 1))
    echo "$(date) starting round $round" >> "$LOGFILE"
    BOARD_PATCH_ALLOW_LARGE=1 .venv/bin/python3 scripts/backfill_sc_divorce.py --max-rounds 1 >> "$LOGFILE" 2>&1
    rc=$?

    if [ "$rc" -eq 0 ]; then
        fail_count=0
        echo "$(date) round $round exited 0" >> "$LOGFILE"
    else
        fail_count=$((fail_count + 1))
        echo "$(date) round $round exited $rc (consecutive failures: $fail_count)" >> "$LOGFILE"
        if [ "$fail_count" -ge 3 ]; then
            echo "$(date) 3 consecutive failures, stopping" >> "$LOGFILE"
            break
        fi
    fi
done

rm -f "$LOCKFILE"
echo "$(date) loop exited, pid $$" >> "$LOGFILE"
