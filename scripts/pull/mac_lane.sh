#!/bin/bash
# Mac only, one shot: the sources in lanes/m.txt read the Mac board or parcel cache.
set -eu
cd "$(dirname "$0")/../.."
B=data/pull_2026-12
mkdir -p "$B"
[ -f "$B/mac_lane.done" ] && exit 0
slugs=$(grep -vE '^(#|$)' scripts/pull/lanes/m.txt | paste -sd, -)
BOARD_DB=$PWD/board.db NO_BROWSER_NO_SOLVER=1 .venv/bin/python scripts/run_scoped_scrapers.py \
  --slugs "$slugs" --limit 1000000 --save-json "$B/mac_lane.json" --apply
date -u +%FT%TZ > "$B/mac_lane.done"
