#!/bin/bash
# Mac only. Fetch finished VM batches, filter them, append new rows to the Mac board.
# VM addresses come from ~/.config/pull_hosts.env (VM2=user@host, VM3=user@host), never the repo.
set -eu
cd "$(dirname "$0")/../.."
B=data/pull_2026-12; K=$HOME/.ssh/oracle_vm_correct
. "$HOME/.config/pull_hosts.env"
mkdir -p "${B:?}"
mkdir /tmp/pull_collect.lock 2>/dev/null || exit 0
trap 'rmdir /tmp/pull_collect.lock' EXIT
for pair in "vm2 $VM2" "vm3 $VM3"; do
  set -- $pair; mkdir -p "$B/$1"
  rm -f "${B:?}/${1:?}.failed"
  rsync -a -e "ssh -i $K -o BatchMode=yes" "$2:pull/out/" "$B/$1/" || { echo "$1 pull failed"; touch "$B/$1.failed"; }
  ssh -i "$K" -o BatchMode=yes "$2" 'cat pull/rest.txt 2>/dev/null' >> "$B/rest.txt" || true
done
touch "$B/rest.txt"; sort -u -o "$B/rest.txt" "$B/rest.txt"
for h in "$VM2" "$VM3"; do scp -q -i "$K" "$B/rest.txt" "$h:pull/rest.txt" || true; done
.venv/bin/python scripts/pull/to_rows.py "$B/rows.json" "$B/rows.dirs"
[ -s "$B/rows.dirs" ] || exit 0
BOARD_DB=$PWD/board.db BOARD_APPEND_ALLOW_LARGE=1 NO_BROWSER_NO_SOLVER=1 .venv/bin/python scripts/run_scoped_scrapers.py \
  --load-json "$B/rows.json" --apply --no-board > "$B/apply_last.log" 2>&1
grep -E '^APPLIED' "$B/apply_last.log"
while IFS= read -r d || [ -n "$d" ]; do
  case $d in "STEALTH "*) printf %s "${d#STEALTH }" > "$B/stealth_applied";; *) date -u +%FT%TZ > "$d/applied";; esac
done < "$B/rows.dirs"
