#!/usr/bin/env bash
# Self-healing supervisor for scripts/backfill_gis_attrs_boardwide.py (2026-12-17), same
# pattern as supervise_gaston_rod_batch.sh / supervise_incarceration_backfill.sh.
# enrich_gis_attrs() -- wired into main.py's regular run since forever -- was found at
# 0.00% boardwide on this machine's board (961,832 rows, all counties, including ones
# already closed for this signal on other machines -- a real board-data divergence
# between machines, not a regression). A single --max-rows 3000 batch is a SINGLE chunk
# per invocation that exits when done (~5-10 min including the live-query tail for
# cache-miss rows); nothing relaunches it on its own. This script notices it died and
# starts the next chunk, cron-driven every 5 minutes, so it grinds through the backlog
# unattended instead of needing a human to re-invoke it each time.
#
# Safe to leave running once the backlog hits 0: each relaunch becomes a quick no-op
# (--max-rows caps at whatever's left, which becomes 0) -- cheap enough not to bother
# detecting "done" and stopping, same convention as the incarceration supervisor.
set -u
ROOT="${FORECLOSURE_ROOT:-$HOME/foreclosure-scraper}"
cd "$ROOT" || exit 1
PY="$ROOT/.venv/bin/python3"
LOG="$ROOT/logs/gis_attrs_boardwide_supervisor.log"
mkdir -p "$ROOT/logs"

alive() {
  local n
  n=$(ps -eo command | grep -F "backfill_gis_attrs_boardwide.py" | grep -v grep | wc -l | tr -d ' ')
  [ "${n:-0}" -gt 0 ]
}

if alive; then
  exit 0
fi

echo "$(date -u +%FT%TZ) starting gis_attrs_boardwide batch" >> "$LOG"
BOARD_PATCH_ALLOW_LARGE=1 nohup "$PY" scripts/backfill_gis_attrs_boardwide.py --allow-large --max-rows 3000 \
  >> "$ROOT/logs/gis_attrs_boardwide_continuous.log" 2>&1 &
disown
