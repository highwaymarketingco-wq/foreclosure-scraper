#!/bin/sh
# Detached resumable raw['rod'] production loop for the NC ROD families cleared 2026-12-21
# (nc_cott_v4, nc_tyler) plus nc_cchs_classic restricted to Surry, cleared 2026-12-22 per
# Hermes's probe (docs/reports/2026-12-22_nc_cchs_classic_probe.md; Orange and Stanly stay
# off this driver -- see RESTRICTED_COUNTIES in the CLI itself). Stop: touch
# var/rod_generic_boardwide_loop.stop (or kill $(cat var/rod_generic_boardwide_loop.pid)).
# Expires 2026-12-28.
#
# nc_lookup moved OUT of this FAMILIES list 2026-12-22, onto its own second Mac process
# (rod_generic_boardwide_loop_nclookup.sh), running alongside this one: a VM3 move was tried
# first and rolled back (3 hangs there, host reachable per curl -- see DONE_LEDGER.md same
# date), which exposed the real ask underneath (each family only got a turn once per full
# round here). nc_lookup hits different hosts than these three (zero county overlap per
# ROD_CONFIG) and nc_polite's per-host lock already serializes each host's own traffic
# regardless of process count, so running it as a second Mac loop is safe and gets the same
# concurrency VM3 was meant to provide. See that script's header for the full rationale.
#
# Runs every family IN SEQUENCE on this one machine -- not the owner's original 3-machine/
# 3-stream ask, by deliberate, explained deviation: VM1 was at 95% disk with 22 other
# processes running when checked 2026-12-21, not a safe target for new work; VM3 is real and
# healthy (docs/HANDOFF.md item 146) but the 2026-12-22 migration attempt there was rolled
# back. The owner's own fallback ("if scp deployment needs more than the driver and its
# imports, run that family on the Mac instead, serially") applies here, since a real
# deployment needs the whole repo plus a board copy, not just the driver file.
#
# Each round calls scripts/backfill_rod_generic_boardwide.py --family <f> once per family:
#   exit 0  -- processed a chunk (or nothing eligible this specific pass); move to next family.
#   exit 1  -- REFUSING (paused 24h, checkpointed at 500/5000, or truly nothing eligible left
#              outside benched counties); logged, move to next family without retrying it.
# If an entire round refuses every family, sleep before the next round instead of spinning.
cd "$(dirname "$0")/.." || exit 1
PY=.venv/bin/python
CLI=scripts/backfill_rod_generic_boardwide.py
LOG=logs/rod_generic_boardwide/loop.log
STOP=var/rod_generic_boardwide_loop.stop
PAUSE_APPLY=var/rod_name_only.pause_apply
EXPIRY=1798502400   # 2026-12-28 00:00 EST approx, same as the lien_priority sweep loop
FAMILIES="nc_cott_v4 nc_tyler nc_cchs_classic"
mkdir -p var "$(dirname "$LOG")"
echo $$ > var/rod_generic_boardwide_loop.pid
trap 'rm -f var/rod_generic_boardwide_loop.pid' EXIT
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
