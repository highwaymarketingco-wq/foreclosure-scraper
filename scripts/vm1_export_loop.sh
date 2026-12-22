#!/bin/bash
# VM1: export the board database to docs/ every 4 hours, verify it, then prune patch exports the
# Mac sync has already consumed. Standalone loop (no cron entry). Runs until 2026-12-28.
#
#   start:  nohup setsid bash scripts/vm1_export_loop.sh >/dev/null 2>&1 &
#   stop:   touch logs/STOP_vm1_export_loop      (checked every minute; never interrupts an export)
#   log:    logs/vm1_export_loop.log     pid: logs/vm1_export_loop.pid
#
# DISK. An export writes a new plain listings.json (~7.7GB) and listings_detail.json next to
# the old ones before renaming, so it needs about 9GB spare for ten minutes. When that would
# leave under 5GB free, the loop first removes its own stale plain copies of those two files
# (the database holds the same rows and the parts stay), so the export only needs about 1.5GB
# beyond what it frees. If even that leaves under 5GB, the cycle is skipped and logged.
# Writers wait on the board lock while an export runs (about ten minutes).
set -u
ROOT=/home/opc/foreclosure-scraper-db
export BOARD_DB=/home/opc/board.db BOARD_BACKUP_KEEP=0 BOARD_PATCH_ALLOW_LARGE=1
PY="$ROOT/.venv/bin/python3.12"
LOG="$ROOT/logs/vm1_export_loop.log"; PIDF="$ROOT/logs/vm1_export_loop.pid"
STOP="$ROOT/logs/STOP_vm1_export_loop"; ALERTS="$ROOT/logs/SUPERVISOR_ALERTS.log"
EVERY_S=$((4*3600)); FLOOR_KB=$((5*1024*1024)); EXPIRES=$(date -u -d 2026-12-28 +%s)
cd "$ROOT" || exit 1
log() { echo "$(date -u +%FT%TZ) $*" >> "$LOG"; }
if [ -f "$PIDF" ] && kill -0 "$(cat "$PIDF")" 2>/dev/null; then log "already running as $(cat "$PIDF"), exiting"; exit 0; fi
echo $$ > "$PIDF"; trap 'rm -f "$PIDF"' EXIT
log "started pid $$"
free_kb() { df -k --output=avail "$ROOT" | tail -1 | tr -d ' '; }
fsize_kb() { [ -f "$1" ] && echo $(( $(stat -c %s "$1") / 1024 )) || echo 0; }

cycle() {
  local plain_kb free peak lean=0
  plain_kb=$(( $(fsize_kb docs/listings.json) + $(fsize_kb docs/listings_detail.json) ))
  free=$(free_kb); peak=$(( plain_kb + 1500000 ))
  if [ $(( free - peak )) -lt "$FLOOR_KB" ]; then
    if [ $(( free - 1500000 )) -lt "$FLOOR_KB" ]; then
      log "SKIP export: $((free/1024))MB free, would leave under 5GB even without the old plain files"; return 0
    fi
    lean=1
  fi
  # the lock is taken first; the plain files are only removed once we hold it
  sh scripts/with_board_lock.sh board_db_publish --wait 1800 -- sh -c '
    if [ "$1" = 1 ]; then rm -f docs/listings.json docs/listings_detail.json; fi
    exec "$2" scripts/board_db.py export --if-stale 0' x "$lean" "$PY" >> "$LOG" 2>&1
  local rc=$?
  if [ $rc -ne 0 ]; then log "FAIL export rc=$rc (lean=$lean)"; echo "$(date -u +%FT%TZ) vm1_export_loop: export failed rc=$rc" >> "$ALERTS"; return 1; fi
  local v; v=$(BOARD_DB= "$PY" scripts/board_manifest.py --verify 2>&1 | tail -1)
  if echo "$v" | grep -q '"ok": true'; then log "OK export (lean=$lean) verify: $v free=$(( $(free_kb)/1024 ))MB"
  else log "FAIL verify: $v"; echo "$(date -u +%FT%TZ) vm1_export_loop: manifest verify failed after export: $v" >> "$ALERTS"; return 1; fi
  log "prune $(bash scripts/vm1_prune_synced_exports.sh --apply 2>&1 | tail -1)"
  # Light WAL checkpoint piggybacked on this cycle (2026-12-22, same fix as the Mac's
  # unattended_board_db_export.sh) -- VM1 is the tightest on disk of the three hosts (7.9GB
  # free measured), so weekly-only checkpointing is the worst fit here of anywhere in the
  # fleet. --skip-vacuum, short wait, exits 0 either way.
  "$PY" scripts/board_db_maintenance.py --apply --skip-vacuum --wait 60 >> "$LOG" 2>&1
}

while :; do
  [ -f "$STOP" ] && { log "stop file found, exiting"; exit 0; }
  [ "$(date -u +%s)" -ge "$EXPIRES" ] && { log "expired 2026-12-28, exiting"; exit 0; }
  cycle
  t=0; while [ $t -lt $EVERY_S ]; do [ -f "$STOP" ] && { log "stop file found, exiting"; exit 0; }; sleep 60; t=$((t+60)); done
done
