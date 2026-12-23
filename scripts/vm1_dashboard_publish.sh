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
# SOURCE picks what the site is built from. Changing this one line switches it, either way.
#   central = the central (Mac) board's exported part files in $CENTRAL/docs, sent after each
#             export there by scripts/central_board_push.sh (plan: docs/reports/
#             dashboard_from_central_board_plan_2026-12-22.md)
#   vm1_db  = VM1's own board database, as before 2026-12-22
SOURCE=central
CENTRAL=/home/opc/central_board
STALE_H=6   # central copy older than this many hours: WARN here and in SUPERVISOR_ALERTS.log
exec 9>/tmp/vm1_dashboard_publish.lock
flock -n 9 || { echo "$(date -u +%FT%TZ) another run is active, skipping"; exit 75; }
ts() { date -u +%FT%TZ; }
# Keep the live index's pages in use while this run churns memory (2026-12-23): one list
# request every 10 s from now until 3 minutes after this script ends. The one-minute keep-warm
# alone let a 50 s request through at 01:06Z on 12/23 while a whole-board scoring pass was
# reading the board; with a request every 10 s the same load stayed near 1 s in three test
# builds. Anything over 5 s is logged, and the worst time of the run is logged at the end.
PUB=$$
(
  worst=0; worst_at=none; n=0; after=18
  while :; do
    r=$(curl -s -o /dev/null -m 120 -w '%{http_code} %{time_total}' 'http://127.0.0.1:8080/api/listings?limit=25')
    secs=${r#* }; n=$((n+1))
    if awk -v a="$worst" -v b="$secs" 'BEGIN{exit !(b>a)}'; then worst=$secs; worst_at=$(ts); fi
    if [ "${r% *}" != 200 ] || awk -v t="$secs" 'BEGIN{exit !(t>5)}'; then
      echo "$(ts) SLOW during publish: list=[$r]" >> "$DASH/keepwarm.log"
    fi
    if ! kill -0 "$PUB" 2>/dev/null; then after=$((after-1)); [ "$after" -le 0 ] && break; fi
    sleep 10
  done
  echo "$(ts) publish burst: $n requests every 10 s, worst ${worst}s (request ended $worst_at)" >> "$DASH/keepwarm.log"
) 9>&- >/dev/null 2>&1 &
avail_kb=$(awk '/MemAvailable/ {print $2}' /proc/meminfo)
[ "$avail_kb" -gt 14000000 ] || { echo "$(ts) SKIP: only $((avail_kb/1024))MB RAM available"; exit 1; }
# finish an interrupted earlier run: live name is a link to a RAM copy that still exists
rm -f "$RAM.new" /dev/shm/dashboard_board.ram.building.db "$DASH/dashboard_board.disk.db"
PY="$ROOT/.venv/bin/python3.12"
src_note="source=$SOURCE"
if [ "$SOURCE" = central ]; then
  [ -f "$CENTRAL/docs/board.manifest.json" ] || { echo "$(ts) FAIL: SOURCE=central but $CENTRAL/docs has no manifest; set SOURCE=vm1_db to go back"; exit 1; }
  [ -e "$CENTRAL/src" ] || ln -s "$ROOT/src" "$CENTRAL/src"   # the builder imports the reader from <root>/src
  # shared hold: scripts/vm1_central_board_accept.py takes this lock exclusively to swap a new
  # copy in, so the build never reads half of one copy and half of the next
  exec 8>>"$CENTRAL/.lock"
  flock -s -w 900 8 || { echo "$(ts) FAIL: central copy was being swapped for 15 minutes"; exit 1; }
  out=$(env -u BOARD_DB BOARD_DB_NO_MARKER=1 nice -n 19 "$PY" "$DASH/build_dashboard_index.py" "$CENTRAL" "$RAM.new") || { echo "$(ts) FAIL: build: $out"; rm -f "$RAM.new"; exit 1; }
  want=$("$PY" -c 'import json,sys; print(json.load(open(sys.argv[1]))["count"])' "$CENTRAL/docs/board.manifest.json" 2>/dev/null)
  copy_at=$("$PY" -c 'import json,sys; print(json.load(open(sys.argv[1]))["written_at"][:19]+"Z")' "$CENTRAL/docs/board.manifest.json" 2>/dev/null)
  flock -u 8
  age_h=$(( ( $(date -u +%s) - $(date -u -d "$copy_at" +%s 2>/dev/null || echo 0) ) / 3600 ))
  src_note="source=central central_export=$copy_at age_h=$age_h"
  if [ "$age_h" -ge "$STALE_H" ]; then
    echo "$(ts) WARN: the central board copy is ${age_h}h old (exported $copy_at); the site is that far behind. Is the central host asleep?"
    echo "$(ts) vm1_dashboard_publish: central board copy is ${age_h}h old (exported $copy_at)" >> "$ROOT/logs/SUPERVISOR_ALERTS.log"
  fi
else
  out=$(nice -n 19 "$PY" "$DASH/build_dashboard_index.py" "$ROOT" "$RAM.new") || { echo "$(ts) FAIL: build: $out"; rm -f "$RAM.new"; exit 1; }
  want=$("$PY" -c 'import sqlite3,sys; print(sqlite3.connect("file:"+sys.argv[1]+"?mode=ro",uri=True).execute("select count(*) from listings").fetchone()[0])' "$BOARD_DB" 2>/dev/null)
fi
read_rows=$(printf '%s' "$out" | tail -1 | "$PY" -c 'import sys,json; print(json.loads(sys.stdin.read()).get("rows"))' 2>/dev/null)
rows=$("$PY" -c 'import sqlite3,sys; print(sqlite3.connect("file:"+sys.argv[1]+"?mode=ro",uri=True).execute("select count(*) from listings").fetchone()[0])' "$RAM.new" 2>/dev/null)
# the build must have read every board row (vm1_db: writers only patch, so the count is stable;
# central: the manifest's row total) and kept a real index
[ -n "$read_rows" ] && [ "$read_rows" = "$want" ] && [ "${rows:-0}" -gt 100000 ] || { echo "$(ts) FAIL: build read '$read_rows' rows, $SOURCE has '$want', index has '$rows'"; rm -f "$RAM.new"; exit 1; }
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
# Copy without going through the page cache (2026-12-23), so 10 GB of new file does not compete
# with the live index for memory; the warm step below then reads in only the part the site uses.
# Falls back to a plain copy if the direct write is refused.
{ dd if="$RAM" of="$DASH/dashboard_board.disk.db" bs=16M oflag=direct status=none \
    && [ "$(stat -c %s "$DASH/dashboard_board.disk.db")" = "$(stat -c %s "$RAM")" ]; } \
  || cp "$RAM" "$DASH/dashboard_board.disk.db" || { echo "$(ts) FAIL: copy back; dashboard stays served from RAM"; rm -f "$DASH/dashboard_board.disk.db"; exit 1; }
# Warm the disk copy BEFORE it goes live (2026-12-22). The list query with no lens walks the
# whole table: 0.9s with the file in memory, 139s without, and Caddy gives up at 25s, so the
# first visitor after each swap got a 504. The RAM copy keeps serving while this runs. Memory
# held for a file follows the file through the rename. A failed warm is logged, not fatal.
cached_before=$(fincore -n -o RES "$DASH/dashboard_board.disk.db" 2>/dev/null | tr -d ' ')
warm=$("$PY" "$ROOT/scripts/vm1_dashboard_warm.py" "$DASH/dashboard_board.disk.db" 2>&1 | tail -1)
cached_after=$(fincore -n -o RES "$DASH/dashboard_board.disk.db" 2>/dev/null | tr -d ' ')
mv -Tf "$DASH/dashboard_board.disk.db" "$LIVE" && rm -f "$RAM" || { echo "$(ts) FAIL: copy back; dashboard stays served from RAM"; exit 1; }
# timed check through the real API, the same request an outside monitor sends
first=$(curl -s -o /dev/null -m 60 -w '%{http_code} %{time_total}s' 'http://127.0.0.1:8080/api/listings?limit=25' 2>/dev/null)
echo "$(ts) OK $src_note board_rows=$read_rows index_rows=$rows free_after=$(df -h --output=avail "$DASH" | tail -1) cached_before_warm=$cached_before cached_after_warm=$cached_after first_request_after_swap=[$first] warm=$warm"
