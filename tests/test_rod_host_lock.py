"""scripts/rod_host_lock.py: the per-vendor-module lock that keeps the lien_priority sweep
and the raw['rod'] production backfill off the same county register host at once."""
from __future__ import annotations

import os
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

from rod_host_lock import rod_host_lock  # noqa: E402


def test_lock_dir_is_created_and_removed_on_release(tmp_path):
    with rod_host_lock(tmp_path, "nc_cott_v4", owner="test"):
        assert (tmp_path / "var" / "rod_host_locks" / "nc_cott_v4.lock").is_dir()
    assert not (tmp_path / "var" / "rod_host_locks" / "nc_cott_v4.lock").exists()


def test_second_acquire_waits_for_the_first_to_release(tmp_path):
    order = []

    def holder():
        with rod_host_lock(tmp_path, "nc_lookup", owner="holder"):
            order.append("holder_in")
            time.sleep(0.2)
            order.append("holder_out")

    t = threading.Thread(target=holder)
    t.start()
    time.sleep(0.05)  # let holder acquire first
    with rod_host_lock(tmp_path, "nc_lookup", owner="waiter", wait=5, poll=0.02):
        order.append("waiter_in")
    t.join()
    assert order == ["holder_in", "holder_out", "waiter_in"]


def test_a_lock_held_by_a_dead_pid_is_broken_automatically(tmp_path):
    lock_dir = tmp_path / "var" / "rod_host_locks" / "nc_ors.lock"
    lock_dir.mkdir(parents=True)
    # a PID that is certainly not running: fork, exit immediately, reap it, then reuse the number
    dead_pid = os.fork()
    if dead_pid == 0:
        os._exit(0)
    os.waitpid(dead_pid, 0)
    (lock_dir / "pid").write_text(f"{dead_pid} stale_owner\n")

    with rod_host_lock(tmp_path, "nc_ors", owner="new_owner", wait=5, poll=0.02):
        assert (lock_dir / "pid").read_text().split()[1] == "new_owner"


def test_timeout_raises_when_the_lock_never_frees(tmp_path):
    import pytest

    with rod_host_lock(tmp_path, "nc_tyler", owner="holder"):
        with pytest.raises(TimeoutError):
            with rod_host_lock(tmp_path, "nc_tyler", owner="impatient", wait=0.1, poll=0.02):
                pass
