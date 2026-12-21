#!/bin/sh
# Repeatable end-to-end transfer of rows that exist on a VM's board but never reached the
# Mac at all -- the append-shaped half of the 2026-12-21 three-way reconciliation (owner
# request via peer session). sync_vm_patch_exports.py (PATCH_EXPORT_DIR) already closes the
# other half (updates to rows BOTH sides already have); it has no equivalent for a row that
# is brand new on one side, because append_new_rows() has no PATCH_EXPORT_DIR-style export
# side-channel (see reconcile_board_sources.py's and export_stranded_rows.py's docstrings).
#
# Five steps, each read-only until the very last one:
#   1. fingerprint the Mac's own board (scripts/reconcile_board_sources.py fingerprint)
#   2. copy that fingerprint to the VM
#   3. on the VM, export rows whose dedupe_key is not in the Mac's fingerprint
#      (scripts/export_stranded_rows.py) -- read-only against the VM's board
#   4. copy the export back to the Mac
#   5. apply it on the Mac under board_lock() via apply_exported_listings.py, which
#      independently re-checks every candidate against the Mac's CURRENT board by full
#      identity signature (not just dedupe_key) before writing anything -- additive-only by
#      construction, so a stale fingerprint only costs a wasted scan, never a duplicate.
#
# Usage:
#   scripts/sync_vm_stranded_rows.sh <vm-host> [ssh-key] [vm-repo-dir]
#
# Example (the VM1 run this script replays):
#   scripts/sync_vm_stranded_rows.sh opc@129.146.168.104 ~/.ssh/oracle_vm_correct \
#       /home/opc/foreclosure-scraper
#
# Recommended cron line (NOT installed by this script -- report it, let the owner decide):
#   15 */6 * * * cd /Users/cashhigh/foreclosure-scraper && \
#     scripts/sync_vm_stranded_rows.sh opc@129.146.168.104 ~/.ssh/oracle_vm_correct \
#     /home/opc/foreclosure-scraper >> logs/sync_vm1_stranded_rows_cron.log 2>&1
set -eu

VM_HOST="${1:?usage: sync_vm_stranded_rows.sh <vm-host> [ssh-key] [vm-repo-dir]}"
SSH_KEY="${2:-$HOME/.ssh/oracle_vm_correct}"
VM_REPO="${3:-/home/opc/foreclosure-scraper}"

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

STAMP="$(date +%s)"
MAC_FP="/tmp/stranded_sync_mac_fp_${STAMP}.jsonl"
VM_FP="/tmp/stranded_sync_mac_fp_${STAMP}.jsonl"
VM_OUT="/tmp/stranded_sync_export_${STAMP}.json"
MAC_OUT="/tmp/stranded_sync_export_${STAMP}.json"

echo "[1/5] fingerprinting this board..."
.venv/bin/python3.12 scripts/reconcile_board_sources.py fingerprint --docs docs --out "$MAC_FP"

echo "[2/5] copying fingerprint to $VM_HOST..."
scp -i "$SSH_KEY" -o BatchMode=yes "$MAC_FP" "$VM_HOST:$VM_FP"

echo "[3/5] exporting stranded rows on $VM_HOST (read-only there)..."
ssh -i "$SSH_KEY" -o BatchMode=yes "$VM_HOST" \
  "cd $VM_REPO && .venv/bin/python3.12 scripts/export_stranded_rows.py --docs docs --reference $VM_FP --out $VM_OUT"

echo "[4/5] copying the export back..."
scp -i "$SSH_KEY" -o BatchMode=yes "$VM_HOST:$VM_OUT" "$MAC_OUT"

echo "[5/5] applying under board_lock() (additive-only; a stale fingerprint just wastes a scan)..."
BOARD_APPEND_ALLOW_LARGE=1 scripts/with_board_lock.sh "sync_vm_stranded_rows_${STAMP}" --wait 3600 -- \
  .venv/bin/python3.12 scripts/apply_exported_listings.py "$MAC_OUT" --allow-large

echo "verifying..."
.venv/bin/python3.12 scripts/board_manifest.py --verify

rm -f "$MAC_FP" "$MAC_OUT"
ssh -i "$SSH_KEY" -o BatchMode=yes "$VM_HOST" "rm -f $VM_FP $VM_OUT" || true
echo "done."
