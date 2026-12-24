#!/bin/sh
# Bring a checkout's main up to origin/main WITHOUT stashing, rebasing or resetting it.
#
#   sh scripts/git_sync_no_stash.sh <repo-root> [--no-fetch]
#   exit 0  up to date, fast-forwarded, or merged (one line on stdout says which)
#   exit 1  skipped: nothing was touched; the reason is printed and appended to
#           <repo-root>/logs/publish_sync_alerts.log. The local commit stays local and a
#           later publish carries it.
#
# WHY (2026-12-24). Every publisher used `git pull --rebase --autostash` (or `rebase
# --autostash`) on the shared checkout. At 12:04 that day one of them stashed 103 uncommitted
# files that belonged to other running jobs (98 verification ledgers), and the pop conflicted.
# A stash takes every dirty file in the tree, whoever is writing it, and puts it back only if
# nothing goes wrong. A sweep saving its ledger in that window loses answers.
#
# HOW. Uncommitted files are never moved:
#   * behind only: `git merge --ff-only origin/main`. Git updates just the files origin
#     changed and refuses, touching nothing, if one of them has an uncommitted change here.
#   * diverged: the merge of HEAD and origin/main is computed in the object store
#     (`git merge-tree --write-tree`, no working tree involved) and recorded as a merge
#     commit; the checkout then fast-forwards to it, under the same refusal rule.
#   * a real conflict, a dirty file origin also changed, a branch other than main, or a
#     rebase/merge already in progress: skip and alert.
set -u
ROOT="${1:?usage: git_sync_no_stash.sh <repo-root> [--no-fetch]}"
NOFETCH="${2:-}"
g() { git -C "$ROOT" "$@"; }

alert() {
  mkdir -p "$ROOT/logs" 2>/dev/null
  { printf '%s %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$1" >> "$ROOT/logs/publish_sync_alerts.log"; } 2>/dev/null
  echo "skipped: $1"
  exit 1
}

if [ "$NOFETCH" != "--no-fetch" ]; then
  _t="${GIT_SYNC_FETCH_TIMEOUT:-300}"
  if [ -f "$ROOT/scripts/run_timeout.pl" ] && [ -x /usr/bin/perl ]; then
    /usr/bin/perl "$ROOT/scripts/run_timeout.pl" "$_t" git -C "$ROOT" fetch -q origin main >/dev/null 2>&1 \
      || alert "git fetch origin main failed"
  else
    g fetch -q origin main >/dev/null 2>&1 || alert "git fetch origin main failed"
  fi
fi

GITDIR="$(g rev-parse --absolute-git-dir 2>/dev/null)" || alert "not a git checkout: $ROOT"
for d in rebase-merge rebase-apply MERGE_HEAD CHERRY_PICK_HEAD; do
  [ -e "$GITDIR/$d" ] && alert "a rebase or merge is already in progress ($d); leaving the checkout alone"
done
[ "$(g symbolic-ref --short -q HEAD)" = "main" ] || alert "checkout is not on main; leaving it alone"

# Resolve both ends ONCE. Another job may commit, or a fetch may land, while this runs: the
# merge below must be built from exactly the two commits it names as parents, and the final
# fast-forward then refuses by itself if HEAD moved in the meantime.
H="$(g rev-parse --verify -q HEAD)" || alert "cannot read HEAD"
O="$(g rev-parse --verify -q origin/main)" || alert "cannot read origin/main"
BEHIND="$(g rev-list --count "$H..$O" 2>/dev/null)" || alert "cannot compare with origin/main"
AHEAD="$(g rev-list --count "$O..$H" 2>/dev/null)" || alert "cannot compare with origin/main"
if [ "$BEHIND" = "0" ]; then
  echo "up to date (ahead $AHEAD)"
  exit 0
fi

if [ "$AHEAD" = "0" ]; then
  TARGET="$O"
  WHAT="fast-forwarded $BEHIND commit(s)"
else
  # merge-tree writes nothing to the working tree. Exit 1 = conflict; anything else non-zero
  # = it could not run (git older than 2.38, unrelated histories).
  TREE_OUT="$(g merge-tree --write-tree "$H" "$O" 2>&1)"; MT=$?
  [ "$MT" = "1" ] && alert "local main ($AHEAD ahead) and origin/main ($BEHIND ahead) conflict; commit stays local, needs a person"
  [ "$MT" = "0" ] || alert "git merge-tree could not merge (exit $MT: $(printf '%s' "$TREE_OUT" | head -n 1)); commit stays local"
  TREE="$(printf '%s\n' "$TREE_OUT" | head -n 1)"
  [ -n "$TREE" ] || alert "git merge-tree gave no tree"
  TARGET="$(GIT_AUTHOR_NAME="${GIT_AUTHOR_NAME:-publish-sync}" GIT_AUTHOR_EMAIL="${GIT_AUTHOR_EMAIL:-publish-sync@localhost}" \
            GIT_COMMITTER_NAME="${GIT_COMMITTER_NAME:-publish-sync}" GIT_COMMITTER_EMAIL="${GIT_COMMITTER_EMAIL:-publish-sync@localhost}" \
            g commit-tree "$TREE" -p "$H" -p "$O" -m "Merge origin/main into main (publish sync, no stash)")" \
    || alert "could not record the merge commit"
  WHAT="merged origin/main ($BEHIND) with $AHEAD local commit(s)"
fi

# --no-overwrite-ignore: a file that is gitignored here and that origin now tracks is not replaced
if OUT="$(g merge --ff-only --no-overwrite-ignore -q "$TARGET" 2>&1)"; then
  echo "$WHAT"
  exit 0
fi
alert "fast-forward refused, checkout left as it is (a file origin changed is uncommitted, untracked or ignored here, HEAD moved, or the index is busy): $(printf '%s' "$OUT" | head -n 2 | tr '\n' ' ')"
