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
empty=0
while true; do
  [ -f "$STOP" ] && { echo "$(date -u +%FT%TZ) stop file present, exiting" >> "$LOG"; exit 0; }
  # one county after the other: a single round would fill its cap with Greenville alone
  # GREENVILLE HELD UNTIL 2027-01-16 (2026-12-22). A uniform random sample of 400 of these
  # 220,842 rows, verified live: 0 confirmed, 349 refuted, 38 stale, 13 undecided, and none with
  # a prior-year balance. 399 of the 400 are 2026-cycle bills, which are not due until January
  # 15; the layer's old filter took "not paid yet" for "delinquent". A verdict made before the
  # due date says "not delinquent yet" and stops being true the day after, so checking 220,000
  # of them now is wasted load on the county's site. From January 16 the same check is meaningful.
  a=""
  if [ "$(date -u +%F)" \< "${TAX_VERIFY_GREENVILLE_NOT_BEFORE:-2027-01-16}" ]; then
    echo "$(date -u +%FT%TZ) Greenville held until ${TAX_VERIFY_GREENVILLE_NOT_BEFORE:-2027-01-16}" >> "$LOG"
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
    echo "$(date -u +%FT%TZ) two rounds checked nothing, resting 6 h" >> "$LOG"
    sleep 21600; empty=0
  else
    sleep 30
  fi
done
