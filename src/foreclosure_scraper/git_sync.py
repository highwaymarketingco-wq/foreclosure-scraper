"""Bring a checkout's main up to origin/main without stashing, rebasing or resetting it.

One wrapper around scripts/git_sync_no_stash.sh (read its header for the why and the how), so
every publisher uses the same step. Uncommitted files of other running jobs are never moved."""
from __future__ import annotations

import subprocess
from pathlib import Path

SCRIPT = "scripts/git_sync_no_stash.sh"


def sync_no_stash(repo: str | Path, *, fetch: bool = True, timeout: float = 600) -> tuple[int, str]:
    """(0, what happened) when main is up to date, fast-forwarded or merged; (1, why) when the
    step was skipped and nothing was touched. Never raises."""
    repo = Path(repo)
    script = repo / SCRIPT
    if not script.is_file():        # a checkout without scripts/: use this package's own copy
        script = Path(__file__).resolve().parents[2] / SCRIPT
    cmd = ["sh", str(script), str(repo)] + ([] if fetch else ["--no-fetch"])
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return 1, f"skipped: sync with origin/main timed out after {int(timeout)}s"
    except OSError as exc:
        return 1, f"skipped: {exc}"
    return (0 if r.returncode == 0 else 1), (r.stdout + r.stderr).strip()[-300:]
