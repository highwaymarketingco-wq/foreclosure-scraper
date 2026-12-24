#!/bin/sh
# Detached resumable multi-county ROD lien_priority sweep loop.
# Stop: touch var/rod_sweep_loop.stop   (or kill $(cat var/rod_sweep_loop.pid)). Expires 2026-12-28.
#
# Calls scripts/backfill_rod_lien_priority_sweep.py with no county flag each iteration: it
# re-scans the whole board, picks the single highest-eligible-remaining county, processes it,
# and takes the board lock only around that county's save (see that script's own docstring).
# One county per invocation, so a killed loop loses at most one in-flight county -- nothing
# else needs to be remembered between iterations.
cd "$(dirname "$0")/.." || exit 1
PY=.venv/bin/python
CLI=scripts/backfill_rod_lien_priority_sweep.py
LOG=logs/rod_lien_priority_sweep/loop.log
STOP=var/rod_sweep_loop.stop
PAUSE_APPLY=var/rod_name_only.pause_apply
EXPIRY=1798502400   # 2026-12-28 00:00 EST approx
mkdir -p var logs/rod_lien_priority_sweep
echo $$ > var/rod_sweep_loop.pid
trap 'rm -f var/rod_sweep_loop.pid' EXIT
echo "$(date) loop start pid $$" >> $LOG
while :; do
  [ -e "$STOP" ] && { echo "$(date) stop file" >> $LOG; break; }
  [ "$(date +%s)" -ge "$EXPIRY" ] && { echo "$(date) expired" >> $LOG; break; }
  DRYRUN=""
  [ -e "$PAUSE_APPLY" ] && DRYRUN="--dry-run"
  $PY $CLI --allow-large $DRYRUN >> $LOG 2>&1
  rc=$?
  [ $rc -eq 3 ] && { echo "$(date) nothing left to do" >> $LOG; break; }
  # While apply is paused a pass can only repeat itself: nothing is written, so the same
  # rows are selected again (Mac, 2026-12-24: the same 53 rows about 300 passes, a 90-second
  # board scan each). One dry pass is enough to show what is waiting; exit until the pause
  # file is removed and the loop is restarted by hand.
  [ -n "$DRYRUN" ] && { echo "$(date) apply is paused ($PAUSE_APPLY): one dry pass done, exiting" >> $LOG; break; }
  [ $rc -ne 0 ] && { echo "$(date) exit $rc, pausing" >> $LOG; sleep 120; }
done
