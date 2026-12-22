#!/bin/bash
# VM1: remove patch exports the Mac sync has already consumed. The sync moves a file into
# patch_export/synced/ after applying it; only files in synced/ are ever removed, and only once
# they have sat there for an hour (15 minutes when the disk has under 6GB free).
# Dry run unless --apply is given.
D=/home/opc/foreclosure-scraper/patch_export/synced
AGE=60
FREE_KB=$(df -k --output=avail "$D" 2>/dev/null | tail -1 | tr -d ' ')
[ "${FREE_KB:-99999999}" -lt 6291456 ] && AGE=15
MODE="${1:-dry-run}"
find "$D" -maxdepth 1 -type f -name "*.json" -cmin +$AGE -mmin +$AGE -printf "%s\n" \
  | awk -v m="$MODE" -v a="$AGE" '{s+=$1; n++} END{printf "%s (older than %d min): %d files, %.0f MB\n", m, a, n, s/1e6}'
[ "$MODE" = "--apply" ] && find "$D" -maxdepth 1 -type f -name "*.json" -cmin +$AGE -mmin +$AGE -delete
exit 0
