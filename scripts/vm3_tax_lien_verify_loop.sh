#!/bin/bash
# VM3: verify the tax claim on Greenville and Greenwood SC rows that no sweep has reached.
#
# WHY (2026-12-22). 261,000 board rows from two sources claim a delinquent county tax and have
# no tax_lien verdict: Greenville's unpaid-tax ArcGIS layer (220,015 rows) and Greenwood's
# delinquent roll (40,756). Both counties have a built, free verifier (tax_lien_greenville,
# tax_lien_corebtpay). The general tax_lien sweep on VM1 takes 2,000 rows a round in tier order
# and spends most of each round re-checking failed fetches, so it has checked 3,397 Greenville
# rows since October and none since 11/22.
#
# WHAT IT WRITES. Only the verification ledger in docs/handoff/verification/tax_lien on this
# machine (the sweep never writes the board and takes no board lock). This loop is the ONLY
# writer of that directory on VM3; two sweeps on one ledger directory overwrite each other.
# The Mac pulls and merges it hourly (scripts/unattended_vm3_ledger_merge.sh).
#
# Pace: the fetcher's own limit, one request every 2 s per host (VERIFY_HOST_MIN_INTERVAL_S).
# Stop: touch var/stop_tax_lien_verify   Log: logs/vm3_tax_lien_verify_loop.log
set -u
ROOT="${ROOT:-/home/opc/foreclosure-scraper}"
cd "$ROOT" || exit 1
export BOARD_DB="${BOARD_DB:-/home/opc/board.db}"
export HANDOFF_PUSH=0
PY="$ROOT/.venv/bin/python3.12"
LOG="$ROOT/logs/vm3_tax_lien_verify_loop.log"
STOP="$ROOT/var/stop_tax_lien_verify"
mkdir -p "$ROOT/logs" "$ROOT/var"
exec 9>/tmp/vm3_tax_lien_verify_loop.lock
flock -n 9 || { echo "$(date -u +%FT%TZ) another copy is running" >> "$LOG"; exit 75; }
GV_ROWS="${TAX_VERIFY_GREENVILLE_ROWS:-3000}"
GW_ROWS="${TAX_VERIFY_GREENWOOD_ROWS:-1000}"
sweep() {   # $1 source slug, $2 max rows, $3 budget seconds
  "$PY" scripts/verification_sweep.py --signal tax_lien --source "$1" --max-rows "$2" --budget-s "$3" 2>&1 \
    | grep -a "^tax_lien: this run\|^requests:\|Traceback\|Error" | cut -c1-600
}
# RE-CHECK QUEUE (2026-12-22). var/tax_recheck_keys.txt holds ledger keys, one per line, of rows
# whose "paid" or "not owed" tax verdict expired without a re-check (the scoring pass keeps
# their stored score and lists them: scripts/score_board_streaming.py --held-out). Each round
# takes the first RC_ROWS keys, re-checks exactly those entries (verification_recheck.py), and
# drops them from the file, so a key is fetched once. The two held sources are not in it.
QUEUE="$ROOT/var/tax_recheck_keys.txt"
RC_ROWS="${TAX_RECHECK_ROWS:-200}"
recheck() {
  [ -s "$QUEUE" ] || return 0
  head -n "$RC_ROWS" "$QUEUE" > "$QUEUE.batch"
  echo "$(date -u +%FT%TZ) re-check: $(wc -l < "$QUEUE.batch") keys, $(wc -l < "$QUEUE") in the queue" >> "$LOG"
  "$PY" scripts/verification_recheck.py --signal tax_lien --keys-file "$QUEUE.batch" --budget-s 2400 > "$QUEUE.out" 2>&1
  rc=$?
  grep -av "^20[0-9][0-9]-" "$QUEUE.out" | tail -12 | cut -c1-400 >> "$LOG"
  # Another ledger writer held the run lock (seen 2026-12-23: a ledger merge held it for 3 minutes
  # and five batches, 1,000 keys, were filed as unanswered without one being checked). The
  # re-check exits 0 with a "skipping" line and checks nothing: keep the keys, wait, try again.
  if grep -aq "holds .*\.lock, skipping" "$QUEUE.out"; then
    echo "$(date -u +%FT%TZ) re-check: run lock busy, keys kept, retry in 60 s" >> "$LOG"
    sleep 60; return 0
  fi
  if [ "$rc" -ne 0 ]; then      # a failed run checked nothing: keep its keys, and do not spin on them
    echo "$(date -u +%FT%TZ) re-check failed (exit $rc): keys kept, queue paused for 1 h" >> "$LOG"
    sleep 3600; return 0
  fi
  # A batch can run out of its time budget (seen 2026-12-22: 199 of 397 answered). Keys the run
  # did not answer get ONE more turn after the queue drains; a second miss goes to .unanswered.
  grep -a "^  tax_lien " "$QUEUE.out" | awk '{print $3}' | sort -u > "$QUEUE.answered"
  if [ -f "$QUEUE.second_pass" ]; then miss="$QUEUE.unanswered"; else miss="$QUEUE.retry"; fi
  sort -u "$QUEUE.batch" | comm -23 - "$QUEUE.answered" >> "$miss"
  tail -n +"$((RC_ROWS + 1))" "$QUEUE" > "$QUEUE.rest" && mv "$QUEUE.rest" "$QUEUE"
  if [ ! -s "$QUEUE" ] && [ -s "$QUEUE.retry" ] && [ ! -f "$QUEUE.second_pass" ]; then
    mv "$QUEUE.retry" "$QUEUE"; touch "$QUEUE.second_pass"
    echo "$(date -u +%FT%TZ) re-check: second pass over $(wc -l < "$QUEUE") unanswered keys" >> "$LOG"
  fi
}
empty=0
while true; do
  [ -f "$STOP" ] && { echo "$(date -u +%FT%TZ) stop file present, exiting" >> "$LOG"; exit 0; }
  recheck
  [ -s "$QUEUE" ] && empty=0
  [ -f "$STOP" ] && { echo "$(date -u +%FT%TZ) stop file present, exiting" >> "$LOG"; exit 0; }
  # one county after the other: a single round would fill its cap with Greenville alone
  # GREENVILLE HELD UNTIL 2027-01-16 (2026-12-22). A uniform random sample of 400 of these
  # 220,842 rows, verified live: 0 confirmed, 349 refuted, 38 stale, 13 undecided, and none with
  # a prior-year balance. 399 of the 400 are 2026-cycle bills, which are not due until January
  # 15; the layer's old filter took "not paid yet" for "delinquent". A verdict made before the
  # due date says "not delinquent yet" and stops being true the day after, so checking 220,000
  # of them now is wasted load on the county's site. From January 16 the same check is meaningful.
  # 2026-12-29: Greenville is now checked from the county list (scripts/sc_tax_list_check.py, run
  # again after January 25), so its per-parcel hold runs to 2027-02-28. Greenwood has no newer
  # list and keeps January 16.
  a=""
  if [ "$(date -u +%F)" \< "${TAX_VERIFY_GREENVILLE_NOT_BEFORE:-2027-02-28}" ]; then
    echo "$(date -u +%FT%TZ) Greenville held until ${TAX_VERIFY_GREENVILLE_NOT_BEFORE:-2027-02-28}" >> "$LOG"
  else
    echo "$(date -u +%FT%TZ) round start: Greenville (max $GV_ROWS)" >> "$LOG"
    a="$(sweep counties_generic.arcgis_distress.greenville_unpaid_tax_parcels "$GV_ROWS" 7200)"
    echo "$a" >> "$LOG"
  fi
  [ -f "$STOP" ] && { echo "$(date -u +%FT%TZ) stop file present, exiting" >> "$LOG"; exit 0; }
  # GREENWOOD HELD UNTIL 2027-01-16 TOO (2026-12-22). Same failure: 39,862 of its 40,756 rows
  # are 2026 bills the scraper itself counts as zero completed delinquent years. A uniform
  # random 100 verified live: 2 confirmed, 98 stale (69 not yet delinquent, 26 paid since the
  # snapshot, 3 not found).
  b=""
  if [ "$(date -u +%F)" \< "${TAX_VERIFY_GREENWOOD_NOT_BEFORE:-2027-01-16}" ]; then
    echo "$(date -u +%FT%TZ) Greenwood held until ${TAX_VERIFY_GREENWOOD_NOT_BEFORE:-2027-01-16}" >> "$LOG"
  else
    echo "$(date -u +%FT%TZ) round start: Greenwood (max $GW_ROWS)" >> "$LOG"
    b="$(sweep counties_sc.greenwood_corebtpay_delinquent_tax "$GW_ROWS" 3000)"
    echo "$b" >> "$LOG"
  fi
  # nothing checked in either county twice in a row: the pool is done (or a source is down); rest 6 hours
  if printf '%s\n%s\n' "$a" "$b" | grep -q "'checked': [1-9]"; then empty=0; else empty=$((empty + 1)); fi
  if [ "$empty" -ge 2 ]; then
    echo "$(date -u +%FT%TZ) two rounds checked nothing, resting up to 6 h (ends early when the re-check queue gets keys)" >> "$LOG"
    # In 5-minute slices: keys appended to the re-check queue (scripts/feed_tax_recheck_queue.sh,
    # after each Mac scoring pass) are picked up within minutes, not after the whole rest.
    r=0; while [ "$r" -lt 72 ] && [ ! -s "$QUEUE" ] && [ ! -f "$STOP" ]; do sleep 300; r=$((r + 1)); done; empty=0
  else
    sleep 30
  fi
done
