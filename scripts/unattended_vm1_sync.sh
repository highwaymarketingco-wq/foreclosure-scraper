#!/bin/bash
# Unattended VM1 drain loop: VM1 produces patch_export files faster than any fixed-interval
# cron can clear (~380 files / 1.5GB per 90 min seen 2026-12-21) and its disk was down to
# 7.6GB free, so this runs 40-file chunks back to back while a backlog exists, instead of
# waiting for a schedule. Also carries the hourly tax_lien verification-ledger merge (the
# one signal that actually diverges on VM1 -- see scripts/merge_vm1_ledger_signal.py).
#
#   nohup bash scripts/unattended_vm1_sync.sh >/dev/null 2>&1 &
#
# Single instance (lockfile), expires on its own, a stop file ends it cleanly between chunks.
# No crontab entry.
#
# LOCK SHAPE. Never wrap sync_vm_patch_exports.py or merge_vm1_ledger_signal.py in an outer
# with_board_lock.sh here: each already takes the Mac board lock itself, scoped to ONLY its
# apply/save step (board_lock(..., wait=...) inside the script) -- the scp pull and the
# merge_from()/merge_payloads() computation run lock-free before it. Wrapping them in an outer
# lock call (as an earlier run of this task did) holds the lock for the whole pull+merge+apply
# span and starves every other board writer; that is the mistake this script exists to not
# repeat. The lock's own queueing/fairness is the database session's territory -- this script
# does not touch lock code, it just stops holding the lock longer than the apply itself needs.
set -uo pipefail

ROOT="/Users/cashhigh/foreclosure-scraper"
STATE_DIR="$ROOT/var/unattended_vm1_sync"
LOG="$ROOT/logs/unattended_vm1_sync.log"
PIDFILE="$STATE_DIR/loop.pid"
STOPFILE="$STATE_DIR/STOP"
EXPIRY="2027-01-24 10:00:00"
VM1_HOST="opc@129.146.168.104"
SSH_KEY="$HOME/.ssh/oracle_vm_correct"
VM1_EXPORT_DIR="/home/opc/foreclosure-scraper/patch_export"
BOARD_DB_PATH="$ROOT/board.db"
CHUNK_SIZE=40
CHUNK_WAIT_S=1800          # how long one chunk's apply step may wait for the board lock
IDLE_SLEEP_S=600           # VM1 has fewer than CHUNK_SIZE unsynced files: back off 10 min
MIN_BACKLOG_FOR_CHUNK=40
MAX_WAIT_MIN=360           # fewer files than that still go once the oldest has waited this long
LEDGER_SIGNAL="tax_lien"
LEDGER_EVERY_S=3600        # hourly
MAX_FAILS=3

mkdir -p "$STATE_DIR" "$ROOT/logs"

