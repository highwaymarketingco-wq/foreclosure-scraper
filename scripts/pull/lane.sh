#!/usr/bin/env bash
# usage: lane.sh <lane> <not-before UTC yyyymmddHH> [daily]
# Runs scripts/pull/lanes/<lane>.txt one source at a time into $P/out. Board is never written.
# Stop: touch $P/STOP. Rest: $P/rest.txt (this pull) and rest_seed.txt (refused before it).
set -u
P=${PULL_ROOT:-/home/opc/pull}
CODE=${PULL_CODE:-$P/code}
LIVE=${PULL_LIVE:-$HOME/foreclosure-scraper}
cd "$CODE" || exit 1
L=$1; NB=$2; MODE=${3:-once}
LANE=$CODE/scripts/pull/lanes/$L.txt
[ -f "$LANE" ] || { echo "no lane file $LANE" >&2; exit 1; }
now=$(date -u +%Y%m%d%H)
[ "$now" -ge "$NB" ] && [ "$now" -le "${PULL_END:-2027011623}" ] || exit 0
[ -f "$P/STOP" ] && exit 0
day=full
if [ "$MODE" = daily ]; then
  [ "$((10#$(date -u +%H)))" -ge "${PULL_DAILY_HOUR:-10}" ] || exit 0
  day=$(date -u +%Y%m%d)
fi
export PATH="$HOME/.local/bin:$PATH" NO_BROWSER_NO_SOLVER=1
# county ordering for qPayBill: read the live checkout's board (read only); $CODE has no docs/
export QPAYBILL_ROLL_DETAIL_BOARD=$LIVE/docs/listings.json.gz
if [ -f ./.env ]; then set -a; . ./.env; set +a; fi

rested() {
  grep -qxF "$1" "$P/rest.txt" 2>/dev/null && return 0
  awk -v s="$1" -v n="$(date -u +%Y%m%d%H)" '$1 == s && n + 0 < $2 + 0 {f = 1} END {exit !f}' \
    "$CODE/scripts/pull/rest_seed.txt" 2>/dev/null
}

# The VM3 checker loop for the ptscloud tax host must not call it while the lane does. The loop
# EXITS when it sees its stop file, so it is started again afterwards, unless the host refused.
PTS_SLUG=counties_nc.nc_ptscloud_delinquent_tax
PTS_STOP=$LIVE/var/STOP_ptscloud_verify
PTS_LOCK=${PTS_LOCK:-/tmp/vm3_ptscloud_tax_verify_loop.lock}
PTS_MARK=$P/pts_stopped_by_lane      # survives a killed lane: the next pass finishes the job

pts_checker_resting() {
  python3 - "$LIVE/var/verify_resting.json" <<'PY' 2>/dev/null
import datetime, json, sys
until = json.load(open(sys.argv[1]))["tax_lien_ptscloud"]["until"]
sys.exit(0 if until > datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") else 1)
PY
}

pts_take() {
  exec 7>"$PTS_LOCK"
  running=0; flock -n 7 || running=1
  if [ "$running" = 1 ] && [ ! -f "$PTS_STOP" ]; then
    mkdir -p "$LIVE/var"; touch "$PTS_STOP" "$PTS_MARK"
  fi
  [ "$running" = 0 ] || flock -w "${PTS_WAIT:-2400}" 7 || { exec 7>&-; return 1; }
}

pts_release() {   # $1 = 1 when the host refused the lane
  exec 7>&-
  [ -f "$PTS_MARK" ] || return 0
  if [ "$1" = 1 ]; then
    echo "$(date -u +%FT%TZ) ptscloud refused: checker loop stays stopped (${PTS_STOP} left in place)"
    rm -f "${PTS_MARK:?}"
    return 0
  fi
  rm -f "${PTS_STOP:?}" "${PTS_MARK:?}"
  if [ -f "$LIVE/scripts/vm3_ptscloud_tax_verify_loop.sh" ]; then
    ( cd "$LIVE" && nohup bash scripts/vm3_ptscloud_tax_verify_loop.sh >/dev/null 2>&1 & )
    echo "$(date -u +%FT%TZ) ptscloud checker loop started again"
  fi
}

while read -r slug; do
  case $slug in ''|'#'*) continue;; esac
  [ -f "$P/STOP" ] && break
  rested "$slug" && continue
  d=$P/out/$day/$slug
  [ -f "$d/done" ] && continue
  [ "$(df -Pk "$P" | awk 'NR==2{print $4}')" -gt "${PULL_MIN_FREE_KB:-2000000}" ] \
    || { echo "$(date -u +%FT%TZ) under 2 GB free, stopping"; break; }
  if [ "$slug" = "$PTS_SLUG" ]; then
    pts_checker_resting && continue
    pts_take || { echo "$(date -u +%FT%TZ) $slug: checker loop still busy, next pass"; continue; }
  fi
  # an unfinished earlier attempt is kept beside the new one, not deleted
  if [ -e "$d" ]; then mv "$d" "$P/out/$day/$slug.unfinished.$(date -u +%s)"; fi
  mkdir -p "$d"
  # 7>&- so the source never inherits the checker lock
  ( ulimit -v "${VMEM_KB:-12000000}" 2>/dev/null
    ${PULL_TIMEOUT:-timeout 6h} .venv/bin/python scripts/scrape_batch.py --slugs "$slug" --out "$d/batch"
  ) > "$d/log" 2>&1 < /dev/null 7>&-
  rc=$?
  refused=0
  if grep -qE '"outcome": *"BLOCKED"|"refused": *true' "$d/batch/stealth_leads/manifest.json" 2>/dev/null; then
    refused=1
    echo "$slug" >> "$P/rest.txt"
  fi
  if [ "$slug" = "$PTS_SLUG" ]; then pts_release "$refused"; fi
  echo "$rc" > "$d/done"
  echo "$(date -u +%FT%TZ) $slug rc=$rc refused=$refused"
done < "$LANE"
