#!/bin/bash
# Mac: hourly, two-way verification-ledger sync with VM3 and VM1 (scripts/ledger_two_way_sync.py),
# then pull VM3's read records. The file keeps its old name: it began as the one-way VM3 pull.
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
EXPIRE_EPOCH=$(date -j -f "%Y-%m-%d %H:%M:%S" "2027-01-24 10:00:00" "+%s")
if [ -f "$PIDFILE" ] && kill -0 "$(cat "$PIDFILE" 2>/dev/null)" 2>/dev/null; then echo "already running"; exit 1; fi
echo $$ > "$PIDFILE"; trap 'rm -f "$PIDFILE"' EXIT
while true; do
  [ -f "$STOP" ] && { echo "$(date -u +%FT%TZ) stop file, exiting" >> "$LOG"; exit 0; }
  [ "$(date +%s)" -ge "$EXPIRE_EPOCH" ] && { echo "$(date -u +%FT%TZ) expired, exiting" >> "$LOG"; exit 0; }
  # Two-way since 2026-12-23 (scripts/ledger_two_way_sync.py): every signal, VM3 and VM1, both
  # directions. A round that includes VM1 can take up to ~95 minutes: it waits on the VM for the
  # running sweep to release the ledger-writer lock. One summary line per VM goes to the log.
  "$ROOT/.venv/bin/python3.12" scripts/ledger_two_way_sync.py > "$ROOT/logs/ledger_two_way_last.out" 2>&1
  rc=$?
  grep -a '^{' "$ROOT/logs/ledger_two_way_last.out" | "$ROOT/.venv/bin/python3.12" -c '
import json, sys
for ln in sys.stdin:
    d = json.loads(ln); vm = d.get("vm_merge") or {}
    print(d.get("vm"), "error:" + str(d["error"]) if d.get("error") else "",
          "checked", d.get("checked"), "skipped", d.get("unchanged_skipped"),
          "mac gained", d.get("mac_saved"), "vm gains", d.get("vm_needs"),
          "problems", d.get("problems"), "vm merge", vm.get("total") or vm.get("error") or "none")
' 2>&1 | cut -c1-700 | while IFS= read -r line; do echo "$(date -u +%FT%TZ) two-way rc=$rc $line" >> "$LOG"; done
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
