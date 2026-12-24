#!/usr/bin/env bash
# Safe replacement for the habitual `git fetch origin && git reset --hard origin/main`
# one-liner (2026-12-22). That command has been run directly, by hand, on this Mac's
# ONE shared main checkout across many sessions and months (to get "a clean, up-to-date
# base" before a big crawl) -- it is fine on a checkout nobody else writes to, but this
# checkout has several concurrent Claude sessions committing straight to main, with no
# lock around a plain `git commit`. On 2026-12-22 11:05:07 it discarded another session's
# just-made, not-yet-pushed commit (recovered by hand from the index only because someone
# happened to still have it there -- the next run would not be so lucky).
#
# THE RULE (tell every session this): never run `git fetch origin && git reset --hard
# origin/main` directly on this checkout. Run this script instead. It refuses -- prints
# why and exits 1, never touching HEAD -- when local main holds a commit origin does not
# have yet, instead of silently discarding it. Push (or `git pull --rebase`, if that
# commit's content truly belongs after origin's) and re-run this script.
#
# Run:  scripts/safe_sync_main.sh
set -uo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

if ! git fetch -q origin main; then
  echo "safe_sync_main: git fetch origin main failed -- not touching HEAD" >&2
  exit 1
fi

AHEAD="$(git rev-list --count origin/main..HEAD 2>/dev/null)"
if [ -z "$AHEAD" ]; then
  echo "safe_sync_main: could not compute how far ahead local main is -- not touching HEAD" >&2
  exit 1
fi

if [ "$AHEAD" -gt 0 ]; then
  echo "safe_sync_main: REFUSING -- local main is $AHEAD commit(s) ahead of origin/main." >&2
  echo "A reset here would discard them. Push first (git push origin main), or if that" >&2
  echo "commit truly belongs after whatever landed on origin, rebase it on first" >&2
  echo "(sh scripts/git_sync_no_stash.sh .). Not touching HEAD. The commit(s):" >&2
  git log --oneline origin/main..HEAD >&2
  exit 1
fi

# 2026-12-24: fast-forward only. A hard reset also throws away every UNCOMMITTED file in the
# tree (other jobs' ledgers in mid-save). A fast-forward moves only the files origin changed
# and refuses, touching nothing, when one of them has an uncommitted change here.
if ! git merge --ff-only --no-overwrite-ignore -q origin/main; then
  echo "safe_sync_main: REFUSING -- origin/main changed a file that has uncommitted changes here. Not touching the checkout." >&2
  exit 1
fi
echo "safe_sync_main: main is at origin/main ($(git rev-parse --short HEAD)); uncommitted files were left as they are"
