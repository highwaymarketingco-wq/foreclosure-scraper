#!/bin/bash
# Memory alert only: logs when Claude/Python processes pass 17GB together, or one passes 10GB.
# Never kills anything. Log: logs/loop_memwatch.log. Started by scripts/loop_launcher.sh.
set -u
cd "$(dirname "$0")/.." || exit 1
mkdir -p var/loop_launcher logs
PIDFILE=var/loop_launcher/loop_memwatch.pid
STOP=var/loop_launcher/loop_memwatch.stop
LOG=logs/loop_memwatch.log
echo $$ > "$PIDFILE"; trap 'rm -f "$PIDFILE"' EXIT
while [ ! -f "$STOP" ]; do
  out=$(ps -axo rss=,pid=,command= | awk '/[Cc]laude|[Pp]ython|pytest/{t+=$1; if($1>10485760) b=b" pid="$2" "int($1/1048576)"GB"} END{if(t>17825792) printf "TOTAL %dGB ", t/1048576; if(b!="") print "BIG" b}')
  if [ -n "$out" ]; then
    { echo "$(date '+%F %T') $out"
      # pid, size and program name only: full command lines can carry arguments we should not log
      ps -axo rss=,pid=,comm= | sort -rn | head -6; } >> "$LOG"
    sleep 900
  else
    sleep 15
  fi
done
