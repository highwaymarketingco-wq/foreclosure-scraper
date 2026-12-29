#!/usr/bin/env python3
"""Periodic board checkpoint: commit + push the Mac's current board state to origin.

WHY THIS EXISTS (2026-12-17). The board grows continuously on the Mac, but nothing
previously committed that growth to origin on any schedule -- only ad hoc manual commits
(e.g. "data: board/ledger churn") whenever someone happened to make one. VM1's own
board.highwaymarketing.co dashboard was found stale (935K rows vs the Mac's 968K+) because
of this: VM1 had nothing fresher to pull even when its own sync path was healthy. Per the
owner's "github needs to be the perfect state, always updated" directive, this replaces the
one-off manual checkpoint with a recurring one. See this session's report (shared notes /
cross-session message, 2026-12-17) for the full diagnosis.

Does NOT mutate the board at all, and does NOT call write_artifact(). It only commits +
pushes whatever a board-writing process (daily_api_refresh.py, a backfill wrapper, the
verification sweep, ...) has already written to disk this cycle, using the SAME pathspec
helpers daily_api_refresh.py's own publish step uses (scripts/publish.py) -- so "what counts
as the board" is defined in exactly one place, not duplicated here.

Skips cleanly (prints why, exits 0) when: the board lock is held by another live writer right
now (board_lock's own default: don't wait, a collision just waits for the next scheduled
tick rather than queuing behind a long-running job), or there is nothing staged to commit
(the common case between real board writes).

REPO SIZE NOTE: each commit of a changed docs/*.json.gz is a full new blob, not a small delta
-- gzip output isn't byte-stable across re-compressions of slightly different input, so git
can't diff it usefully. This is why the cron wiring (see CHECKPOINT_INTERVAL in whatever
cron.d/crontab entry calls this) runs every few hours, not every few minutes: frequent
commits of the full board would accelerate the exact repo-size growth already flagged in
GitHub issue #131 (70+ GB, see OPERATIONS.md section 8). Freshness and repo size are a real
tradeoff here; this interval is a judgment call, not a hard constraint -- revisit if either
side of it stops being acceptable.

Run:  python3 scripts/checkpoint_board_commit.py
"""
from __future__ import annotations

import argparse
import subprocess
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))

# GitHub's hard per-blob push limit is 100 MiB (see scripts/check_payload_size.py's own
# GATE_MIB). 95 MiB leaves headroom for a file that grows between this check and the
# actual `git add`/`commit`. 2026-12-22: docs/listings_detail.json.gz crossed 100 MiB
# (107,309,997 bytes) at the 00:00 checkpoint and blocked every push behind it -- this
# constant and _oversized_under() exist so that failure mode can never recur silently,
# for this file or any other single payload that grows past the limit unnoticed.
STAGE_GATE_BYTES = 95 * 1024 * 1024


def _oversized_under(root: str, rel: str) -> list[str]:
    """Repo-relative paths of real files at or under `rel` that exceed STAGE_GATE_BYTES.
    `rel` may be a single file or a directory (parts/shard dirs are walked); a path that
    does not exist on disk returns [] -- git's own add handles a missing/glob path as
    it always has, this is only about a file that is actually there and too big."""
    p = Path(root) / rel
    if p.is_file():
        return [rel] if p.stat().st_size > STAGE_GATE_BYTES else []
    if p.is_dir():
        return [
            str(f.relative_to(root)) for f in p.rglob("*")
            if f.is_file() and f.stat().st_size > STAGE_GATE_BYTES
        ]
    return []


def _tracked_or_present(root: str, rel: str, is_dir: bool) -> bool:
    p = Path(root) / rel
    if p.is_dir() if is_dir else p.exists():
        return True
    return subprocess.run(
        ["git", "ls-files", "--error-unmatch", rel], cwd=root, capture_output=True,
    ).returncode == 0


def _listing_count(root: str) -> str:
    try:
        import json
        meta = json.loads((Path(root) / "docs" / "run_meta.json").read_text())
        n = meta.get("total") or (meta.get("board") or {}).get("count")
        return f"{n:,}" if isinstance(n, int) else "?"
    except Exception:  # noqa: BLE001
        return "?"


