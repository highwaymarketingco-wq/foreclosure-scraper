#!/bin/sh
# Detached resumable Bertie webtaxpay backfill loop (t_01f39a89).
# Start: nohup sh scripts/bertie_webtaxpay_loop.sh >/dev/null 2>&1 &
# Stop:  touch var/bertie_webtaxpay.stop   (or kill $(cat var/bertie_webtaxpay.pid)). Expires 2026-12-28.
cd "$(dirname "$0")/.." || exit 1
LOG=logs/bertie_webtaxpay.log; STOP=var/bertie_webtaxpay.stop; EXPIRY=1798434000
mkdir -p var logs; echo $$ > var/bertie_webtaxpay.pid; trap 'rm -f var/bertie_webtaxpay.pid' EXIT
echo "$(date) loop start pid $$" >> $LOG
n=0
while [ $n -lt 20 ]; do
  [ -e "$STOP" ] && { echo "$(date) stop file" >> $LOG; break; }
  [ "$(date +%s)" -ge "$EXPIRY" ] && { echo "$(date) expired" >> $LOG; break; }
  .venv/bin/python scripts/bertie_webtaxpay_apply.py run >> $LOG 2>&1; rc=$?
  echo "$(date) driver rc=$rc" >> $LOG
  [ $rc -eq 0 ] && break
  [ $rc -eq 2 ] && break
  n=$((n+1)); sleep 60
done
echo "$(date) loop end" >> $LOG
