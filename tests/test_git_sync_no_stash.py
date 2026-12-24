"""scripts/git_sync_no_stash.sh: publishing brings main up to origin/main without ever
stashing, rebasing or resetting the shared checkout. On 2026-12-24 12:04 a publisher's
`rebase --autostash` stashed 103 uncommitted files that belonged to other running jobs."""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / "scripts" / "git_sync_no_stash.sh"
ENV = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com", "GIT_COMMITTER_NAME": "t",
       "GIT_COMMITTER_EMAIL": "t@example.com", "PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin",
       "HOME": "/nonexistent", "GIT_CONFIG_NOSYSTEM": "1"}


def git(cwd: Path, *args: str, check: bool = True) -> str:
    r = subprocess.run(["git", *args], cwd=cwd, env=ENV, capture_output=True, text=True)
    if check and r.returncode:
        raise AssertionError(f"git {' '.join(args)}: {r.stderr}")
    return r.stdout.strip()


def commit(cwd: Path, name: str, text: str, msg: str) -> None:
    (cwd / name).write_text(text)
    git(cwd, "add", name)
    git(cwd, "commit", "-q", "-m", msg)


@pytest.fixture
def repos(tmp_path):
    """(shared checkout, another writer's clone), both on main of one bare origin."""
    origin = tmp_path / "origin.git"
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(origin))
    shared, other = tmp_path / "shared", tmp_path / "other"
    git(tmp_path, "clone", "-q", str(origin), str(shared))
    git(shared, "checkout", "-q", "-b", "main")
    for n in ("ledger_a.json", "ledger_b.json", "code.py"):
        (shared / n).write_text(f"{n} v1\n")
    git(shared, "add", "-A")
    git(shared, "commit", "-q", "-m", "seed")
    git(shared, "push", "-q", "origin", "main")
    git(tmp_path, "clone", "-q", str(origin), str(other))
    return shared, other


def sync(shared: Path):
    r = subprocess.run(["sh", str(SCRIPT), str(shared)], env=ENV, capture_output=True, text=True)
    return r.returncode, (r.stdout + r.stderr).strip()


def untouched(shared: Path) -> None:
    """Another job's half-saved ledger is still in the tree, and nothing was stashed."""
    assert (shared / "ledger_a.json").read_text() == "another job is saving this\n"
    assert (shared / "new_ledger.json").read_text() == "untracked, mid-save\n"
    assert git(shared, "stash", "list") == ""
    assert "ledger_a.json" in git(shared, "status", "--porcelain")


def dirty(shared: Path) -> None:
    (shared / "ledger_a.json").write_text("another job is saving this\n")
    (shared / "new_ledger.json").write_text("untracked, mid-save\n")


def test_diverged_main_is_merged_and_other_jobs_uncommitted_files_stay(repos):
    shared, other = repos
    commit(other, "code.py", "code v2\n", "another session's code")
    git(other, "push", "-q", "origin", "main")
    commit(shared, "ledger_b.json", "ledger_b v2\n", "this publisher's commit")
    dirty(shared)
    rc, out = sync(shared)
    assert rc == 0 and out.startswith("merged"), out
    untouched(shared)
    assert (shared / "code.py").read_text() == "code v2\n"          # origin's change arrived
    assert (shared / "ledger_b.json").read_text() == "ledger_b v2\n"  # ours kept
    assert git(shared, "rev-list", "--count", "HEAD..origin/main") == "0"
    git(shared, "push", "-q", "origin", "main")                        # and it now pushes cleanly
    assert git(shared, "rev-list", "--count", "origin/main..HEAD") == "0"


def test_behind_only_is_fast_forwarded(repos):
    shared, other = repos
    commit(other, "code.py", "code v2\n", "another session's code")
    git(other, "push", "-q", "origin", "main")
    dirty(shared)
    rc, out = sync(shared)
    assert rc == 0 and out.startswith("fast-forwarded"), out
    untouched(shared)
    assert git(shared, "rev-parse", "HEAD") == git(shared, "rev-parse", "origin/main")


def test_a_conflict_is_skipped_with_an_alert_and_nothing_moves(repos):
    shared, other = repos
    commit(other, "ledger_b.json", "their ledger_b\n", "theirs")
    git(other, "push", "-q", "origin", "main")
    commit(shared, "ledger_b.json", "our ledger_b\n", "ours")
    dirty(shared)
    head = git(shared, "rev-parse", "HEAD")
    rc, out = sync(shared)
    assert rc == 1 and "conflict" in out
    untouched(shared)
    assert git(shared, "rev-parse", "HEAD") == head
    assert (shared / "ledger_b.json").read_text() == "our ledger_b\n"
    assert not (shared / ".git" / "MERGE_HEAD").exists() and not (shared / ".git" / "rebase-merge").exists()
    assert "conflict" in (shared / "logs" / "publish_sync_alerts.log").read_text()