def run_checkpoint(root: str, wait: float = 0.0) -> int:
    """The whole checkpoint: stage the board, commit if anything staged, push unless deferred.
    Takes `root` explicitly (rather than reading the module-level REPO) so tests can point it
    at a throwaway repo -- the same shape tests/test_publish_py.py already uses for push_with_retries."""
    from foreclosure_scraper.web_artifact import git_commit_lock, BoardLockBusy
    from foreclosure_scraper.publish import (
        manifest_pathspec, parts_pathspec, push_deferred, push_with_retries,
    )

    try:
        with git_commit_lock(root, owner="checkpoint_board_commit", wait=wait):
            # Mirrors daily_api_refresh.py's own publish step exactly (same conditional
            # exists-or-tracked gating -- a pathspec matching nothing makes `git add` exit
            # 128 and stage NOTHING AT ALL, so each optional path is checked before it is
            # ever added to the list).
            #
            # docs/listings_detail.json.gz is deliberately NOT in this list (2026-12-22): it is
            # not staged here any more at all -- see the same date's commit untracking it. The
            # live dashboard never reads the git-committed copy; desktop's ensureDetails() and
            # mobile's shard path both fetch from assets.highwaymarketing.co (VM3's own locally
            # generated copy, independent of this repo), and docs/_config.yml already excludes
            # the file from the GitHub Pages build. docs/detail_shards/ is this file's additive,
            # already-committed sharded replacement, so nothing is lost by dropping it here.
            pub = [*parts_pathspec(root), "docs/run_meta.json"]
            for rel, is_dir in (("docs/listings_slim.json.gz", False), ("docs/detail_shards", True)):
                if _tracked_or_present(root, rel, is_dir):
                    pub.append(rel)
            pub += manifest_pathspec(root)

            oversized: list[str] = []
            for rel in pub:
                oversized.extend(_oversized_under(root, rel))
            safe = [rel for rel in pub if rel not in oversized]
            for f in oversized:
                print(f"CHECKPOINT_SKIPPING_OVERSIZED_FILE: {f} is over "
                      f"{STAGE_GATE_BYTES:,} bytes -- NOT staged this cycle, committing the "
                      f"rest instead of failing the whole checkpoint", flush=True)

            # 2026-12-29: the repository and its Pages site are public. Never stage board files
            # that still carry internal blocks (heir research, payment history).
            if _carries_internal(root):
                print("CHECKPOINT_BLOCKED_INTERNAL_DATA: listing parts carry internal fields "
                      "-- nothing staged", flush=True)
                return 0
            subprocess.run(["git", "add", *safe], cwd=root, check=False)
            # Defense in depth: a path in `safe` can be a directory (docs/detail_shards) that
            # was added wholesale above even though one file inside it was individually over
            # the gate (only the offending file is excluded, not its whole directory). Un-stage
            # just that file; `git reset` on a path with no HEAD entry simply leaves it
            # untracked, which is what we want for a brand-new oversized file too.
            if oversized:
                subprocess.run(["git", "reset", "-q", "--", *oversized], cwd=root, check=False)

            if subprocess.run(["git", "diff", "--staged", "--quiet"], cwd=root).returncode == 0:
                print("nothing to checkpoint (board unchanged since the last one)", flush=True)
                return 0

            msg = f"board checkpoint: {_listing_count(root)} listings ({time.strftime('%Y-%m-%d %H:%M')})"
            subprocess.run(["git", "commit", "-q", "-m", msg], cwd=root, check=False)
            print(f"committed: {msg}", flush=True)
    except BoardLockBusy:
        print("board lock busy -- skipping this tick, the next one will catch it", flush=True)
        return 0

    if push_deferred():
        print("push deferred to the wrapper", flush=True)
        return 0
    ok, tail = push_with_retries(root)
    print("checkpoint pushed ✓" if ok else f"PUBLISH_PUSH_FAILED: {tail}", flush=True)
    return 0 if ok else 1


def _carries_internal(root) -> bool:
    import gzip, re
    pat = re.compile(rb'"(?:heir_research|payment_history|court_payments)"\s*:')
    for part in sorted((Path(root) / "docs").glob("listings*part_*.json.gz")):
        with gzip.open(part, "rb") as fh:
            tail = b""
            while chunk := fh.read(1 << 20):
                if pat.search(tail + chunk):
                    return True
                tail = chunk[-64:]
    return False


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--wait", type=float, default=0.0,
                     help="seconds to wait for a busy board lock before skipping "
                          "(default 0: skip at once, matching board_lock()'s own default "
                          "for a scheduled pass that collides)")
    args = ap.parse_args()
    return run_checkpoint(str(REPO), wait=args.wait)


if __name__ == "__main__":
    sys.exit(main())
