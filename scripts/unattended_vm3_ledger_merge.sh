#!/bin/bash
# Mac: hourly, pull VM3's tax_lien verification ledger and merge it into the Mac's copy.
# VM3 runs scripts/vm3_tax_lien_verify_loop.sh; nothing else carries its verdicts here.
# The merge itself (scripts/merge_vm1_ledger_signal.py) takes the board lock only around its save.
# Usage: nohup caffeinate -i bash scripts/unattended_vm3_ledger_merge.sh >/dev/null 2>&1 &
# Stop: touch logs/unattended_vm3_ledger_merge.stop
set -u
ROOT=/Users/cashhigh/foreclosure-scraper
cd "$ROOT" || exit 1
export BOARD_DB="${BOARD_DB:-$ROOT/board.db}"
LOG="$ROOT/logs/unattended_vm3_ledger_merge.log"
PIDFILE=/tmp/unattended_vm3_ledger_merge.pid
STOP="$ROOT/logs/unattended_vm3_ledger_merge.stop"
INTERVAL_S="${VM3_LEDGER_MERGE_INTERVAL_S:-3600}"
EXPIRE_EPOCH=$(date -j -f "%Y-%m-%d %H:%M:%S" "2027-01-05 10:00:00" "+%s")
if [ -f "$PIDFILE" ] && kill -0 "$(cat "$PIDFILE" 2>/dev/null)" 2>/dev/null; then echo "already running"; exit 1; fi
echo $$ > "$PIDFILE"; trap 'rm -f "$PIDFILE"' EXIT
while true; do
  [ -f "$STOP" ] && { echo "$(date -u +%FT%TZ) stop file, exiting" >> "$LOG"; exit 0; }
  [ "$(date +%s)" -ge "$EXPIRE_EPOCH" ] && { echo "$(date -u +%FT%TZ) expired, exiting" >> "$LOG"; exit 0; }
  out="$("$ROOT/.venv/bin/python3.12" scripts/merge_vm1_ledger_signal.py tax_lien \
        --vm-host opc@137.131.50.151 --vm-checkout /home/opc/foreclosure-scraper --wait 1800 2>&1 | tail -3 | tr '\n' ' ' | cut -c1-500)"
  echo "$(date -u +%FT%TZ) rc=$? $out" >> "$LOG"
  # read records the VM3 lanes wrote (proof of county reads, for the gap matrix); whole-file copy,
  # the lane keeps one newest record per county so the file stays small
  mkdir -p "$ROOT/docs/read_records"
  if scp -q -i "$HOME/.ssh/oracle_vm_correct" -o ConnectTimeout=20 \
       opc@137.131.50.151:/home/opc/foreclosure-scraper/docs/read_records/jail_rosters.jsonl \
       "$ROOT/docs/read_records/.vm3_jail_rosters.tmp" 2>/dev/null; then
    mv -f "$ROOT/docs/read_records/.vm3_jail_rosters.tmp" "$ROOT/docs/read_records/vm3_jail_rosters.jsonl"
    echo "$(date -u +%FT%TZ) read records pulled: $(wc -l < "$ROOT/docs/read_records/vm3_jail_rosters.jsonl" | tr -d ' ') line(s)" >> "$LOG"
  fi
  sleep "$INTERVAL_S"
done
