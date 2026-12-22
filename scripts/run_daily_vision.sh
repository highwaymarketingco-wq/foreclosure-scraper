#!/usr/bin/env bash
# Daily incremental Gemini Vision pass.
#
# The weekly crawl (run_local.sh) refreshes the data; this fills in AI
# condition-analysis on the un-scored listings each day, up to whatever free
# Gemini quota allows that day. Over the week, coverage builds up. Then it
# republishes the dashboard. Free — uses the rotating Gemini keys in .secrets/.
set -uo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
SECRETS="$ROOT/.secrets"
mkdir -p "$ROOT/logs"
LOG="$ROOT/logs/daily-vision-$(date +%Y%m%dT%H%M%S).log"

# launchd hands a job a minimal PATH; dailycourt failed 31 days running on "uv: command not found"
# and nobody was told (audit O10/O12). Set it, and fail loudly if uv is still missing.
export PATH="$HOME/.local/bin:/opt/homebrew/bin:$PATH"

. "$ROOT/scripts/job_event.sh"
. "$ROOT/scripts/board_lock.sh"
. "$ROOT/scripts/board_payload.sh"
. "$ROOT/scripts/publish_helper.sh"
JOB_EVENT_ROOT="$ROOT"
job_event_begin dailyvision
# One trap for the whole job: an exit that never reported an outcome is recorded as failed
# (a killed run, on 8/27, 9/7, 9/10 and 9/17, left no trace at all). Neither phase below is
# pre-acquired by this wrapper any more (2026-12-22, see below), so there is nothing here
# for the trap to release.
trap 'job_event_finalize' EXIT INT TERM

if ! command -v uv >/dev/null 2>&1; then
  echo "==> uv not found on PATH ($PATH) - cannot run daily-vision." | tee -a "$LOG"
  job_event_end failed "" "uv_not_found"; exit 127
fi

# THE Tue/Fri SKIP THAT WAS HERE IS GONE (audit O2). It read FULL_RUN_DAYS="2 5" and exited 0
# "because the weekly run_local.sh handles today", but the weekly job is a popup that does
# nothing unless a human answers it within two hours (and it wrote no log), so Tue and Fri
# refreshed NOTHING: 6 dead days since 8/29. A real full run_local.sh crawl (which still
# holds the board lock for its own genuine 15-57h exclusive span) does not need a skip
# here to stay safe from this job any more either: daily_api_refresh.py's/patch_vision_
# gemini.py's own short final-write locks (below) simply wait and defer if it is busy, so
# the skip bought no safety either way and cost two refreshes a week.

# NO WRAPPER-LEVEL BOARD LOCK HERE ANY MORE (2026-12-22). This used to
# board_lock_acquire() the WHOLE job up front (90 min wait) so neither phase below would
# race another board writer -- needed back when both daily_api_refresh.py and
# patch_vision_gemini.py did load_board() -> mutate -> write_artifact(), a real multi-
# minutes-to-hours exclusive span. On 2026-08-10 the lack of exactly this guard let this
# job's 09:33 board get written back at 13:36, reverting the noon lrcpwa pass's 1,064
# resolved parcels, 343 county values and 410 absentee tags -- the original reason this
# existed.
#
# Both scripts have since moved off that pattern: patch_vision_gemini.py's 2026-09-30
# streaming rewrite, and daily_api_refresh.py's 2026-12-22 one (see its own module
# docstring), each now take their OWN short board_lock() only around their final,
# indexed patch_existing_rows()/append_new_rows() write -- no exclusive hold needed at
# all once board.db routes it (web_artifact.patch_existing_rows()'s own "board_db route:
# indexed UPDATEs, no board lock needed" branch). A wrapper-level pre-acquire now only
# adds a needless up-front wait (DAILY_LOCK_WAIT was 90 min) before either phase's
# network calls could even start -- exactly the "must never be skipped for a quarter"
# failure job_events.jsonl showed (24 of 86 recorded runs were skipped_lock, never
# reaching daily_api_refresh.py's own fetch phase at all). Each phase below now waits
# briefly and defers its OWN short write if the board is briefly busy (see
# daily_api_refresh.py's board_lock(..., wait=300.0) and patch_vision_gemini.py's own),
# and logs a clear, grep-able reason either way -- see the RESULT: line check below.

