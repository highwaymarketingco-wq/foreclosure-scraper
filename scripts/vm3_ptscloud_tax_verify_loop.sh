#!/usr/bin/env bash
# VM3: tax checks for the cloud PTS bill search (verifier tax_lien_ptscloud) and nothing else.
#
# One machine per source (2026-12-24): VM1 is excluded from this verifier by its own
# var/verify_ownership.json ({"not": ["tax_lien_ptscloud"]}); this loop takes it with --verifier.
# Start it only after VM1's selection line shows that exclusion. The Mac does not sweep the tax
# signal; if that changes it needs its own "not" file first.
#
# REST RULE: if the source starts refusing this machine the sweep rests it here
# (var/verify_resting.json) and this loop keeps cycling with nothing to select. It is NOT moved
# to another machine and VM1's file is not changed to "give it back" (owner decision 12/23).
#
# Shares logs/.verification_sweep.lock with vm3_tax_lien_verify_loop.sh, so the two alternate
# and the source sees one caller at a time. Rounds are short and this loop yields: the re-check
# loop retries in 60 s without consuming keys and gets the lock within one round.
# Stop: touch var/STOP_ptscloud_verify
set -u
cd "$(dirname "$0")/.." || exit 1
PY=.venv/bin/python3.12; [ -x "$PY" ] || PY=.venv/bin/python
LOG=logs/vm3_ptscloud_tax_verify_loop.log; OUT=logs/vm3_ptscloud_tax_verify_last.out
STOP=var/STOP_ptscloud_verify
mkdir -p logs var
exec 8>/tmp/vm3_ptscloud_tax_verify_loop.lock
flock -n 8 || { echo "$(date -u +%FT%TZ) another copy is running" >> "$LOG"; exit 75; }
export BOARD_DB="${BOARD_DB:-/home/opc/board.db}" PYTHONPATH=src HANDOFF_PUSH=0
echo "$(date -u +%FT%TZ) start (pid $$)" >> "$LOG"
while [ ! -f "$STOP" ]; do
  "$PY" scripts/verification_sweep.py --signal tax_lien --verifier tax_lien_ptscloud \
      --max-rows 500 --budget-s 1500 > "$OUT" 2>&1
  rc=$?
  sel=$(grep -a "^tax_lien: {" "$OUT" | head -1 | grep -ao "'not_owned_here': [0-9]*\|'resting_source': [0-9]*\|'due_new': [0-9]*\|this run [0-9]* rows" | tr '\n' ' ')
  res=$(grep -a "^tax_lien: this run" "$OUT" | tail -1 | cut -c1-200)
  rest=$(grep -a "^resting" "$OUT" | tail -1 | cut -c1-160)
  echo "$(date -u +%FT%TZ) rc=$rc | $sel| $res | ${rest:-not resting}" >> "$LOG"
  # A round that found almost nothing due would only rescan the board for the same few rows.
  n=$(grep -ao "this run [0-9]* rows" "$OUT" | head -1 | awk '{print $3}')
  pause=120; [ -n "$n" ] && [ "$n" -lt 20 ] && pause=3600
  s=0; while [ "$s" -lt "$pause" ] && [ ! -f "$STOP" ]; do sleep 10; s=$((s + 10)); done
done
echo "$(date -u +%FT%TZ) stop file present, exiting" >> "$LOG"
