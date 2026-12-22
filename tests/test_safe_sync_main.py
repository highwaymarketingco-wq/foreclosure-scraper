"""scripts/safe_sync_main.sh (2026-12-22): the guarded replacement for the habitual
`git fetch origin && git reset --hard origin/main` one-liner that dropped another
session's just-made, not-yet-pushed commit on 2026-12-22 11:05:07. See the script's own
header for the incident. The one thing that must never happen again: a local commit not
yet on origin gets silently discarded."""
from __future__ import annotations

from pathlib import Path

from tests._ops_helpers import _run, make_repo

SCRIPT = "scripts/safe_sync_main.sh"


def _head(root: Path) -> str:
    return _run(["git", "rev-parse", "HEAD"], cwd=root).stdout.strip()


def _push_other_commit(root: Path, tmp_path: Path) -> None:
    """Simulate another writer landing a commit on origin/main that local hasn't seen."""
    other = tmp_path / "other"
    _run(["git", "clone", "-q", str(tmp_path / "origin.git"), str(other)])
    (other / "elsewhere.txt").write_text("x")
    _run(["git", "add", "-A"], cwd=other)
    _run(["git", "-c", "user.name=o", "-c", "user.email=o@example.com",
          "commit", "-q", "-m", "other writer's commit"], cwd=other)
    _run(["git", "push", "-q", "origin", "main"], cwd=other)


def test_fast_forwards_cleanly_when_local_has_nothing_origin_lacks(tmp_path):
    root = make_repo(tmp_path)
    _push_other_commit(root, tmp_path)
    before = _head(root)
    r = _run(["bash", SCRIPT], cwd=root, check=False)
    assert r.returncode == 0, r.stderr
    after = _head(root)
    assert after != before
    assert after == _run(["git", "rev-parse", "origin/main"], cwd=root).stdout.strip()


def test_refuses_and_leaves_head_untouched_when_local_is_ahead(tmp_path):
    """The exact incident: a not-yet-pushed local commit must survive, not be discarded."""
    root = make_repo(tmp_path)
    (root / "mine.txt").write_text("precious")
    _run(["git", "add", "-A"], cwd=root)
    _run(["git", "commit", "-q", "-m", "my just-made, not-yet-pushed commit"], cwd=root)
    mine = _head(root)

    r = _run(["bash", SCRIPT], cwd=root, check=False)

    assert r.returncode != 0
    assert "REFUSING" in r.stderr
    assert "my just-made, not-yet-pushed commit" in r.stderr
    assert _head(root) == mine, "local commit must never be discarded by a refusal"
    assert (root / "mine.txt").exists()


def test_refuses_on_true_divergence_rather_than_silently_picking_a_side(tmp_path):
    """Local ahead AND origin moved too (the real race): still a refusal, never a reset."""
    root = make_repo(tmp_path)
    _push_other_commit(root, tmp_path)  # origin moves ahead of local's current knowledge
    (root / "mine.txt").write_text("precious")
    _run(["git", "add", "-A"], cwd=root)
    _run(["git", "commit", "-q", "-m", "my commit, diverged from origin"], cwd=root)
    mine = _head(root)

    r = _run(["bash", SCRIPT], cwd=root, check=False)

    assert r.returncode != 0
    assert "REFUSING" in r.stderr
    assert _head(root) == mine


def test_nothing_to_do_is_still_a_clean_zero_exit(tmp_path):
    root = make_repo(tmp_path)
    before = _head(root)
    r = _run(["bash", SCRIPT], cwd=root, check=False)
    assert r.returncode == 0, r.stderr
    assert _head(root) == before