# Local Ollama removed (redundant vs the 4 cloud pools; too slow/weak on 8GB).
# Re-enable by installing Ollama + `ollama pull qwen2.5vl:3b` and unsetting this.
export VISION_USE_OLLAMA=0

# Load every free vision credential present. The vision pool uses ALL of them
# (each Gemini key = one project's free quota; GitHub Models + Groq + local
# Ollama are separate free pools) and rotates across them.
load() { [[ -f "$2" ]] && export "$1"="$(cat "$2")"; }
load GEMINI_API_KEY   "$SECRETS/gemini_api_key.txt"
for i in $(seq 1 60); do load "GEMINI_API_KEY_$i" "$SECRETS/gemini_api_key_$i.txt"; done

# GitHub Models (free) — prefer a saved token, else fall back to the gh CLI.
load GITHUB_MODELS_TOKEN "$SECRETS/github_models_token.txt"
[[ -z "${GITHUB_MODELS_TOKEN:-}" ]] && export GITHUB_MODELS_TOKEN="$(gh auth token 2>/dev/null || true)"
# Groq (free) — optional, only if a key is dropped in.
load GROQ_API_KEY "$SECRETS/groq_api_key.txt"
# More free API pools — each activates only if its key file exists.
load OPENROUTER_API_KEY    "$SECRETS/openrouter_api_key.txt"
load MISTRAL_API_KEY       "$SECRETS/mistral_api_key.txt"
load CLOUDFLARE_API_TOKEN  "$SECRETS/cloudflare_api_token.txt"
load CLOUDFLARE_ACCOUNT_ID "$SECRETS/cloudflare_account_id.txt"
# NVIDIA NIM (free) — one key, many vision models (each its own ~40 RPM lane).
load NVIDIA_API_KEY        "$SECRETS/nvidia_api_key.txt"
# Anthropic (paid top-up, see VISION_INCLUDE_ANTHROPIC below) — launchd/cron give this
# script a minimal environment, not the user's shell, so .env is never sourced here;
# every other credential above is loaded explicitly for the same reason (see the
# Gemini dotenv-silently-dead incident this pattern already exists to avoid).
load ANTHROPIC_API_KEY     "$SECRETS/anthropic_api_key.txt"

