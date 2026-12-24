#!/bin/bash
# Start the allow-listed background loops that are not already running. Run by a LaunchAgent at
# login and every 10 minutes, so the loops come back after a reboot. Never stops anything.
#   bash scripts/loop_launcher.sh [--dry-run]
# Keep one loop off:  touch var/loop_launcher/<script name without .sh>.stop
# Keep all off:       touch var/loop_launcher/ALL.stop
# LOOP_ALLOWLIST overrides the list file (for testing).
set -u
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT" || exit 1
DRY=0; [ "${1:-}" = "--dry-run" ] && DRY=1
LIST="${LOOP_ALLOWLIST:-scripts/loop_allowlist.txt}"
STATE=var/loop_launcher
LOG=logs/loop_launcher.log
mkdir -p "$STATE" logs

# launchd gives almost no environment. Without BOARD_DB a writer would write docs/ directly.
export BOARD_DB="${BOARD_DB:-$ROOT/board.db}"
export PATH="$HOME/.local/bin:/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin"

say() {
  if [ "$DRY" -eq 1 ]; then echo "dry-run: $*"; else echo "$(date -u +%FT%TZ) $*" >> "$LOG"; fi
}

# pids of "bash <script>" (relative or absolute path). Not the caffeinate parent/child.
pids_of() {
  ps -axww -o pid=,command= | awk -v rel="$1" -v abs="$ROOT/$1" \
    '($2=="bash" || $2=="/bin/bash") && NF==3 && ($3==rel || $3==abs) {printf "%s ", $1}'
}

[ -f "$STATE/ALL.stop" ] && { say "ALL.stop present, nothing started"; exit 0; }
[ -f "$BOARD_DB" ] || { say "BOARD_DB $BOARD_DB missing, nothing started"; exit 1; }

# One launcher at a time: a second one could take a just-started loop's pid file for a stale one.
if [ "$DRY" -eq 0 ]; then
  LOCK="$STATE/launcher.lock"
  [ -n "$(find "$LOCK" -maxdepth 0 -mmin +5 2>/dev/null)" ] && rmdir "$LOCK" 2>/dev/null
  mkdir "$LOCK" 2>/dev/null || { say "another launcher is running, nothing started"; exit 0; }
  trap 'sleep 1; rmdir "$LOCK" 2>/dev/null' EXIT   # sleep: let new loops show up in ps
fi

summary=""
while IFS='|' read -r script caf pidfile stopfile; do
  case "$script" in ''|'#'*) continue ;; esac
  name="$(basename "$script" .sh)"
  [ -f "$script" ] || { say "$name: script missing, skipped"; continue; }
  pids="$(pids_of "$script")"
  if [ -n "$pids" ]; then summary="$summary $name=running(${pids% })"; continue; fi
  if [ -f "$STATE/$name.stop" ] || { [ -n "$stopfile" ] && [ -f "$stopfile" ]; }; then
    summary="$summary $name=stopfile"; continue
  fi
  expiry="$(grep -E '^(EXPIRY|EXPIRE_EPOCH)=' "$script" | grep -oE '20[0-9]{2}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}:[0-9]{2}' | head -1)"
  if [ -n "$expiry" ] && [ "$(date +%s)" -ge "$(date -j -f '%Y-%m-%d %H:%M:%S' "$expiry" +%s)" ]; then
    summary="$summary $name=expired"; continue
  fi
  # A live pid in the pid file is either this loop started another way (./scripts/..., bash -x),
  # or an unrelated process that reused the number (after a reboot), which the loop would refuse
  # to start on.
  if [ -f "$pidfile" ]; then
    old="$(cat "$pidfile" 2>/dev/null)"
    if [ -n "$old" ] && kill -0 "$old" 2>/dev/null; then
      case "$(ps -ww -p "$old" -o command= 2>/dev/null)" in
        *sh\ *"$name.sh"*) summary="$summary $name=running($old)"; continue ;;
      esac
      say "$name: pid file names unrelated live pid $old, removing"
      [ "$DRY" -eq 1 ] || rm -f "$pidfile"
    fi
  fi
  if [ "$DRY" -eq 1 ]; then say "$name: not running, WOULD START"; continue; fi
  if [ "$caf" = "yes" ]; then
    nohup caffeinate -i bash "$script" >/dev/null 2>&1 < /dev/null &
  else
    nohup bash "$script" >/dev/null 2>&1 < /dev/null &
  fi
  summary="$summary $name=started($!)"
done < "$LIST"
say "${summary# }"
