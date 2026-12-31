#!/bin/bash
# Mac only. Fetch finished VM batches, filter them, append new rows to the Mac board, then
# (post.py) refresh the rows already there and enrich the newly landed ones.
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
  ssh -i "$K" -o BatchMode=yes "$2" 'if [ -f pull/rest.txt ]; then cat pull/rest.txt; fi' >> "$B/rest.txt" \
    || echo "$1 rest list read failed"
  # payer names stay private: the VM keeps them under data/ (never published), copied back here
  mkdir -p "data/payment_history/$1" && chmod 700 data/payment_history "data/payment_history/$1"
  rsync -a -e "ssh -i $K -o BatchMode=yes" "$2:pull/code/data/payment_history/" "data/payment_history/$1/" \
    2>/dev/null || true    # the directory does not exist until a lane has read a payment
done
touch "$B/rest.txt"; sort -u -o "$B/rest.txt" "$B/rest.txt"
# Append only the missing lines on the VM. Never rewrite its list: a lane may be adding a refusal to it,
# and a failed read above would otherwise drop that VM's refusals.
for h in "$VM2" "$VM3"; do
  ssh -i "$K" -o BatchMode=yes "$h" 'touch pull/rest.txt; while IFS= read -r s; do
    [ -z "$s" ] || grep -qxF -- "$s" pull/rest.txt || printf "%s\n" "$s" >> pull/rest.txt
  done' < "$B/rest.txt" || echo "rest list push failed"
done
.venv/bin/python scripts/pull/to_rows.py "$B/rows.json" "$B/rows.dirs"
if [ -s "$B/rows.dirs" ]; then
  BOARD_DB=$PWD/board.db BOARD_APPEND_ALLOW_LARGE=1 NO_BROWSER_NO_SOLVER=1 .venv/bin/python scripts/run_scoped_scrapers.py \
    --load-json "$B/rows.json" --apply --no-board > "$B/apply_last.log" 2>&1
  grep -E '^APPLIED' "$B/apply_last.log"
  while IFS= read -r d || [ -n "$d" ]; do
    case $d in "STEALTH "*) printf %s "${d#STEALTH }" > "$B/stealth_applied";; *) date -u +%FT%TZ > "$d/applied";; esac
  done < "$B/rows.dirs"
fi
# dated copy of each raw tax roll (rule 39), picked up by backup_local_state.sh
.venv/bin/python scripts/snapshot_tax_rolls.py --apply > "$B/snapshot_last.log" 2>&1 || echo "roll snapshot failed (retried next round)"
# Also with nothing new to append: a refresh or an enrichment left over from an earlier round.
BOARD_DB=$PWD/board.db .venv/bin/python scripts/pull/post.py --apply || echo "post step failed (retried next round)"