export VISION_PROVIDER=gemini
# 2026-11-19: added Claude (Anthropic) to the pool as a PAID top-up, not a
# replacement -- _build_backends() in enrichment_vision.py only adds Anthropic
# when the free pool is empty UNLESS VISION_INCLUDE_ANTHROPIC=1, in which case
# it joins the SAME shared queue as every free backend and only picks up
# listings the free lanes haven't already claimed (it competes for the tail,
# never duplicates work). The user has a $200/mo Anthropic budget that covers
# vision usage. VISION_MAX_SPEND_USD is enrichment_vision.py's own built-in
# running-total $ guard on the Anthropic path ONLY (free backends cost it
# nothing regardless): $5/day leaves large headroom in $200/mo even run every
# day, while being enough to meaningfully help on a day like today's, where
# Gemini's free tier is 503-ing under high demand and the free pool alone
# would otherwise sit idle waiting out cooldowns. Model stays the default
# claude-haiku-4-5 ($1/$5 per Mtok in/out) -- already the cost-matched choice
# for this grading task (see ANTHROPIC_VISION_MODEL's own comment above).
export VISION_INCLUDE_ANTHROPIC="${VISION_INCLUDE_ANTHROPIC:-1}"
export VISION_MAX_SPEND_USD="${VISION_MAX_SPEND_USD:-5}"
# Let the free DAILY QUOTA (and the 4h wall clock below) be the limiter, not an
# arbitrary count. 1500 was NOT letting quota be the limiter: every recent pass
# drained its 1500 and exited with unscored_remaining=0 in 5-17 minutes out of a
# 4-hour budget (logs/daily-vision-*.log: 972 scored in 999s, 976 in 1006s, 956
# in 991s). 6000 was raised for the same reason on 2026-07: measured 2026-08-07,
# the eligible-and-unscored backlog is 9,326 (board has grown since 6000 was
# set), so 6000 was ITSELF now the arbitrary limiter it was raised to eliminate.
# 15000 comfortably clears today's backlog with room for board growth; quota/
# time remain the real stop, same as the 6000->1500 change.
export VISION_MAX_LISTINGS="${VISION_MAX_LISTINGS:-15000}"
export VISION_INTER_CALL_DELAY="${VISION_INTER_CALL_DELAY:-4}"
# Free-tier 429s are usually PER-MINUTE rate limits, not daily exhaustion. Keep a
# rate-limited backend cooling-down-and-retrying instead of retiring it after 2
# strikes (which used to kill the whole 9-key Gemini fleet in ~2 min). High strike
# tolerance + a cooldown that outlasts the 1-min window keeps the pool alive so it
# scores steadily whenever quota frees up.
export VISION_BACKEND_STRIKES="${VISION_BACKEND_STRIKES:-10}"
export VISION_BACKEND_COOLDOWN="${VISION_BACKEND_COOLDOWN:-70}"
# High error-rate early stop (2026-12-22): if 85%+ of calls across every backend are
# failing once at least 20 have been attempted, end the pass instead of grinding
# through the rest of the queue against a dead/overloaded provider (today's 503-storm
# incident: 143 errors before a manual kill at 19 minutes). _YieldMonitor's rules
# above need a 15-20 minute window to fire; this one can fire within the first few
# heartbeats. VISION_ERROR_RATE_STOP=0 disables it. See enrichment_vision._ErrorRateMonitor.
export VISION_ERROR_RATE_STOP="${VISION_ERROR_RATE_STOP:-1}"
export VISION_MAX_ERROR_RATE="${VISION_MAX_ERROR_RATE:-0.85}"
export VISION_ERROR_RATE_MIN_ATTEMPTS="${VISION_ERROR_RATE_MIN_ATTEMPTS:-20}"
# Wall-clock cap so a slow local-Ollama floor pass can't run into the next
# scheduled job (which the lock above would otherwise make skip). 4h.
# 90 MINUTES, not 4 hours (audit O6): vision scored 371 to 759 listings a day while holding the
# lock 3h51m to 5h55m (live_workers collapses from 21 to 1 within ~40 minutes on every run), which
# is why lrcpwa and SOS skipped on most days. patch_vision_gemini.py also stops early when
# scored/hour falls under 100 (VISION_MIN_SCORED_PER_HOUR) and enrichment_vision stops when the
# worker pool stays at 2 or fewer for 15 minutes (VISION_YIELD_LIVE_MIN / VISION_YIELD_LIVE_S).
export VISION_MAX_SECONDS="${VISION_MAX_SECONDS:-5400}"
export PYTHONUNBUFFERED=1

# Daily API refresh FIRST: re-pull the browserless JSON sources (Fannie REO, Freddie,
# VA, USDA, foreclosure.com, SC Public Index's Charleston lane, ...; national.hud_homestore
# permanently excluded, owner 2026-12-22) and stamp freshness (last_seen / no_longer_listed),
# so day-old REO that has sold drops out and its deep-link stops 404'ing, and fresh
# inventory appears. Runs before vision so vision scores the now-current set. Non-fatal: if
# it fails we still run vision on yesterday's data.
echo "==> daily api refresh (fresh Fannie/REO links, kills 404s) $(date)" | tee -a "$LOG"
API_START_LINE=$(wc -l < "$LOG" | tr -d ' ')
job_run "${API_TIMEOUT:-5400}" uv run python scripts/daily_api_refresh.py >>"$LOG" 2>&1
API_RC=$JOB_RUN_RC
FAIL_NOTE=""
if [ "$API_RC" -ne 0 ]; then
  echo "==> !! api refresh FAILED rc=$API_RC (continuing to vision on existing data)" | tee -a "$LOG"
  FAIL_NOTE="api_rc=$API_RC"
