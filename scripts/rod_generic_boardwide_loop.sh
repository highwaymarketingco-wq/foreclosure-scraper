#!/bin/sh
# Detached resumable raw['rod'] production loop for the NC ROD families cleared 2026-12-21
# (nc_cott_v4, nc_lookup, nc_tyler) plus nc_cchs_classic restricted to Surry, cleared
# 2026-12-22 per Hermes's probe (docs/reports/2026-12-22_nc_cchs_classic_probe.md; Orange and
# Stanly stay off this driver -- see RESTRICTED_COUNTIES in the CLI itself). Stop: touch
# var/rod_generic_boardwide_loop.stop (or kill $(cat var/rod_generic_boardwide_loop.pid)).
# Expires 2026-12-28.
#
# nc_lookup's VM3 move (rod_generic_boardwide_loop_nclookup_vm3.sh) was tried and rolled
# back 2026-12-22: a dry-run there hung indefinitely 3 times running, while a plain curl from
# VM3 to the same host answered instantly -- the host is reachable, the hang is VM3/driver-
# specific. nc_lookup stays in FAMILIES here, on the Mac, until that is understood.
#
# Runs every family IN SEQUENCE on this one machine -- not the owner's original 3-machine/
# 3-stream ask, by deliberate, explained deviation: VM1 was at 95% disk with 22 other
# processes running when checked 2026-12-21, not a safe target for new work; VM3 is real and
# healthy (docs/HANDOFF.md item 146) but is reserved for the planned nc_lookup migration, not
# a second concurrent stream of this same loop. The owner's own fallback ("if scp deployment
# needs more than the driver and its imports, run that family on the Mac instead, serially")
# applies here, since a real deployment needs the whole repo plus a board copy, not just the
# driver file.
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
EXPIRY=1798502400   # 2026-12-28 00:00 EST approx, same as the lien_priority sweep loop
FAMILIES="nc_cott_v4 nc_lookup nc_tyler nc_cchs_classic"
mkdir -p var "$(dirname "$LOG")"
echo $$ > var/rod_generic_boardwide_loop.pid
trap 'rm -f var/rod_generic_boardwide_loop.pid' EXIT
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
