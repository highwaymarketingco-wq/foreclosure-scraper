#!/bin/bash
# VM3: bedrooms and bathrooms from county assessor cards (scripts/backfill_assessor_card_beds.py).
#
# WHY (2026-12-22). The card readers only ran inside the full pipeline, which has not finished
# since October. A 200-row sample on this machine found bedrooms and bathrooms for 48 rows, all
# in four counties: Rutherford 22 of 33, Cleveland 14 of 34, Alamance 9 of 32, Lincoln 3 of 34.
# Gaston (0 of 54: the reader finds no card for these parcel ids) and Florence (0 of 53: the
# county site did not answer from this machine or the Mac) are left out until that is fixed;
# add them back with CARD_BEDS_COUNTIES.
#
# WHAT IT WRITES. The board database here (bedrooms, bathrooms, year built, living area where
# the row lacks them, and raw.assessor_card_check on every looked-up row), with the board lock
# held only around each 100-row save. Every save is also written to patch_export for the Mac.
# Stop: touch var/stop_assessor_card_beds   Log: logs/vm3_assessor_card_beds_loop.log
set -u
ROOT="${ROOT:-/home/opc/foreclosure-scraper}"
cd "$ROOT" || exit 1
export BOARD_DB="${BOARD_DB:-/home/opc/board.db}"
export PATCH_EXPORT_DIR="${PATCH_EXPORT_DIR:-$ROOT/patch_export}"
PY="$ROOT/.venv/bin/python3.12"
LOG="$ROOT/logs/vm3_assessor_card_beds_loop.log"
STOP="$ROOT/var/stop_assessor_card_beds"
COUNTIES="${CARD_BEDS_COUNTIES:-Alamance,Cleveland,Lincoln,Rutherford}"
ROWS="${CARD_BEDS_ROWS:-800}"
mkdir -p "$ROOT/logs" "$ROOT/var"
exec 9>/tmp/vm3_assessor_card_beds_loop.lock
flock -n 9 || { echo "$(date -u +%FT%TZ) another copy is running" >> "$LOG"; exit 75; }
while true; do
  [ -f "$STOP" ] && { echo "$(date -u +%FT%TZ) stop file present, exiting" >> "$LOG"; exit 0; }
  out="$("$PY" scripts/backfill_assessor_card_beds.py --counties "$COUNTIES" --max-rows "$ROWS" --allow-large 2>&1 \
        | grep -a "^selection:\|^result:\|^resting\|^REFUSING\|save skipped\|Traceback\|Error" | cut -c1-700)"
  echo "$(date -u +%FT%TZ) $out" >> "$LOG"
  case "$out" in
    *resting*|*"this run: 0"*) sleep 3600 ;;      # nothing to look up: check again in an hour
    *result:*) sleep 60 ;;
    *) sleep 900 ;;                               # refused or failed: do not spin
  esac
done
