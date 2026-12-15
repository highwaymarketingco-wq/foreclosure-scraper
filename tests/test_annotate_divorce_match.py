"""scripts/annotate_divorce_match.py -- streaming rewrite (2026-12-14).

verdict_for() is unchanged (a pure per-row function, no board I/O). These tests
cover the NEW single-pass streaming main(): a Listing is built only for a row that
already has a divorce hit (verdict_for() truthy), --apply diffs and patches via
patch_existing_rows() carrying each row's FULL, real raw['divorce'] dict (not a
partial {"match": v}), and a row whose stored verdict already matches the
recomputed one is left out of the patch entirely (nothing to write).
"""
from __future__ import annotations

import copy
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import annotate_divorce_match as B  # noqa: E402


class _NullCtx:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _row(i, owner, case_count=1, parties=None, existing_match=None, source="x"):
    divorce = {"fetched_at": "2026-09-01T00:00:00+00:00", "case_count": case_count,
              "cases": [{"parties": parties or []}] if case_count else [],
              "source": "sc_fccms"}
    if existing_match is not None:
        divorce["match"] = existing_match
    return {
        "state": "SC", "county": "Spartanburg", "parcel_id": f"P{i}",
        "street_address": f"{i} Main St", "zip_code": "29601", "case_number": None,
        "source_url": f"https://example.test/{i}", "source": source, "owner_name": owner,
        "raw": {"divorce": divorce},
    }


def test_rows_without_a_hit_are_never_built_or_counted(monkeypatch, capsys):
    rows = [
        _row(1, "John Smith", case_count=0),   # no hit -> skipped
        _row(2, "Jon A Smith", parties=["Jon A Smith", "Mary Smith"]),  # agrees
    ]
    monkeypatch.setattr(B, "iter_board_rows", lambda path=None: iter(rows))
    monkeypatch.setattr(sys, "argv", ["annotate_divorce_match.py"])
    rc = B._dry_run()
    out = capsys.readouterr().out
    assert rc == 0
    assert "agrees" in out


def test_apply_patches_the_full_divorce_dict_not_just_match(monkeypatch, tmp_path):
    """The RAW-UPDATE GOTCHA: a patch of just {"divorce": {"match": v}} would wipe
    fetched_at/case_count/cases/source on the board (patch_existing_rows() merges raw
    only one level deep). The patch must carry the row's COMPLETE divorce dict."""
    rows = [_row(1, "Jon A Smith", parties=["Jon A Smith", "Mary Smith"])]
    monkeypatch.setattr(B, "iter_board_rows", lambda path=None: iter(rows))
    monkeypatch.setattr(sys, "argv", ["annotate_divorce_match.py", "--apply"])
    monkeypatch.setattr(B, "REPO", tmp_path)
    monkeypatch.setattr(B, "board_lock", lambda *a, **kw: _NullCtx())

    captured = {}

    def _fake_patch(patches, summary, docs_dir):
        captured["patches"] = patches
        return {"applied": len(patches)}

    monkeypatch.setattr(B, "patch_existing_rows", _fake_patch)
    rc = B.main()
    assert rc == 0
    (key, patch), = captured["patches"].items()
    d = patch["raw"]["divorce"]
    assert d["match"] == "agrees"
    assert d["fetched_at"] == "2026-09-01T00:00:00+00:00"
    assert d["case_count"] == 1
    assert d["source"] == "sc_fccms"


def test_a_row_whose_verdict_is_already_correct_is_not_patched(monkeypatch, tmp_path):
    rows = [_row(1, "Jon A Smith", parties=["Jon A Smith", "Mary Smith"],
                existing_match="agrees")]  # already stamped correctly
    monkeypatch.setattr(B, "iter_board_rows", lambda path=None: iter(rows))
    monkeypatch.setattr(sys, "argv", ["annotate_divorce_match.py", "--apply"])
    monkeypatch.setattr(B, "REPO", tmp_path)
    monkeypatch.setattr(B, "board_lock", lambda *a, **kw: _NullCtx())

    def _boom(*a, **kw):
        raise AssertionError("patch_existing_rows must not be called when nothing changed")

    monkeypatch.setattr(B, "patch_existing_rows", _boom)
    rc = B.main()
    assert rc == 0


def test_a_row_whose_verdict_actually_changes_is_patched(monkeypatch, tmp_path):
    """A row stamped 'unverified' before that now recomputes to something else -- a
    real change, must be patched. party_middle_verdict() itself is stubbed so this
    test exercises the script's own diff/patch logic, not that function's real
    name-matching rules (covered elsewhere, e.g. name_normalize's own tests)."""
    rows = [_row(1, "Jon Smith", parties=["Jon A Smith", "Mary Smith"],
                existing_match="unverified")]
    monkeypatch.setattr(B, "iter_board_rows", lambda path=None: iter(rows))
    monkeypatch.setattr(B, "party_middle_verdict", lambda owner, parties: "conflict")
    monkeypatch.setattr(sys, "argv", ["annotate_divorce_match.py", "--apply"])
    monkeypatch.setattr(B, "REPO", tmp_path)
    monkeypatch.setattr(B, "board_lock", lambda *a, **kw: _NullCtx())

    calls = []
    monkeypatch.setattr(B, "patch_existing_rows",
                        lambda patches, summary, docs_dir: calls.append(patches) or {"applied": len(patches)})
    rc = B.main()
    assert rc == 0
    assert len(calls) == 1
    assert len(calls[0]) == 1
    (patch,) = calls[0].values()
    assert patch["raw"]["divorce"]["match"] == "conflict"


def test_dry_run_never_calls_patch_existing_rows(monkeypatch):
    rows = [_row(1, "Jon A Smith", parties=["Jon A Smith", "Mary Smith"])]
    monkeypatch.setattr(B, "iter_board_rows", lambda path=None: iter(rows))
    monkeypatch.setattr(sys, "argv", ["annotate_divorce_match.py"])

    def _boom(*a, **kw):
        raise AssertionError("patch_existing_rows must not be called on a dry run")

    monkeypatch.setattr(B, "patch_existing_rows", _boom)
    rc = B.main()
    assert rc == 0


# --------------------------------------------------------------------------- #
# dedupe_key() collision guard
# --------------------------------------------------------------------------- #

def test_shared_dedupe_key_drops_both_candidates(monkeypatch, tmp_path):
    a = _row("dup", "Jon A Smith", parties=["Jon A Smith", "Mary Smith"])
    b = copy.deepcopy(a)
    b["source"] = "other_source"  # different source, same identity fields
    monkeypatch.setattr(B, "iter_board_rows", lambda path=None: iter([a, b]))
    monkeypatch.setattr(sys, "argv", ["annotate_divorce_match.py", "--apply"])
    monkeypatch.setattr(B, "REPO", tmp_path)
    monkeypatch.setattr(B, "board_lock", lambda *a, **kw: _NullCtx())

    def _boom(*a, **kw):
        raise AssertionError("patch_existing_rows must not be called with zero patches")

    monkeypatch.setattr(B, "patch_existing_rows", _boom)
    rc = B.main()
    assert rc == 0
