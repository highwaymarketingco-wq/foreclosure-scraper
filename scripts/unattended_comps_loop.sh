#!/bin/bash
# Unattended comps backfill loop -- owner-authorized stopgap for the window
# Claude is unavailable (through 12:00pm 2026-12-21). Walks remaining counties
# largest-missing-first via scripts/backfill_comps.py, moving to the next
# county once the current one stops gaining. Single instance (mkdir lock --
# flock isn't available on macOS), expires automatically, stops on repeated
# failures or low disk/swap. No crontab changes -- this is a plain background
# process, kill its pid to stop early.
set -uo pipefail
cd /Users/cashhigh/foreclosure-scraper || exit 1

LOCKDIR=/tmp/unattended_comps_loop.lockdir
LOGFILE=logs/unattended_comps.log
DONE_FILE=logs/unattended_comps_done_counties.txt
EXPIRE_EPOCH=$(date -j -f "%Y-%m-%d %H:%M:%S" "2026-12-28 10:00:00" "+%s")
MAX_FAILS=3
MIN_FREE_DISK_GB=5
MAX_SWAP_MB=20000

if ! mkdir "$LOCKDIR" 2>/dev/null; then
  echo "$(date '+%F %T') already running, exiting" >> "$LOGFILE"
  exit 1
fi
trap 'rmdir "$LOCKDIR" 2>/dev/null' EXIT

log() { echo "$(date '+%F %T') $*" >> "$LOGFILE"; }

log "=== unattended comps loop starting, pid $$ ==="

fail_count=0

while true; do
  now=$(date +%s)
  if [ "$now" -ge "$EXPIRE_EPOCH" ]; then
    log "expired (reached 2026-12-28 10:00), stopping"
    break
  fi

  free_gb=$(df -g . | awk 'NR==2{print $4}')
  if [ "${free_gb:-999}" -lt "$MIN_FREE_DISK_GB" ]; then
    log "low disk (${free_gb}GB free), stopping"
    break
  fi

  swap_used_mb=$(sysctl -n vm.swapusage 2>/dev/null | sed -E 's/.*used = ([0-9.]+)M.*/\1/')
  if [ -n "$swap_used_mb" ] && awk -v s="$swap_used_mb" -v m="$MAX_SWAP_MB" 'BEGIN{exit !(s>m)}' 2>/dev/null; then
    log "swap exhausted (${swap_used_mb}MB used), stopping"
    break
  fi

  next_county=$(.venv/bin/python3 scripts/_unattended_next_county.py "$DONE_FILE" 2>>"$LOGFILE")
  if [ -z "$next_county" ]; then
    log "no more unclaimed counties with missing comps, stopping"
    break
  fi

  county="${next_county%:*}"
  state="${next_county#*:}"
  log "working on $next_county"

  prev_missing=-1
  stall_count=0

  while true; do
    now=$(date +%s)
    if [ "$now" -ge "$EXPIRE_EPOCH" ]; then
      log "expired mid-county ($next_county), stopping"
      exit 0
    fi

    out=$(BOARD_PATCH_ALLOW_LARGE=1 .venv/bin/python3 scripts/backfill_comps.py --counties "$next_county" --max-rows 1500 2>&1)
    rc=$?
    echo "$out" >> "$LOGFILE"

    if [ "$rc" -ne 0 ]; then
      fail_count=$((fail_count+1))
      log "batch failed (rc=$rc) for $next_county, fail_count=$fail_count"
      if [ "$fail_count" -ge "$MAX_FAILS" ]; then
        log "$MAX_FAILS consecutive failures, stopping"
        exit 1
      fi
      sleep 30
      continue
    fi
    fail_count=0

    candidates=$(echo "$out" | grep -oE 'candidates \(no raw\.comps yet, within --max-rows [0-9,]+\): [0-9,]+' | grep -oE '[0-9,]+$' | tr -d ',')
    missing_now=$(.venv/bin/python3 scripts/_unattended_county_missing.py "$county" "$state" 2>>"$LOGFILE")

    log "$next_county missing_now=${missing_now:-?} candidates=${candidates:-?}"

    if [ "${missing_now:-0}" = "$prev_missing" ]; then
      stall_count=$((stall_count+1))
    else
      stall_count=0
    fi
    prev_missing="${missing_now:-0}"

    if [ "${candidates:-0}" -lt 1500 ] || [ "$stall_count" -ge 2 ]; then
      log "$next_county done or stalled (missing_now=${missing_now:-?}), moving on"
      echo "$state,$county" >> "$DONE_FILE"
      break
    fi
  done
done

log "=== unattended comps loop exiting ==="
