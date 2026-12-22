"""A per-vendor-module lock so two independent processes (the lien_priority sweep and the
raw['rod'] production backfill) never hit the same register-of-deeds host at the same time.
Not the board lock (web_artifact.board_lock -- that is for the board file itself and is
unrelated); this is politeness toward a *county's own website*, which has no in-process
pacing shared across separate Python processes (rod/nc_polite.py's per-host clock is pure
in-memory, reset on every process start).

Module name, not literal hostname, is the lock's granularity: good enough since each
rod/*.py module owns one vendor integration, and simpler than resolving every county's
actual domain up front. mkdir is atomic, same technique board_lock.sh documents and uses;
a stale lock (owner process no longer alive) is broken automatically via os.kill(pid, 0).

    from rod_host_lock import rod_host_lock
    with rod_host_lock(REPO, "nc_cott_v4", owner="rod_lien_priority_sweep"):
        ... real network calls against this vendor's host(s) ...
"""
from __future__ import annotations

import os
import time
from contextlib import contextmanager
from pathlib import Path


@contextmanager
def rod_host_lock(repo: Path, module_name: str, owner: str, wait: float = 1800, poll: float = 2.0):
    lock_dir = repo / "var" / "rod_host_locks" / f"{module_name}.lock"
    lock_dir.parent.mkdir(parents=True, exist_ok=True)
    pid_file = lock_dir / "pid"
    deadline = time.monotonic() + wait
    acquired = False
    while True:
        try:
            lock_dir.mkdir()
            acquired = True
            break
        except FileExistsError:
            try:
                held_pid = int(pid_file.read_text().strip().split()[0])
                os.kill(held_pid, 0)
                alive = True
            except (OSError, ValueError, FileNotFoundError):
                alive = False
            if not alive:
                # stale: the owner process is gone, break it ourselves.
                try:
                    pid_file.unlink(missing_ok=True)
                    lock_dir.rmdir()
                except OSError:
                    pass
                continue
            if time.monotonic() >= deadline:
                raise TimeoutError(f"rod_host_lock: {module_name} still held after {wait}s")
            time.sleep(poll)
    try:
        pid_file.write_text(f"{os.getpid()} {owner}\n")
        yield
    finally:
        if acquired:
            try:
                pid_file.unlink(missing_ok=True)
                lock_dir.rmdir()
            except OSError:
                pass
