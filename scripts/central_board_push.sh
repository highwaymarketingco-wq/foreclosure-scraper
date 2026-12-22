#!/bin/bash
# Send the central board's exported row files to VM1, so the public dashboard is built from the
# central board instead of VM1's own (smaller, older) database.
# Plan: docs/reports/dashboard_from_central_board_plan_2026-12-22.md
#
#   scripts/central_board_push.sh snapshot   hardlink the part files + manifest into a snapshot.
#                                            Run it while holding the board lock (the export loop
#                                            does, through board_db_publish.sh -- <this>).
#   scripts/central_board_push.sh send       check the snapshot, check VM1's disk, copy, verify
#                                            there, swap it in. Needs no lock.
#   scripts/central_board_push.sh            both: takes the board lock for the snapshot itself.
#
# Part files are replaced by rename, never rewritten in place, so a hardlink keeps the bytes it
# was taken on even when the next export lands.
#
# VM1 disk rule (owner, 2026-12-22): VM1 must never fall under 6GB free. The copy is skipped with
# a logged WARN when free space minus the snapshot size would be under that. Exit 0 on a skip:
# the previous copy stays live and the next export tries again.
set -u
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
SNAP="$ROOT/logs/central_board_snapshot"
LOG="$ROOT/logs/central_board_push.log"
VM="${CENTRAL_BOARD_VM:-opc@129.146.168.104}"
KEY="${CENTRAL_BOARD_KEY:-$HOME/.ssh/oracle_vm_correct}"
REMOTE="${CENTRAL_BOARD_REMOTE:-/home/opc/central_board}"
REMOTE_REPO="${CENTRAL_BOARD_REMOTE_REPO:-/home/opc/foreclosure-scraper-db}"
FLOOR_KB=$((6 * 1024 * 1024))
PY="$ROOT/.venv/bin/python3.12"; [ -x "$PY" ] || PY="$ROOT/.venv/bin/python"
SSH="ssh -i $KEY -o ConnectTimeout=20 -o ServerAliveInterval=15 -o ServerAliveCountMax=4 -o BatchMode=yes"
mkdir -p "$ROOT/logs"
log() { echo "$(date -u +%FT%TZ) $*" | tee -a "$LOG"; }

snapshot() {
  # links exactly the parts the manifest names, and refuses a set whose sizes do not match it
  "$PY" - "$ROOT/docs" "$SNAP" <<'EOF' || { log "FAIL snapshot"; return 1; }
import json, os, shutil, sys
from pathlib import Path
docs, snap = Path(sys.argv[1]), Path(sys.argv[2])
new = snap.with_name(snap.name + ".new")
shutil.rmtree(new, ignore_errors=True); new.mkdir(parents=True)
man = json.loads((docs / "board.manifest.json").read_text())
files = man["parts"]["files"]
for f in files:
    src = docs / f["name"]
    if src.stat().st_size != f["bytes"]:
        sys.exit(f"{f['name']}: size {src.stat().st_size} != manifest {f['bytes']}")
    os.link(src, new / f["name"])
shutil.copy2(docs / "board.manifest.json", new / "board.manifest.json")
shutil.rmtree(snap, ignore_errors=True); new.rename(snap)
print(json.dumps({"parts": len(files), "rows": man["count"], "written_at": man["written_at"],
                  "bytes": sum(f["bytes"] for f in files)}))
EOF
}

send() {
  [ -f "$SNAP/board.manifest.json" ] || { log "FAIL send: no snapshot at $SNAP"; return 1; }
  local info parts bytes rows need_kb free_kb
  info=$("$PY" - "$SNAP" <<'EOF'
import json, sys
from pathlib import Path
snap = Path(sys.argv[1]); man = json.loads((snap / "board.manifest.json").read_text())
files = man["parts"]["files"]
bad = [f["name"] for f in files if not (snap / f["name"]).is_file() or (snap / f["name"]).stat().st_size != f["bytes"]]
if bad: sys.exit("snapshot does not match its manifest: " + ", ".join(bad[:5]))
print(len(files), sum(f["bytes"] for f in files), man["count"])
EOF
  ) || { log "FAIL send: $info"; return 1; }
  set -- $info; parts=$1; bytes=$2; rows=$3
  need_kb=$(( bytes / 1024 + 1024 ))
  # same export already live on VM1 (the export step skipped, nothing new): send nothing
  local mine theirs
  mine=$(grep -o '"written_at": *"[^"]*"' "$SNAP/board.manifest.json" | head -1)
  theirs=$($SSH "$VM" "grep -o '\"written_at\": *\"[^\"]*\"' '$REMOTE/docs/board.manifest.json' 2>/dev/null | head -1")
  if [ -n "$mine" ] && [ "$mine" = "$theirs" ]; then log "unchanged: VM1 already has this export ($mine); nothing sent"; return 0; fi
  free_kb=$($SSH "$VM" "mkdir -p '$REMOTE/incoming' && df -k --output=avail '$REMOTE' | tail -1" | tr -d ' ')
  case "$free_kb" in ''|*[!0-9]*) log "FAIL send: could not read VM1 free space"; return 1 ;; esac
  if [ $(( free_kb - need_kb )) -lt "$FLOOR_KB" ]; then
    log "WARN skipped: VM1 has $((free_kb/1024))MB free, the copy needs up to $((need_kb/1024))MB and would leave under 6144MB; previous copy stays live"
    return 0
  fi
  # --link-dest: a part that did not change costs no new disk on VM1
  local t0; t0=$(date +%s)
  rsync -a --delete --timeout=120 --link-dest="$REMOTE/docs" -e "$SSH" "$SNAP/" "$VM:$REMOTE/incoming/" >> "$LOG" 2>&1 \
    || { log "FAIL send: rsync rc=$?; previous copy stays live"; return 1; }
  local took=$(( $(date +%s) - t0 )) out
  out=$($SSH "$VM" "cd '$REMOTE_REPO' && nice -n 10 .venv/bin/python3.12 scripts/vm1_central_board_accept.py '$REMOTE'" 2>&1 | tail -1)
  case "$out" in
    *'"ok": true'*) log "OK sent parts=$parts rows=$rows bytes=$bytes copy_s=$took accept=$out" ;;
    *) log "FAIL accept on VM1 (previous copy stays live): $out"; return 1 ;;
  esac
}

case "${1:-both}" in
  snapshot) out=$(snapshot) || exit 1; log "snapshot $out" ;;
  send) send ;;
  both)
    out=$(sh "$ROOT/scripts/with_board_lock.sh" central_board_snapshot --wait 900 -- bash "$0" snapshot) || { log "FAIL: could not snapshot under the board lock: $out"; exit 1; }
    send ;;
  *) echo "usage: $0 [snapshot|send]" >&2; exit 2 ;;
esac
