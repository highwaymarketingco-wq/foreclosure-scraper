#!/bin/bash
# Unattended hourly apply loop: pulls the 16GB laptop's newest fetch-round files and appends
# their genuinely new rows to this Mac's board (scripts/run_scoped_scrapers.py --apply).
#
#   nohup bash scripts/unattended_laptop_apply.sh >/dev/null 2>&1 &
#
# Single instance (pid file), expires on its own, stops after 3 failed passes in a row.
# No crontab entry: a plain detached loop; kill the pid in logs/unattended_laptop_apply.pid
# to stop it. Log: logs/unattended_laptop_apply.log.
#
# RE-ADD GUARD (2026-12-21). Until dedupe.source_feature_sig() three ArcGIS sources re-added
# the same 67 rows on every pass (~3,750 surplus copies before anyone looked). A source that
# adds the SAME non-zero number of rows pass after pass is not finding new rows, it is failing
# to recognise its own: the 2nd pass in a row logs a WARNING naming it, the 3rd logs an ALERT
# and stops the loop, instead of repeating that hourly.
set -u

REPO=/Users/cashhigh/foreclosure-scraper
LOGFILE="$REPO/logs/unattended_laptop_apply.log"
PIDFILE="$REPO/logs/unattended_laptop_apply.pid"
STATE="$REPO/logs/unattended_laptop_apply.last_added.json"
WORK="${TMPDIR:-/tmp}/unattended_laptop_apply.$$"
EXPIRY="${LAPTOP_APPLY_EXPIRY:-2026-12-28 10:00:00}"
EXPIRY_EPOCH=$(date -j -f "%Y-%m-%d %H:%M:%S" "$EXPIRY" "+%s")
PY="$REPO/.venv/bin/python3"
SSH_KEY="$HOME/.ssh/laptop_16gb"
LAPTOP="cashhigh@macbookpro.lan"
SLEEP_S="${LAPTOP_APPLY_SLEEP_S:-3600}"
MAX_PASSES="${LAPTOP_APPLY_MAX_PASSES:-0}"   # 0 = until expiry

log() { echo "$(date '+%Y-%m-%d %H:%M:%S %Z') $*" >> "$LOGFILE"; }

if [ -f "$PIDFILE" ]; then
  OLDPID=$(cat "$PIDFILE" 2>/dev/null)
  if [ -n "$OLDPID" ] && kill -0 "$OLDPID" 2>/dev/null; then
    log "ABORT: already running as PID $OLDPID"
    exit 1
  fi
fi
echo $$ > "$PIDFILE"
mkdir -p "$WORK"
trap 'rm -rf "$WORK"; [ "$(cat "$PIDFILE" 2>/dev/null)" = "$$" ] && rm -f "$PIDFILE"' EXIT
log "STARTED pid=$$ expiry='$EXPIRY' sleep=${SLEEP_S}s"

# This pass's added_by_source, one JSON object per applied file.
PASS_ADDED="$WORK/pass_added.jsonl"

apply_one() {
  # $1 = round label, $2 = local json path
  local label="$1" path="$2" attempt out rc applied_line
  for attempt in 1 2; do
    out=$(cd "$REPO" && BOARD_APPEND_ALLOW_LARGE=1 "$PY" scripts/run_scoped_scrapers.py --load-json "$path" --apply 2>&1)
    rc=$?
    if echo "$out" | grep -q "BoardIntegrityError" && [ "$attempt" -eq 1 ]; then
      log "$label: BoardIntegrityError on attempt 1, retrying once"
      continue
    fi
    break
  done
  applied_line=$(echo "$out" | grep -o 'APPLIED: {.*}' | tail -1)
  if [ -n "$applied_line" ]; then
    log "$label: $applied_line"
    echo "${applied_line#APPLIED: }" >> "$PASS_ADDED"
    return 0
  fi
  log "$label: FAILED (rc=$rc), tail of output:"
  echo "$out" | tail -15 >> "$LOGFILE"
  return 1
}

# Compares this pass's per-source added counts with the previous passes'. Prints two lines:
# sources on their 2nd pass in a row with the same non-zero count (warn), and sources on
# their 3rd or later (stop). Stores the counts and streaks for the next pass.
readd_check() {
  "$PY" - "$PASS_ADDED" "$STATE" <<'PYEOF'
import collections, json, sys
pass_file, state_file = sys.argv[1], sys.argv[2]
now = collections.Counter()
try:
    for line in open(pass_file):
        line = line.strip()
        if line:
            now.update(json.loads(line).get("added_by_source") or {})
except FileNotFoundError:
    pass
try:
    prev = json.load(open(state_file))
    counts, streak = prev.get("counts") or {}, prev.get("streak") or {}
except Exception:
    counts, streak = {}, {}
new_streak = {s: (streak.get(s, 1) + 1 if counts.get(s) == n else 1) for s, n in now.items() if n}
print(" ".join(f"{s}={now[s]}" for s, k in sorted(new_streak.items()) if k == 2))
print(" ".join(f"{s}={now[s]}" for s, k in sorted(new_streak.items()) if k >= 3))
json.dump({"counts": {s: n for s, n in now.items() if n}, "streak": new_streak}, open(state_file, "w"))
PYEOF
}