@pytest.mark.parametrize("ahead", [False, True])
def test_origin_changing_a_file_that_is_dirty_here_is_skipped(repos, ahead):
    shared, other = repos
    commit(other, "ledger_a.json", "origin's ledger_a\n", "origin touches the ledger being saved")
    git(other, "push", "-q", "origin", "main")
    if ahead:
        commit(shared, "ledger_b.json", "ledger_b v2\n", "this publisher's commit")
    dirty(shared)
    head = git(shared, "rev-parse", "HEAD")
    rc, out = sync(shared)
    assert rc == 1 and "uncommitted" in out
    untouched(shared)
    assert git(shared, "rev-parse", "HEAD") == head


def test_an_ignored_local_file_origin_starts_tracking_is_not_replaced(repos):
    shared, other = repos
    (shared / ".git" / "info" / "exclude").write_text("local_only.json\n")
    (shared / "local_only.json").write_text("a job's own file\n")
    commit(other, "local_only.json", "origin's version\n", "origin starts tracking it")
    git(other, "push", "-q", "origin", "main")
    rc, out = sync(shared)
    assert rc == 1 and "refused" in out
    assert (shared / "local_only.json").read_text() == "a job's own file\n"


def test_the_merge_is_built_from_the_commits_it_names(repos):
    """HEAD and origin/main are read once: the merge commit's tree is the merge of its parents."""
    shared, other = repos
    commit(other, "code.py", "code v2\n", "theirs")
    git(other, "push", "-q", "origin", "main")
    commit(shared, "ledger_b.json", "ledger_b v2\n", "ours")
    text = SCRIPT.read_text()
    assert 'merge-tree --write-tree "$H" "$O"' in text and '-p "$H" -p "$O"' in text
    assert "merge-tree --write-tree HEAD" not in text and "-p HEAD" not in text
    assert sync(shared)[0] == 0
    p1, p2 = git(shared, "rev-parse", "HEAD^1"), git(shared, "rev-parse", "HEAD^2")
    assert git(shared, "merge-tree", "--write-tree", p1, p2) == git(shared, "rev-parse", "HEAD^{tree}")


def test_up_to_date_and_other_branch(repos):
    shared, _ = repos
    assert sync(shared) == (0, "up to date (ahead 0)")
    git(shared, "checkout", "-q", "-b", "side")
    rc, out = sync(shared)
    assert rc == 1 and "not on main" in out


def test_python_wrapper_reports_the_same(repos):
    from foreclosure_scraper.git_sync import sync_no_stash
    shared, other = repos
    commit(other, "code.py", "code v2\n", "another session's code")
    git(other, "push", "-q", "origin", "main")
    (shared / "scripts").mkdir()
    (shared / "scripts" / "git_sync_no_stash.sh").write_text(SCRIPT.read_text())
    rc, out = sync_no_stash(shared)
    assert rc == 0 and out.startswith("fast-forwarded")


PY_CALL = re.compile(r"""["']--autostash["']|["']stash["']|["']--hard["']|["']pull["'],\s*["']--rebase["']"""
                     r"""|["']rebase["'],\s*["'](?!--abort)""")
SH_CALL = re.compile(r"git\b.*(--autostash|\bstash\b(?! list)|reset\s+(-q\s+)?--hard|pull\s+--rebase|\brebase\s+(?!--abort))")


def test_no_script_stashes_rebases_or_hard_resets_a_checkout():
    """Every publisher goes through git_sync_no_stash.sh. Comments, messages and docstrings may
    name the old commands; a call may not."""
    bad = []
    for d in ("scripts", "src", "deploy"):
        for p in list((REPO / d).rglob("*.sh")) + list((REPO / d).rglob("*.py")):
            for i, ln in enumerate(p.read_text(errors="replace").splitlines(), 1):
                code = ln.split("#", 1)[0]
                if p.suffix == ".sh":
                    hit = SH_CALL.search(code) and not code.lstrip().startswith("echo")
                else:
                    hit = PY_CALL.search(code)
                if hit:
                    bad.append(f"{p.relative_to(REPO)}:{i}: {ln.strip()[:90]}")
    assert not bad, "\n".join(bad)


def test_the_scan_would_catch_the_old_calls():
    assert SH_CALL.search('git -C "$R" rebase --autostash origin/main')
    assert SH_CALL.search("git pull --rebase origin main") and SH_CALL.search("git reset --hard origin/main")
    assert not SH_CALL.search("git rebase --abort") and not SH_CALL.search("git stash list")
    assert PY_CALL.search('_git("pull", "--rebase", "--autostash", "-q")')
    assert PY_CALL.search('_git(root, "rebase", "origin/main")') and not PY_CALL.search('_git("rebase", "--abort")')
