#!/bin/bash
# Remove patch exports the Mac sync has already consumed (it moves them into synced/ after
# applying) and that were moved there more than an hour ago. Dry run unless --apply is given.
D=/home/opc/foreclosure-scraper/patch_export/synced
find "$D" -maxdepth 1 -type f -name "*.json" -cmin +60 -mmin +60 -printf "%s\n" | awk -v m="${1:-dry-run}" "{s+=\$1; n++} END{printf \"%s: %d files, %.0f MB\n\", m, n, s/1e6}"
[ "${1:-}" = "--apply" ] && find "$D" -maxdepth 1 -type f -name "*.json" -cmin +60 -mmin +60 -delete
