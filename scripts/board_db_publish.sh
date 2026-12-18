#!/bin/sh
# Keep docs/ in step with the board database, then run a publish step, all under the board lock.
#
#   BOARD_DB=/home/opc/board.db sh scripts/board_db_publish.sh [--every MINUTES] [-- <command...>]
#
# WHY. With BOARD_DB set, writers change the database, not docs/. Anything that serves or copies
# docs/ (VM3's pages-assets snapshot, git checkpoints) sees no change until docs/ is exported
# again, and it keeps "succeeding" while it serves an ever older board. This is the one job that
# closes that gap:
#   1. takes the board lock (so nothing else rewrites docs/ while it runs; database writers do
#      not touch docs/, so they carry on),
#   2. exports the database to docs/ if it has writes docs/ lacks and the last export is at
#      least --every minutes old (default 60; 0 = whenever behind),
#   3. runs the command after -- (e.g. the asset snapshot), every run, but ONLY if the export
#      step did not fail, so a half-written or failed export is never published,
#   4. exits non-zero on any failure, with the reason in the log.
#
# Exit status: 75 when another job holds the board lock (try again next run), otherwise the
# first failing step's status, 0 when everything ran.
set -u
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
EVERY=60
while [ $# -gt 0 ]; do
  case "$1" in
    --every) EVERY="$2"; shift 2 ;;
    --) shift; break ;;
    *) echo "unexpected argument: $1 (put -- before the publish command)" >&2; exit 2 ;;
  esac
done
[ -n "${BOARD_DB:-}" ] || { echo "BOARD_DB is not set; nothing to export" >&2; exit 2; }
PY="${BOARD_DB_PYTHON:-$ROOT/.venv/bin/python3.12}"
[ -x "$PY" ] || PY="$ROOT/.venv/bin/python"

if [ $# -gt 0 ]; then
  exec sh "$ROOT/scripts/with_board_lock.sh" board_db_publish -- sh -c '
    "$1" "$2/scripts/board_db.py" export --if-stale "$3" || { echo "board_db_publish: export failed (rc=$?), not publishing" >&2; exit 1; }
    shift 3
    "$@"' board_db_publish "$PY" "$ROOT" "$EVERY" "$@"
else
  exec sh "$ROOT/scripts/with_board_lock.sh" board_db_publish -- \
    "$PY" "$ROOT/scripts/board_db.py" export --if-stale "$EVERY"
fi
