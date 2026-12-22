#!/bin/bash
# VM1 dashboard refresh from the board database (BOARD_DB), built for a nearly full disk.
# The stock job writes a ~8GB temp copy next to the live index; VM1 has no room for that.
# This builds the index in RAM disk, points the live name at it (atomic rename, frees the old
# file), copies it to disk, then renames the disk copy over the link (atomic again).
# The dashboard API opens the file per request, so it never sees a missing index.
set -u
ROOT=/home/opc/foreclosure-scraper-db
DASH=/home/opc/dashboard
LIVE=$DASH/dashboard_board.db
RAM=/dev/shm/dashboard_board.ram.db
export BOARD_DB=/home/opc/board.db
exec 9>/tmp/vm1_dashboard_publish.lock
flock -n 9 || { echo "$(date -u +%FT%TZ) another run is active, skipping"; exit 75; }
ts() { date -u +%FT%TZ; }
avail_kb=$(awk '/MemAvailable/ {print $2}' /proc/meminfo)
[ "$avail_kb" -gt 14000000 ] || { echo "$(ts) SKIP: only $((avail_kb/1024))MB RAM available"; exit 1; }
# finish an interrupted earlier run: live name is a link to a RAM copy that still exists
rm -f "$RAM.new" /dev/shm/dashboard_board.ram.building.db "$DASH/dashboard_board.disk.db"
PY="$ROOT/.venv/bin/python3.12"
out=$(nice -n 19 "$PY" "$DASH/build_dashboard_index.py" "$ROOT" "$RAM.new") || { echo "$(ts) FAIL: build: $out"; rm -f "$RAM.new"; exit 1; }
read_rows=$(printf '%s' "$out" | tail -1 | "$PY" -c 'import sys,json; print(json.loads(sys.stdin.read()).get("rows"))' 2>/dev/null)
want=$("$PY" -c 'import sqlite3,sys; print(sqlite3.connect("file:"+sys.argv[1]+"?mode=ro",uri=True).execute("select count(*) from listings").fetchone()[0])' "$BOARD_DB" 2>/dev/null)
rows=$("$PY" -c 'import sqlite3,sys; print(sqlite3.connect("file:"+sys.argv[1]+"?mode=ro",uri=True).execute("select count(*) from listings").fetchone()[0])' "$RAM.new" 2>/dev/null)
# the build must have read every board row (writers only patch, so the count is stable) and kept a real index
[ -n "$read_rows" ] && [ "$read_rows" = "$want" ] && [ "${rows:-0}" -gt 100000 ] || { echo "$(ts) FAIL: build read '$read_rows' rows, database has '$want', index has '$rows'"; rm -f "$RAM.new"; exit 1; }
mv -f "$RAM.new" "$RAM"
ln -sfn "$RAM" "$DASH/.dashboard_board.link" && mv -Tf "$DASH/.dashboard_board.link" "$LIVE" || { echo "$(ts) FAIL: link swap"; exit 1; }
need_kb=$(( $(stat -c %s "$RAM") / 1024 + 1500000 ))
# XFS gives the replaced index's space back a few seconds after the rename, not at once. On
# 2026-12-21 22:05 the check ran too early, saw 9GB free and left the index in RAM for an hour.
sync
for _i in 1 2 3 4 5 6 7 8 9 10 11 12; do
  free_kb=$(df -k --output=avail "$DASH" | tail -1)
  [ "$free_kb" -ge "$need_kb" ] && break
  sleep 5
done
if [ "$free_kb" -lt "$need_kb" ]; then echo "$(ts) WARN: disk too full to copy back ($((free_kb/1024))MB free); dashboard stays served from RAM"; exit 1; fi
cp "$RAM" "$DASH/dashboard_board.disk.db" && mv -Tf "$DASH/dashboard_board.disk.db" "$LIVE" && rm -f "$RAM" || { echo "$(ts) FAIL: copy back; dashboard stays served from RAM"; exit 1; }
echo "$(ts) OK board_rows=$read_rows index_rows=$rows free_after=$(df -h --output=avail "$DASH" | tail -1)"
