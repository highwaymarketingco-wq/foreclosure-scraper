#!/bin/sh
# Detached resumable raw['rod'] production loop for nc_lookup ONLY, on the Mac, running
# ALONGSIDE rod_generic_boardwide_loop.sh (nc_cott_v4/nc_tyler/nc_cchs_classic) as a second,
# independent process -- added 2026-12-22 after a VM3 migration attempt hung 3x there and was
# ruled out as a dead end (see DONE_LEDGER.md same date). The real reason the owner wanted
# nc_lookup off the single-stream rotation was never VM3 itself: the four families share one
# process today, so each one only gets a turn once every full round. nc_lookup hits entirely
# different hosts than the other three (ROD_CONFIG-confirmed zero county overlap), and
# nc_polite's per-host lock plus pace() already serialize traffic to ONE stream per host no
# matter how many processes call it -- so running nc_lookup as its own second Mac process gets
# the same concurrency gain VM3 was meant to provide, without a second machine, a stale-board
# risk, or the unexplained VM3-specific slowdown.
#
# Shares everything with the main loop that matters for safety: the SAME wall-state file
# (scripts/backfill_rod_generic_boardwide.py's STATE_PATH is a fixed repo-relative path, not
# per-process), so lookups_done/checkpoint/benched-county tracking for nc_lookup is correct
# regardless of which loop processes its chunks; and the SAME board, through the CLI's own
# board_lock() acquisition (one writer at a time, already safe for N concurrent processes).
# Each family is owned by exactly one loop (this one owns only nc_lookup; the main loop's
# FAMILIES no longer includes it) so they never double up on the same county.
#
# Stop: touch var/rod_generic_boardwide_loop_nclookup.stop
#   (or kill $(cat var/rod_generic_boardwide_loop_nclookup.pid)). Expires 2026-12-28.
cd "$(dirname "$0")/.." || exit 1
PY=.venv/bin/python
CLI=scripts/backfill_rod_generic_boardwide.py
LOG=logs/rod_generic_boardwide_nclookup/loop.log
STOP=var/rod_generic_boardwide_loop_nclookup.stop
PAUSE_APPLY=var/rod_name_only.pause_apply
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
  n_fam=0
  n_checkpoint=0
  for f in $FAMILIES; do
    n_fam=$((n_fam + 1))
    [ -e "$STOP" ] && break
    echo "$(date) --- $f ---" >> "$LOG"
    DRYRUN=""
    [ -e "$PAUSE_APPLY" ] && DRYRUN="--dry-run"
    $PY $CLI --family "$f" --allow-large $DRYRUN >> "$LOG" 2>&1
    rc=$?
    if [ $rc -eq 0 ]; then
      any_ok=1
    else
      # the CLI's own last line says why; count the checkpoint refusals of THIS round only
      tail -n 1 "$LOG" | grep -q "hit checkpoint" && n_checkpoint=$((n_checkpoint + 1))
      echo "$(date) $f refused (exit $rc)" >> "$LOG"
    fi
  done
  [ -e "$STOP" ] && { echo "$(date) stop file" >> "$LOG"; break; }
  # Every family refused. A family that is benched or cooling down clears by itself, so the
  # loop waits; only when EVERY family is stopped at a lookup checkpoint does it exit:
  # that asks for a hand-check (--clear-checkpoint, run by whoever did the check). A checkpoint
  # never clears by waiting, so asking again every 5 minutes only repeats the refusal (Mac,
  # 2026-12-24: both loops refused at stop_5000 around the clock). Exit; restart the loop by
  # hand once the checkpoint is cleared.
  if [ $any_ok -eq 0 ]; then
    if [ "$n_fam" -gt 0 ] && [ "$n_checkpoint" -eq "$n_fam" ]; then
      echo "$(date) every family is stopped at a checkpoint waiting for review, exiting" >> "$LOG"
      break
    fi
    echo "$(date) every family refused this round, pausing" >> "$LOG"; sleep 300
  fi
done
