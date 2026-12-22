#!/usr/bin/bash
# Keeps the dashboard index in memory between the hourly swaps (VM1, cron every minute).
#
# The unfiltered list query scans the whole listings table: under a second when the
# index file is in the page cache, over two minutes when it is not, and the proxy
# gives up at 25 s. The hourly publish warms the file before the swap, but busy
# lanes can push those pages out afterwards. Each run asks the local API for the
# same pages the site asks for, which keeps them in use, and logs any request that
# takes longer than SLOW_S. After a slow or failed request it runs the full warm
# pass against the live file so the next visitor does not pay for it.
set -u
DASH=/home/opc/dashboard
ROOT=/home/opc/foreclosure-scraper-db
PY="$ROOT/.venv/bin/python3.12"
LIVE=$DASH/dashboard_board.db
LOG=$DASH/keepwarm.log
ALERTS=$ROOT/logs/SUPERVISOR_ALERTS.log
API=http://127.0.0.1:8080
SLOW_S=5

exec 9>/tmp/dashboard_keepwarm.lock
flock -n 9 || exit 0          # previous run still going (a cold read can take minutes)

ts() { date -u +%Y-%m-%dT%H:%M:%SZ; }
cached() { fincore -n -o RES "$LIVE" 2>/dev/null | tr -d ' '; }
ask() { curl -s -o /dev/null -m 300 -w '%{http_code} %{time_total}' "$API$1"; }

slow=0
report=""
for path in '/api/listings?limit=25' '/api/stats' '/api/map_points?lens=dpa' '/api/map_points?lens=foreclosure'; do
  out=$(ask "$path")
  code=${out% *}
  secs=${out#* }
  report="$report $path=[$out]"
  if [ "$code" != 200 ] || awk -v t="$secs" -v s="$SLOW_S" 'BEGIN{exit !(t>s)}'; then
    slow=1
  fi
done

if [ "$slow" = 1 ]; then
  before=$(cached)
  line="$(ts) SLOW over ${SLOW_S}s or failed:$report cached=$before load=$(cut -d' ' -f1-3 /proc/loadavg)"
  echo "$line" >> "$LOG"
  echo "$(ts) dashboard_keepwarm $line" >> "$ALERTS"
  warm=$("$PY" "$ROOT/scripts/vm1_dashboard_warm.py" "$LIVE" 2>&1 | tail -1)
  echo "$(ts) REWARM cached_before=$before cached_after=$(cached) recheck=[$(ask '/api/listings?limit=25')] warm=$warm" >> "$LOG"
elif [ "$(date -u +%M)" = 30 ]; then
  echo "$(ts) ok$report cached=$(cached) load=$(cut -d' ' -f1-3 /proc/loadavg)" >> "$LOG"   # one line an hour
fi
