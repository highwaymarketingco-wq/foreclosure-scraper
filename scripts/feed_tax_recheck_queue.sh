#!/bin/bash
# Feed VM3's tax re-check queue from a Mac scoring pass. Run as the pass's wrap-up:
#
#   scripts/feed_tax_recheck_queue.sh <held-out file of the pass> [--dry-run]
#
# The pass (scripts/score_board_streaming.py --held-out FILE) keeps the stored score on rows whose
# "paid" or "not owed" tax verdict expired without a re-check, and lists them. Their true state is
# unknown until the verifier looks again. This appends their ledger keys to VM3's
# var/tax_recheck_keys.txt, which scripts/vm3_tax_lien_verify_loop.sh works through before its
# county sweep. Keys already queued are left out; Greenville keys are left out until the county's
# hold ends (bills not due until 15 January: a check before then says nothing) and written beside
# the held-out file. The queue file is backed up on VM3 first. Verdicts come back through the
# hourly ledger merge; rows change tier only at the next pass.
set -euo pipefail
HELD="${1:?usage: $0 <held-out jsonl> [--dry-run]}"; DRY="${2:-}"
VM="${TAX_RECHECK_VM:-opc@137.131.50.151}"; KEY="${TAX_RECHECK_SSH_KEY:-$HOME/.ssh/oracle_vm_correct}"
QUEUE="${TAX_RECHECK_QUEUE:-foreclosure-scraper/var/tax_recheck_keys.txt}"
NOT_BEFORE="${TAX_VERIFY_GREENVILLE_NOT_BEFORE:-2027-01-16}"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"; OUT="${HELD%.jsonl}"; STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
"$ROOT/.venv/bin/python" - "$HELD" "$OUT" "$NOT_BEFORE" <<'PY'
import json, sys
from datetime import date
held, out, not_before = sys.argv[1], sys.argv[2], sys.argv[3]
hold_greenville = date.today().isoformat() < not_before
keys, later, seen = [], [], set()
for line in open(held):
    d = json.loads(line)
    if "expired" not in str(d.get("reason")):
        continue
    k = d.get("ledger_key") or d.get("key")
    if not k or k in seen:
        continue
    seen.add(k)
    gv = "greenville" in str(d.get("source")) or str(d.get("key", "")).lower().startswith("parcel:sc:greenville")
    (later if gv and hold_greenville else keys).append(k)
open(out + ".recheck_keys.txt", "w").write("".join(k + "\n" for k in keys))
open(out + ".recheck_keys_greenville_held.txt", "w").write("".join(k + "\n" for k in later))
print(f"held for an expired verdict: {len(seen)} keys; to queue {len(keys)}; Greenville held until {not_before}: {len(later)}")
PY
[ -s "$OUT.recheck_keys.txt" ] || { echo "nothing to queue"; exit 0; }
[ "$DRY" = "--dry-run" ] && { echo "dry run: nothing sent"; exit 0; }
scp -q -i "$KEY" -o ConnectTimeout=10 "$OUT.recheck_keys.txt" "$VM:/tmp/recheck_keys_$STAMP.txt"
timeout 60 ssh -i "$KEY" -o ConnectTimeout=10 "$VM" "set -e; q=\$HOME/$QUEUE; touch \$q; cp -p \$q \$q.bak_$STAMP; \
  sort -u \$q > /tmp/q.old.$STAMP; sort -u /tmp/recheck_keys_$STAMP.txt | comm -23 - /tmp/q.old.$STAMP > /tmp/q.add.$STAMP; \
  cat /tmp/q.add.$STAMP >> \$q; echo \"appended \$(wc -l < /tmp/q.add.$STAMP) new keys; queue now \$(wc -l < \$q); backup \$q.bak_$STAMP\""
