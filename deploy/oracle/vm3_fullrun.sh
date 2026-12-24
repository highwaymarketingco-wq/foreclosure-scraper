#!/usr/bin/env bash
# Staged full run on VM3, in its own clone (never the live checkout): merge the scraped batches
# into a copy of the board, enrich, score, and stop before publish. No browser, no CAPTCHA
# solver, no git fetch, commit or push. Publish from the Mac after review.
#
#   RUN_PIN_COMMIT=<sha> HANDOFF_FILE=<batchA/stealth_leads>:<batchB/stealth_leads> \
#     setsid nohup bash deploy/oracle/vm3_fullrun.sh >/dev/null 2>&1 < /dev/null &
#
# Refuses unless: this is not ~/foreclosure-scraper; HEAD is the pin and clean; BOARD_DB (or
# .board_db_path) points inside this directory; every batch in HANDOFF_FILE exists; the pre-run
# gate passes with run_profile_vm3_fullrun.json; disk and reference data pass their preflights.
# Stop every other board job and crons on VM3 first (stage 3 of the plan).
set -uo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd -P)"
cd "$ROOT"
export PATH="$HOME/.local/bin:$PATH"
die() { echo "vm3_fullrun: $* -- not starting" >&2; exit 1; }

[[ "$ROOT" != "$(cd "$HOME/foreclosure-scraper" 2>/dev/null && pwd -P)" ]] || die "this is the live checkout"
PIN="${RUN_PIN_COMMIT:-}"
[[ -n "$PIN" && "$(git rev-parse HEAD)" == "$(git rev-parse "$PIN^{commit}" 2>/dev/null)" ]] || die "HEAD is not RUN_PIN_COMMIT"
[[ -z "$(git status --porcelain --untracked-files=no -- src scripts deploy)" ]] || die "code differs from the pin"
DB="${BOARD_DB:-$(cat .board_db_path 2>/dev/null)}"
[[ -f "$DB" && "$(cd "$(dirname "$DB")" && pwd -P)/" == "$ROOT/"* ]] || die "BOARD_DB must be a file inside $ROOT (got '$DB')"
[[ -n "${HANDOFF_FILE:-}" ]] || die "HANDOFF_FILE is not set"
IFS=':' read -r -a BATCHES <<<"$HANDOFF_FILE"
for b in "${BATCHES[@]}"; do [[ -e "$b" ]] || die "batch not found: $b"; done

mkdir -p logs
STAMP="$(date +%Y%m%dT%H%M%S)"
LOG="$ROOT/logs/vm3-fullrun-$STAMP.log"
MEMLOG="$ROOT/logs/vm3-fullrun-$STAMP.mem.log"
. "$ROOT/deploy/oracle/vm_lib.sh"
vm_load_env "$LOG"

# ---- overrides on vm_lib's defaults -------------------------------------------------------------
unset GOOGLE_SERVICE_ACCOUNT_JSON SHEET_ID GMAIL_APP_PASSWORD     # no Sheet export, no email
unset ASSESSOR_CARD_ON ROD_ENRICH_ON GRANDFATHER_CARRIED SOS_AGENT SC_SOS_ENTITY GOOGLE_MAPS_API_KEY
unset FORECLOSURE_STREETVIEW
export NO_BROWSER_NO_SOLVER=1
export BOARD_DB="$DB"
export FORECLOSURE_ROLE=all
export FORECLOSURE_ONLY_SOURCES=national.stealth_handoff
export HANDOFF_STALE_HOURS="${HANDOFF_STALE_HOURS:-240}"
export FULLRUN_STOP_BEFORE_PUBLISH=1
export BOARD_PRIOR_MERGE_ALLOW_LARGE=1
export FORECLOSURE_CHECKPOINT_MAX_AGE_H="${FORECLOSURE_CHECKPOINT_MAX_AGE_H:-168}"
export SKIP_TRACE_PROVIDER=none
export ZESTIMATE_MAX_PER_RUN=0
export COURT_RECORDS_OFF=1 CASE_DETAIL_OFF=1 NC_CASE_STATUS_OFF=1 COURT_BID_OFF=1 SOS_DISSOLUTION_OFF=1
export FORECLOSURE_GASTON_ROD=0 FORECLOSURE_DOT_OCR=0 FORECLOSURE_NC_DIVORCE=0 FORECLOSURE_SPARTANBURG_ROD=0
export FORECLOSURE_NC_HARRIS_ROD=0 FORECLOSURE_NC_HARRIS_MARRIAGE=0 FORECLOSURE_NC_LOGAN_BLAZOR_ROD=0
export FORECLOSURE_NC_LOGAN_REMOTE_ROD=0 FORECLOSURE_NC_LOGAN_REMOTE_MARRIAGE=0 FORECLOSURE_NC_LOGAN_BLAZOR_MARRIAGE=0
export RUN_KILL_TOTAL_MB="${RUN_KILL_TOTAL_MB:-84000}" RUN_KILL_AVAIL_MB="${RUN_KILL_AVAIL_MB:-2000}"

vm_board_job_active && die "another board run is active"
uv sync --frozen >>"$LOG" 2>&1 || die "uv sync failed (see $LOG)"
uv run python scripts/prerun_gate.py --pin "$PIN" --checkpoint data/checkpoint \
  --profile deploy/oracle/run_profile_vm3_fullrun.json 2>&1 | tee -a "$LOG" || die "pre-run gate failed"
vm_preflight_disk "$LOG" "${RUN_MIN_FREE_MB:-61440}" "seed, checkpoints and write at 1M rows" || die "disk"
vm_preflight_refdata "$LOG" || die "reference data not ready"

vm_run_watched "$LOG" "$MEMLOG" RUN uv run python -m foreclosure_scraper
echo "==> exit=$VM_RC (stops before publish; nothing committed or pushed) $(date)" | tee -a "$LOG"
vm_report_swallowed "$LOG"
exit "$VM_RC"
