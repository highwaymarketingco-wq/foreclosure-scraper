#!/usr/bin/env bash
# Self-healing supervisor for scripts/run_comps_sweep.sh (2026-12-17), same pattern as
# supervise_gis_attrs_boardwide.sh / supervise_gaston_rod_batch.sh /
# supervise_incarceration_backfill.sh.
#
# Unlike backfill_gis_attrs_boardwide.py (a one-shot chunk that exits every invocation),
# run_comps_sweep.sh is ALREADY a self-looping driver (400 iterations internally, no
# `|| break` anywhere so a BoardLockBusy exit never kills it) meant to run for many hours
# in one single nohup'd process. It has no mechanism to restart itself if the whole
# process dies (host reboot, OOM kill, etc.), so this supervisor checks aliveness of the
# OUTER wrapper script itself (run_comps_sweep.sh), NOT the individual backfill_comps.py
# invocations inside it -- those cycle in and out every ~15-30s between iterations, and
# an alive-check on backfill_comps.py would relaunch a duplicate overlapping loop every 5
# minutes even while the existing loop is healthy.
set -u
ROOT="${FORECLOSURE_ROOT:-$HOME/foreclosure-scraper}"
cd "$ROOT" || exit 1
LOG="$ROOT/logs/comps_sweep_supervisor.log"
mkdir -p "$ROOT/logs"

alive() {
  local n
  n=$(ps -eo command | grep -F "run_comps_sweep.sh" | grep -v grep | wc -l | tr -d ' ')
  [ "${n:-0}" -gt 0 ]
}

if alive; then
  exit 0
fi

echo "$(date -u +%FT%TZ) starting run_comps_sweep.sh" >> "$LOG"
nohup bash scripts/run_comps_sweep.sh < /dev/null >> "$ROOT/logs/comps_sweep_continuous.log" 2>&1 &
disown
