#!/bin/sh
# Detached resumable raw['rod'] production loop for nc_lookup ONLY, on VM3
# (opc@137.131.50.151) -- moved here 2026-12-22 after its 500-lookup hand-check passed on the
# Mac (lookups_done=540 at the time of the move; VM3's own wall-state file is seeded to start
# counting from there, not from 0, so the hand-check/hard-stop progression continues
# seamlessly; see docs/HANDOFF.md item 146).
#
# Deliberately a SEPARATE file from rod_generic_boardwide_loop.sh, not a VM3-specific edit of
# that shared one: VM3 runs several other continuous backfill loops of its own (qpaybill,
# tax_aging, jail_rosters, etc.), all writing to the SAME local board via the same
# board_lock() one-writer-at-a-time rule this repo's CLAUDE.md requires -- this loop just adds
# one more well-behaved writer to that existing rotation, nothing VM3-specific to coordinate.
#
# PATCH_EXPORT_DIR must be set in the environment before this script runs, so every write this
# loop makes also lands a small JSON patch file there for scripts/sync_vm_patch_exports.py (run
# from the Mac with --vm-host opc@137.131.50.151) to pull back onto the Mac's own board -- see
# that script's own docstring for why a patch replay, not a git merge, is the safe path here.
#
# Stop: touch var/rod_generic_boardwide_loop_nclookup.stop
#   (or kill $(cat var/rod_generic_boardwide_loop_nclookup.pid)). Expires 2026-12-28.
cd "$(dirname "$0")/.." || exit 1
PY=.venv/bin/python
CLI=scripts/backfill_rod_generic_boardwide.py
LOG=logs/rod_generic_boardwide_nclookup/loop.log
STOP=var/rod_generic_boardwide_loop_nclookup.stop
EXPIRY=1798502400   # 2026-12-28 00:00 EST approx, same as the Mac's own loops
FAMILIES="nc_lookup"
mkdir -p var "$(dirname "$LOG")"
echo $$ > var/rod_generic_boardwide_loop_nclookup.pid
trap 'rm -f var/rod_generic_boardwide_loop_nclookup.pid' EXIT
echo "$(date) loop start pid $$" >> "$LOG"
while :; do
  [ -e "$STOP" ] && { echo "$(date) stop file" >> "$LOG"; break; }
  [ "$(date +%s)" -ge "$EXPIRY" ] && { echo "$(date) expired" >> "$LOG"; break; }
  any_ok=0
  for f in $FAMILIES; do
    [ -e "$STOP" ] && break
    echo "$(date) --- $f ---" >> "$LOG"
    $PY $CLI --family "$f" --allow-large >> "$LOG" 2>&1
    rc=$?
    if [ $rc -eq 0 ]; then
      any_ok=1
    else
      echo "$(date) $f refused (exit $rc)" >> "$LOG"
    fi
  done
  [ -e "$STOP" ] && { echo "$(date) stop file" >> "$LOG"; break; }
  [ $any_ok -eq 0 ] && { echo "$(date) every family refused this round, pausing" >> "$LOG"; sleep 300; }
done
