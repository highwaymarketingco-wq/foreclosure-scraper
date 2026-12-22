#!/bin/bash
# Unattended SC comps backfill loop: extract -> ship to VM2 -> match -> apply.
# Runs Greenville first; once its own pool is exhausted (extractor exit 3), moves
# to York (comps_tight, 80,550 rows, 0.0% coverage per gap_matrix_2026-12-22.json)
# and stays there (same plain-HTTP comps engine, same unattended_apply_patches.py,
# just a different county filter -- no new matching/apply logic). Runs without
# Claude supervision until EXPIRY or a stop condition. Started by hand
# (nohup + caffeinate); not installed in crontab. Never bypasses the board lock --
# 2026-12-21: unattended_apply_patches.py now takes board_lock() itself (ordinary,
# since it only ever calls patch_existing_rows()), so it runs directly, no longer
# wrapped in scripts/with_board_lock.sh.
set -uo pipefail

ROOT="/Users/cashhigh/foreclosure-scraper"
STATE_DIR="$ROOT/var/unattended_vm2"
LOG="$ROOT/logs/unattended_vm2.log"
PIDFILE="$STATE_DIR/loop.pid"
EXPIRY="2026-12-28 10:00:00"
VM2_HOST="opc@161.153.104.219"
SSH_KEY="$HOME/.ssh/oracle_vm_correct"
MAX_FAILS=3
MIN_DISK_GB=5

mkdir -p "$STATE_DIR" "$ROOT/logs"
COUNTY_STATE="$STATE_DIR/county.state"

log() { printf '%s %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$*" >> "$LOG"; }

county() { cat "$COUNTY_STATE" 2>/dev/null || echo "greenville"; }
extractor_for() {
  case "$1" in
    greenville) echo "unattended_extract_greenville.py" ;;
    york) echo "unattended_extract_york.py" ;;
  esac
}
county_label_for() {
  case "$1" in
    greenville) echo "Greenville:SC" ;;
    york) echo "York:SC" ;;
  esac
}

if [ -f "$PIDFILE" ]; then
  OLDPID="$(cat "$PIDFILE" 2>/dev/null)"
  if [ -n "$OLDPID" ] && kill -0 "$OLDPID" 2>/dev/null; then
    echo "already running as pid $OLDPID" >&2
    exit 1
  fi
fi
echo $$ > "$PIDFILE"
trap 'rm -f "$PIDFILE"; log "loop exiting (pid $$)"' EXIT

log "loop started (pid $$), expiry $EXPIRY"
FAIL_COUNT=0
EXPIRY_EPOCH="$(date -j -f "%Y-%m-%d %H:%M:%S" "$EXPIRY" +%s)"

