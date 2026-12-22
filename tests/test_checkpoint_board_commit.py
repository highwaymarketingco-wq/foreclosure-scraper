"""scripts/checkpoint_board_commit.py: the recurring Mac->origin board checkpoint (2026-12-17).

Built after finding board.highwaymarketing.co (VM1) stale because nothing committed the
Mac's board growth to origin on any schedule. This is a thin wrapper around publish.py's
already-tested pathspec/push helpers, so these tests cover only what this file adds: staging
the right set of paths, skipping cleanly when there is nothing to commit or the board lock is
busy, and that a real commit actually reaches origin.
"""
from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

from tests._ops_helpers import _run, git_log, make_repo, origin_head  # noqa: E402

import checkpoint_board_commit as ckpt  # noqa: E402


@pytest.fixture(autouse=True)
def _fast(monkeypatch):
    monkeypatch.setenv("PUBLISH_BACKOFF_BASE", "0")
    monkeypatch.setenv("BOARD_MEM_GATE", "off")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    monkeypatch.setenv("GIT_AUTHOR_NAME", "t")
    monkeypatch.setenv("GIT_AUTHOR_EMAIL", "t@example.com")
    monkeypatch.setenv("GIT_COMMITTER_NAME", "t")
    monkeypatch.setenv("GIT_COMMITTER_EMAIL", "t@example.com")


def test_nothing_to_checkpoint_when_the_board_has_not_changed(tmp_path):
    root = make_repo(tmp_path, scripts=False)
    before = origin_head(root)
    rc = ckpt.run_checkpoint(str(root))
    assert rc == 0
    assert origin_head(root) == before  # no new commit, nothing pushed


def test_a_real_board_change_is_committed_and_reaches_origin(tmp_path):
    root = make_repo(tmp_path, scripts=False)
    before = origin_head(root)
    (root / "docs" / "run_meta.json").write_text('{"total": 6, "run_time": "t2"}')

    rc = ckpt.run_checkpoint(str(root))

    assert rc == 0
    assert origin_head(root) != before
    assert origin_head(root) == _run(["git", "rev-parse", "HEAD"], cwd=root).stdout.strip()
    msg = git_log(root, 1)[0]
    assert msg.startswith("board checkpoint: 6 listings")


def test_detail_shards_changes_are_included(tmp_path):
    root = make_repo(tmp_path, scripts=False)
    before = origin_head(root)
    (root / "docs" / "detail_shards" / "00000.json.gz").write_bytes(b"shard0-v2")

    rc = ckpt.run_checkpoint(str(root))

    assert rc == 0
    assert origin_head(root) != before  # a new commit must actually have happened
    changed = _run(["git", "show", "--stat", "HEAD"], cwd=root).stdout
    assert "detail_shards/00000.json.gz" in changed


def test_a_busy_board_lock_is_skipped_cleanly_not_an_error(tmp_path):
    root = make_repo(tmp_path, scripts=False)
    before = origin_head(root)
    (root / "docs" / "run_meta.json").write_text('{"total": 7, "run_time": "t3"}')

    # checkpoint_board_commit.py is a git-only operation; 2026-12-21 it moved off the real
    # board lock onto its own dedicated git_commit_lock() (board_lock() on a routed docs/
    # no longer excludes an ordinary writer, so reusing it here would stop giving this real
    # exclusion against another git_commit_lock holder). A real, currently-alive process
    # claiming that lock -- git_commit_lock() checks liveness via os.kill(pid, 0), so a fake/
    # dead pid would just be treated as stale and broken, which would NOT exercise the busy
    # path this test is about.
    holder = subprocess.Popen(["sleep", "30"])
    try:
        now = int(time.time())
        lock_dir = root / "logs" / ".git_commit.lock"
        lock_dir.mkdir(parents=True)
        (lock_dir / "pid").write_text(f"{holder.pid}\nother_owner\n{now}\n{now}\n21600\nfeed\n")

        rc = ckpt.run_checkpoint(str(root), wait=0.0)

        assert rc == 0
        assert origin_head(root) == before  # untouched: never got the lock, never committed
    finally:
        holder.terminate()
        holder.wait(timeout=5)


def test_an_oversized_file_is_skipped_loudly_and_the_rest_still_commits(tmp_path, capsys):
    """2026-12-22: docs/listings_detail.json.gz crossed GitHub's 100 MiB limit at the 00:00
    checkpoint and blocked every push behind it. The guard this tests for: a single file over
    the gate must never silently stop the whole checkpoint -- it is excluded, loudly, and
    everything else still commits and reaches origin."""
    root = make_repo(tmp_path, scripts=False)
    before = origin_head(root)
    (root / "docs" / "listings_slim.json.gz").write_bytes(b"x" * (ckpt.STAGE_GATE_BYTES + 1))
    (root / "docs" / "run_meta.json").write_text('{"total": 9, "run_time": "t5"}')

    rc = ckpt.run_checkpoint(str(root))

    assert rc == 0
    assert origin_head(root) != before  # the rest still committed and pushed
    out = capsys.readouterr().out
    assert "CHECKPOINT_SKIPPING_OVERSIZED_FILE" in out
    assert "listings_slim.json.gz" in out
    changed = _run(["git", "show", "--stat", "HEAD"], cwd=root).stdout
    assert "listings_slim.json.gz" not in changed  # excluded, not committed
    assert "run_meta.json" in changed  # everything else still went through


def test_an_oversized_file_inside_a_staged_directory_is_excluded_not_its_siblings(tmp_path, capsys):
    root = make_repo(tmp_path, scripts=False)
    before = origin_head(root)
    (root / "docs" / "detail_shards" / "00001.json.gz").write_bytes(b"x" * (ckpt.STAGE_GATE_BYTES + 1))
    (root / "docs" / "detail_shards" / "00000.json.gz").write_bytes(b"shard0-v2")  # a normal change too

    rc = ckpt.run_checkpoint(str(root))

    assert rc == 0
    assert origin_head(root) != before
    out = capsys.readouterr().out
    assert "CHECKPOINT_SKIPPING_OVERSIZED_FILE" in out
    assert "detail_shards/00001.json.gz" in out
    changed = _run(["git", "show", "--stat", "HEAD"], cwd=root).stdout
    assert "00001.json.gz" not in changed
    assert "00000.json.gz" in changed


def test_push_deferred_commits_locally_but_does_not_push(tmp_path, monkeypatch):
    root = make_repo(tmp_path, scripts=False)
    before = origin_head(root)
    (root / "docs" / "run_meta.json").write_text('{"total": 8, "run_time": "t4"}')
    monkeypatch.setenv("BOARD_PUSH_DEFERRED", "1")

    rc = ckpt.run_checkpoint(str(root))

    assert rc == 0
    local_head = _run(["git", "rev-parse", "HEAD"], cwd=root).stdout.strip()
    assert local_head != before
    assert origin_head(root) == before  # committed locally, push left to the wrapper