log() { printf '%s %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$*" >> "$LOG"; }

if [ -f "$PIDFILE" ]; then
  OLDPID="$(cat "$PIDFILE" 2>/dev/null)"
  if [ -n "$OLDPID" ] && kill -0 "$OLDPID" 2>/dev/null; then
    echo "already running as pid $OLDPID" >&2
    exit 1
  fi
fi
echo $$ > "$PIDFILE"
trap 'rm -f "$PIDFILE"; log "loop exiting (pid $$)"' EXIT

log "loop started (pid $$), expiry $EXPIRY, chunk_size=$CHUNK_SIZE"
EXPIRY_EPOCH="$(date -j -f "%Y-%m-%d %H:%M:%S" "$EXPIRY" +%s)"
FAIL_COUNT=0
LAST_LEDGER_EPOCH=0

remote_unsynced_count() {
  ssh -i "$SSH_KEY" -o ConnectTimeout=15 "$VM1_HOST" \
    "ls $VM1_EXPORT_DIR/*.json 2>/dev/null | wc -l" 2>/dev/null | tr -d ' '
}

# 1 when any unsynced export is older than MAX_WAIT_MIN (else 0): below the chunk size a slow
# producer's files would otherwise wait with no limit (18 files, 11h, 2026-12-29).
remote_overdue_count() {
  ssh -i "$SSH_KEY" -o ConnectTimeout=15 "$VM1_HOST" \
    "find $VM1_EXPORT_DIR/ -maxdepth 1 -name '*.json' -mmin +$MAX_WAIT_MIN -print -quit 2>/dev/null | wc -l" \
    2>/dev/null | tr -d ' '
}

while true; do
  NOW_EPOCH="$(date +%s)"
  if [ "$NOW_EPOCH" -ge "$EXPIRY_EPOCH" ]; then
    log "expired ($EXPIRY), stopping"
    break
  fi
  if [ -f "$STOPFILE" ]; then
    log "stop file present ($STOPFILE), stopping"
    break
  fi

  BACKLOG="$(remote_unsynced_count)"
  if [ -z "$BACKLOG" ]; then
    FAIL_COUNT=$((FAIL_COUNT + 1))
    log "could not read VM1 backlog count ($FAIL_COUNT/$MAX_FAILS)"
    [ "$FAIL_COUNT" -ge "$MAX_FAILS" ] && { log "3 consecutive failures, stopping"; break; }
    sleep 60
    continue
  fi

  OVERDUE=0
  if [ "$BACKLOG" -gt 0 ] && [ "$BACKLOG" -lt "$MIN_BACKLOG_FOR_CHUNK" ]; then
    OVERDUE="$(remote_overdue_count)"
  fi

  if [ "$BACKLOG" -ge "$MIN_BACKLOG_FOR_CHUNK" ] || [ "${OVERDUE:-0}" -gt 0 ]; then
    log "chunk start: backlog=$BACKLOG, pulling+merging+applying up to $CHUNK_SIZE files"
    OUT="$(cd "$ROOT" && BOARD_DB="$BOARD_DB_PATH" BOARD_PATCH_ALLOW_LARGE=1 \
      "$ROOT/.venv/bin/python3" "$ROOT/scripts/sync_vm_patch_exports.py" \
      --vm-host "$VM1_HOST" --ssh-key "$SSH_KEY" --vm-export-dir "$VM1_EXPORT_DIR" \
      --merge --max-files "$CHUNK_SIZE" --wait "$CHUNK_WAIT_S" 2>&1)"
    RC=$?
    TOTALS="$(printf '%s\n' "$OUT" | grep '=== totals ===' || true)"
    if [ "$RC" -eq 0 ] && [ -n "$TOTALS" ]; then
      log "chunk done: $TOTALS"
      FAIL_COUNT=0
    else
      FAIL_COUNT=$((FAIL_COUNT + 1))
      log "chunk FAILED rc=$RC ($FAIL_COUNT/$MAX_FAILS): $(printf '%s' "$OUT" | tail -3 | tr '\n' ' ')"
      [ "$FAIL_COUNT" -ge "$MAX_FAILS" ] && { log "3 consecutive failures, stopping"; break; }
      sleep 60
    fi
  else
    log "backlog=$BACKLOG < $MIN_BACKLOG_FOR_CHUNK, sleeping ${IDLE_SLEEP_S}s"
    sleep "$IDLE_SLEEP_S"
  fi

  NOW_EPOCH="$(date +%s)"
  if [ $((NOW_EPOCH - LAST_LEDGER_EPOCH)) -ge "$LEDGER_EVERY_S" ]; then
    log "ledger merge start: $LEDGER_SIGNAL"
    LOUT="$(cd "$ROOT" && "$ROOT/.venv/bin/python3.12" "$ROOT/scripts/merge_vm1_ledger_signal.py" \
      "$LEDGER_SIGNAL" --vm-host "$VM1_HOST" --ssh-key "$SSH_KEY" --wait 1800 2>&1)"
    LRC=$?
    if [ "$LRC" -eq 0 ]; then
      log "ledger merge done: $(printf '%s' "$LOUT" | grep "^$LEDGER_SIGNAL:" || printf '%s' "$LOUT" | tail -2 | tr '\n' ' ')"
    else
      log "ledger merge FAILED rc=$LRC: $(printf '%s' "$LOUT" | tail -3 | tr '\n' ' ')"
    fi
    LAST_LEDGER_EPOCH="$NOW_EPOCH"
  fi
done