fi
# Fail LOUDLY when the run-level error-rate guard aborted, or the final short write was
# deferred (board busy) or never happened. daily_api_refresh.py's own RESULT: line is the
# evidence (see its module docstring) -- these replace the pre-2026-12-22 checks for
# "COUNT GUARD"/"SCORE_BOARD_FAILED"/"carryover (fresh<", none of which the rewritten
# script prints any more (it no longer re-scores or carries a flat MISS_LIMIT).
API_LOG=$(tail -n +"$((API_START_LINE + 1))" "$LOG")
RESULT_LINE=$(printf '%s\n' "$API_LOG" | grep "^RESULT:" | tail -1)
if printf '%s\n' "$RESULT_LINE" | grep -q "^RESULT: aborted"; then
  echo "==> !! $RESULT_LINE" | tee -a "$LOG"
  FAIL_NOTE="$FAIL_NOTE $(printf '%s\n' "$RESULT_LINE" | grep -o 'reason=[a-z_]*')"
elif printf '%s\n' "$RESULT_LINE" | grep -q "^RESULT: deferred"; then
  echo "==> $RESULT_LINE (not a failure -- board was briefly busy; freshness data recomputes next run)" | tee -a "$LOG"
elif [ -z "$RESULT_LINE" ] && [ "$API_RC" -eq 0 ]; then
  echo "==> !! api refresh exited 0 but printed no RESULT: line -- treat as unexplained" | tee -a "$LOG"
  FAIL_NOTE="$FAIL_NOTE no_result_line"
fi

echo "==> daily vision $(date)" | tee -a "$LOG"
# FOUND 2026-11-23: every run for at least 4 days straight (11/19, 11/21-23) exited 2 --
# patch_vision_gemini.py's own write hit BoardLoadTooLarge (the board passed its patch-size
# ceiling) and correctly cached the already-computed results instead of losing them
# (logs/vision_pending_patches.json), but with no override set here, NOTHING ever actually
# landed on the board -- the cache just grew (3,281 patches, real paid Gemini/Anthropic vision
# API spend, by the time this was found and manually drained). Same fix already applied to
# run_comps_sweep.sh/the other board-size-ceiling producers this session.
export BOARD_PATCH_ALLOW_LARGE=1
job_run "${VISION_JOB_TIMEOUT:-9000}" uv run python scripts/patch_vision_gemini.py >>"$LOG" 2>&1
RC=$JOB_RUN_RC
echo "==> exit=$RC $(date)" | tee -a "$LOG"
[ "$RC" -ne 0 ] && FAIL_NOTE="$FAIL_NOTE vision_rc=$RC"

# Lock already released above, before vision ran (audit O7: push happens after release
# either way, so a stalled push still can't hold the board for every other job).
PUSH_FAILED=0
AHEAD=$(git -C "$ROOT" rev-list --count origin/main..HEAD 2>/dev/null || echo 0)
if [ "${AHEAD:-0}" -gt 0 ]; then
  if publish_push "$ROOT" >>"$LOG" 2>&1; then
    echo "==> pushed" | tee -a "$LOG"
  else
    echo "==> !! PUSH FAILED - the commit stays local; the next publisher carries it: $PUBLISH_PUSH_OUT" | tee -a "$LOG"
    PUSH_FAILED=1
  fi
fi
if grep -q "PUBLISH_PUSH_FAILED" <(tail -n +"$((API_START_LINE + 1))" "$LOG"); then PUSH_FAILED=1; fi

if [ -n "$FAIL_NOTE" ]; then
  osascript -e "display notification \"daily vision: $FAIL_NOTE (see logs/dailyvision.out.log)\" with title \"Foreclosure engine\"" >/dev/null 2>&1
  job_event_end failed "" "$FAIL_NOTE"
  FINAL_RC=${RC}; [ "$FINAL_RC" -eq 0 ] && FINAL_RC=4
elif [ "$PUSH_FAILED" = "1" ]; then
  job_event_end push_failed
  FINAL_RC=$RC
else
  job_event_end ok
  FINAL_RC=$RC
fi

# Keep 14 most recent daily-vision logs.
ls -1t "$ROOT"/logs/daily-vision-*.log 2>/dev/null | tail -n +15 | xargs rm -f 2>/dev/null || true
exit $FINAL_RC