fails=0
passes=0
while true; do
  now=$(date "+%s")
  if [ "$now" -ge "$EXPIRY_EPOCH" ]; then
    log "EXPIRED (past $EXPIRY) - exiting"
    exit 0
  fi

  pass_ok=1
  : > "$PASS_ADDED"

  main_round=$(ssh -i "$SSH_KEY" -o ConnectTimeout=10 "$LAPTOP" "ls -t $REPO/scripts/laptop_fetch_round*.json 2>/dev/null | head -1")
  extra_round=$(ssh -i "$SSH_KEY" -o ConnectTimeout=10 "$LAPTOP" "ls -t $REPO/scripts/laptop_extra_round*.json 2>/dev/null | head -1")
  batch3_round=$(ssh -i "$SSH_KEY" -o ConnectTimeout=10 "$LAPTOP" "ls -t $REPO/scripts/laptop_batch3loop_round*.json 2>/dev/null | head -1")

  if [ -z "$main_round" ] || [ -z "$extra_round" ] || [ -z "$batch3_round" ]; then
    log "PASS FAILED: could not reach laptop or list round files (main='$main_round' extra='$extra_round' batch3='$batch3_round')"
    pass_ok=0
  else
    local_main="$WORK/main_$(basename "$main_round")"
    local_extra="$WORK/extra_$(basename "$extra_round")"
    local_batch3="$WORK/batch3_$(basename "$batch3_round")"

    scp -q -i "$SSH_KEY" "$LAPTOP:$main_round" "$local_main" >> "$LOGFILE" 2>&1 \
      && scp -q -i "$SSH_KEY" "$LAPTOP:$extra_round" "$local_extra" >> "$LOGFILE" 2>&1 \
      && scp -q -i "$SSH_KEY" "$LAPTOP:$batch3_round" "$local_batch3" >> "$LOGFILE" 2>&1

    if [ ! -f "$local_main" ] || [ ! -f "$local_extra" ] || [ ! -f "$local_batch3" ]; then
      log "PASS FAILED: scp download incomplete"
      pass_ok=0
    else
      apply_one "main ($(basename "$main_round"))" "$local_main" || pass_ok=0
      apply_one "extra ($(basename "$extra_round"))" "$local_extra" || pass_ok=0
      apply_one "batch3loop ($(basename "$batch3_round"))" "$local_batch3" || pass_ok=0
    fi
    rm -f "$local_main" "$local_extra" "$local_batch3"
  fi

  if [ "$pass_ok" -eq 1 ]; then
    fails=0
    log "PASS COMPLETE (clean)"
    check=$(readd_check)
    twice=$(echo "$check" | sed -n 1p)
    thrice=$(echo "$check" | sed -n 2p)
    [ -n "$twice" ] && log "WARNING: same number of rows added as on the previous pass (re-add suspected): $twice"
    if [ -n "$thrice" ]; then
      log "ALERT: same number of rows added on 3 passes in a row, stopping so they are not re-added hourly: $thrice"
      exit 3
    fi
  else
    fails=$((fails + 1))
    log "PASS HAD FAILURES - consecutive_fails=$fails"
    if [ "$fails" -ge 3 ]; then
      log "STOPPING: 3 consecutive failed passes"
      exit 1
    fi
  fi

  passes=$((passes + 1))
  if [ "$MAX_PASSES" -gt 0 ] && [ "$passes" -ge "$MAX_PASSES" ]; then
    log "STOPPING: reached LAPTOP_APPLY_MAX_PASSES=$MAX_PASSES"
    exit 0
  fi

  now=$(date "+%s")
  remaining=$((EXPIRY_EPOCH - now))
  if [ "$remaining" -le 0 ]; then
    log "EXPIRED after pass - exiting"
    exit 0
  fi
  sleep_for=$SLEEP_S
  [ "$remaining" -lt "$sleep_for" ] && sleep_for=$remaining
  log "sleeping ${sleep_for}s until next pass"
  sleep "$sleep_for"
done