while true; do
  NOW_EPOCH="$(date +%s)"
  if [ "$NOW_EPOCH" -ge "$EXPIRY_EPOCH" ]; then
    log "expired ($EXPIRY), stopping"
    break
  fi

  FREE_GB="$(df -g "$ROOT" | awk 'NR==2{print $4}')"
  if [ "${FREE_GB:-0}" -lt "$MIN_DISK_GB" ]; then
    log "low disk (${FREE_GB}GB free < ${MIN_DISK_GB}GB), stopping"
    break
  fi

  RID="u$(date +%s)"
  CAND="$STATE_DIR/cand_$RID.json"
  PATCHES="$STATE_DIR/patches_$RID.json"
  CTY="$(county)"
  LABEL="$(county_label_for "$CTY")"

  log "round $RID: county=$CTY extracting"
  if ! "$ROOT/.venv/bin/python3.12" "$ROOT/scripts/$(extractor_for "$CTY")" "$CAND" >> "$LOG" 2>&1; then
    RC=$?
    if [ "$RC" -eq 3 ]; then
      if [ "$CTY" = "greenville" ]; then
        log "round $RID: Greenville exhausted, switching to York"
        echo "york" > "$COUNTY_STATE"
        continue
      fi
      log "round $RID: York exhausted too, stopping (not a failure)"
      break
    fi
    FAIL_COUNT=$((FAIL_COUNT + 1))
    log "round $RID: county=$CTY extract FAILED rc=$RC ($FAIL_COUNT/$MAX_FAILS)"
    [ "$FAIL_COUNT" -ge "$MAX_FAILS" ] && { log "3 consecutive failures, stopping"; break; }
    sleep 60
    continue
  fi

  log "round $RID: county=$CTY shipping to VM2"
  if ! scp -i "$SSH_KEY" -o ConnectTimeout=15 "$CAND" "$ROOT/scripts/vm2_comps_runner.py" "$VM2_HOST:/tmp/" >> "$LOG" 2>&1; then
    FAIL_COUNT=$((FAIL_COUNT + 1))
    log "round $RID: scp-out FAILED ($FAIL_COUNT/$MAX_FAILS)"
    rm -f "$CAND"
    [ "$FAIL_COUNT" -ge "$MAX_FAILS" ] && { log "3 consecutive failures, stopping"; break; }
    sleep 60
    continue
  fi

  log "round $RID: county=$CTY matching on VM2"
  if ! ssh -i "$SSH_KEY" -o ConnectTimeout=15 "$VM2_HOST" \
      "cd ~/foreclosure-scraper && .venv/bin/python3 /tmp/vm2_comps_runner.py /tmp/cand_$RID.json /tmp/patches_$RID.json" >> "$LOG" 2>&1; then
    FAIL_COUNT=$((FAIL_COUNT + 1))
    log "round $RID: match FAILED ($FAIL_COUNT/$MAX_FAILS)"
    rm -f "$CAND"
    ssh -i "$SSH_KEY" -o ConnectTimeout=15 "$VM2_HOST" "rm -f /tmp/cand_$RID.json /tmp/patches_$RID.json" >> "$LOG" 2>&1
    [ "$FAIL_COUNT" -ge "$MAX_FAILS" ] && { log "3 consecutive failures, stopping"; break; }
    sleep 60
    continue
  fi

  log "round $RID: county=$CTY pulling patches"
  if ! scp -i "$SSH_KEY" -o ConnectTimeout=15 "$VM2_HOST:/tmp/patches_$RID.json" "$PATCHES" >> "$LOG" 2>&1; then
    FAIL_COUNT=$((FAIL_COUNT + 1))
    log "round $RID: scp-in FAILED ($FAIL_COUNT/$MAX_FAILS)"
    rm -f "$CAND"
    ssh -i "$SSH_KEY" -o ConnectTimeout=15 "$VM2_HOST" "rm -f /tmp/cand_$RID.json /tmp/patches_$RID.json" >> "$LOG" 2>&1
    [ "$FAIL_COUNT" -ge "$MAX_FAILS" ] && { log "3 consecutive failures, stopping"; break; }
    sleep 60
    continue
  fi

  ssh -i "$SSH_KEY" -o ConnectTimeout=15 "$VM2_HOST" "rm -f /tmp/cand_$RID.json /tmp/patches_$RID.json" >> "$LOG" 2>&1

  log "round $RID: county=$CTY applying"
  if BOARD_PATCH_ALLOW_LARGE=1 "$ROOT/.venv/bin/python3.12" "$ROOT/scripts/unattended_apply_patches.py" \
      "$PATCHES" "unattended_vm2_$RID" "$LABEL" >> "$LOG" 2>&1; then
    log "round $RID: county=$CTY APPLIED"
    FAIL_COUNT=0
  else
    FAIL_COUNT=$((FAIL_COUNT + 1))
    log "round $RID: county=$CTY apply FAILED ($FAIL_COUNT/$MAX_FAILS)"
    [ "$FAIL_COUNT" -ge "$MAX_FAILS" ] && { log "3 consecutive failures, stopping"; break; }
  fi

  rm -f "$CAND" "$PATCHES"
  sleep 5
done
