#!/bin/bash
# Unattended Columbus NC strict deed-chain backfill -- owner directive 2026-12-23: no
# name-only deed chain may ever be stored. Runs scripts/backfill_columbus_rod_chain_strict.py
# in batches, which only writes to the board what rod/strict_binding.gate_chain_binding()
# accepts; everything else goes to logs/columbus_rod_chain_strict_candidates.jsonl.
# Single instance (mkdir lock), resumable (the Python script's own state file tracks
# processed rows across invocations), stops on repeated failures, a CAPTCHA/Cloudflare
# challenge signature (not expected for this plain-HTTP adapter, kept as a safety net anyway),
# a run of server errors, or any of: natural completion, a wall-clock budget, or a total
# run-count budget (4 stop conditions, per the owner's "name four").
set -uo pipefail
cd /Users/cashhigh/foreclosure-scraper || exit 1

LOCKDIR=/tmp/unattended_columbus_rod_chain_strict.lockdir
LOGFILE=logs/unattended_columbus_rod_chain_strict.log
MAX_FAILS=3
MAX_RUNTIME_HOURS=6
MAX_INVOCATIONS=150
BATCH_SIZE=25

if ! mkdir "$LOCKDIR" 2>/dev/null; then
  echo "$(date '+%F %T') already running, exiting" >> "$LOGFILE"
  exit 1
fi
trap 'rmdir "$LOCKDIR" 2>/dev/null' EXIT

log() { echo "$(date '+%F %T') $*" >> "$LOGFILE"; }

log "=== Columbus strict rod_chain loop starting, pid $$ ==="

start_epoch=$(date +%s)
fail_count=0
invocation=0

while true; do
  now=$(date +%s)
  elapsed_hours=$(( (now - start_epoch) / 3600 ))
  if [ "$elapsed_hours" -ge "$MAX_RUNTIME_HOURS" ]; then
    log "stop condition 4a: reached ${MAX_RUNTIME_HOURS}h wall-clock budget, stopping"
    break
  fi
  if [ "$invocation" -ge "$MAX_INVOCATIONS" ]; then
    log "stop condition 4b: reached ${MAX_INVOCATIONS} invocations (~$((MAX_INVOCATIONS * BATCH_SIZE)) rows budget), stopping"
    break
  fi

  invocation=$((invocation + 1))
  out=$(.venv/bin/python3 scripts/backfill_columbus_rod_chain_strict.py --batch-size "$BATCH_SIZE" 2>>"$LOGFILE")
  rc=$?
  log "invocation $invocation: $out"

  if [ $rc -ne 0 ]; then
    fail_count=$((fail_count + 1))
    log "invocation failed (rc=$rc), fail_count=$fail_count"
    if [ "$fail_count" -ge "$MAX_FAILS" ]; then
      log "stop condition 1: $MAX_FAILS consecutive failures, stopping"
      break
    fi
    sleep 10
    continue
  fi

  if echo "$out" | grep -q '"done": true'; then
    log "stop condition 4c: no remaining unprocessed rows, finished naturally"
    break
  fi

  if grep -qi 'challenges.cloudflare.com\|just a moment' "$LOGFILE" 2>/dev/null; then
    log "stop condition 2: Cloudflare/Turnstile challenge signature seen, stopping"
    break
  fi

  walled=$(echo "$out" | .venv/bin/python3 -c "import json,sys; print(bool(json.loads(sys.argv[1]).get('tally',{}).get('walled_counties')))" "$out" 2>/dev/null || echo False)
  errors=$(echo "$out" | .venv/bin/python3 -c "import json,sys; print(json.loads(sys.argv[1]).get('tally',{}).get('errors',0))" "$out" 2>/dev/null || echo 0)
  if [ "$walled" = "True" ] || [ "${errors:-0}" -ge 3 ]; then
    fail_count=$((fail_count + 1))
    log "stop condition 3 watch: walled=$walled errors=$errors, fail_count=$fail_count"
    if [ "$fail_count" -ge "$MAX_FAILS" ]; then
      log "stop condition 3: repeated walled/error results, stopping"
      break
    fi
  else
    fail_count=0
  fi

  sleep 5
done

log "=== Columbus strict rod_chain loop stopped ==="
