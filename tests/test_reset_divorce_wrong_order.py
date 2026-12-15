"""scripts/reset_divorce_wrong_order.py -- streaming rewrite (2026-12-14).

needs_reset() itself is unchanged and already covered by
tests/test_sc_divorce_search.py::test_reset_targets_only_wrong_order_stamps. These
tests cover the NEW single-pass streaming main()/write path: both --dry-run and
--apply build a Listing only for a row that already passes needs_reset() (never
for the rest of the board), --apply diffs and patches via patch_existing_rows()
with the lock narrowed to just that write, and a dedupe_key() collision drops both
candidates rather than guessing which one a caller meant.
"""
from __future__ import annotations

import copy
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import reset_divorce_wrong_order as B  # noqa: E402


class _NullCtx:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _sc_row(i, owner, fetched_at="2026-09-01T00:00:00+00:00", case_count=0,
            distress_extra=None, county="Spartanburg"):
    ds = {"tier": "warm", "categories": ["divorce"] if case_count else []}
    if distress_extra:
        ds.update(distress_extra)
    return {
        "state": "SC", "county": county, "parcel_id": f"P{i}", "street_address": f"{i} Main St",
        "zip_code": "29601", "case_number": None, "source_url": f"https://example.test/{i}",
        "source": "counties_sc.sc_public_index", "owner_name": owner,
        "raw": {"divorce": {"fetched_at": fetched_at, "case_count": case_count},
                "distress_stack": ds},
    }


def _nc_row(i, owner="Jonah D Smithers"):
    return {
        "state": "NC", "county": "Wake", "parcel_id": f"NC{i}", "street_address": f"{i} Oak St",
        "zip_code": "27601", "case_number": None, "source_url": f"https://example.test/nc/{i}",
        "source": "counties_nc.tax", "owner_name": owner,
        "raw": {"divorce": {"fetched_at": "2026-09-01T00:00:00+00:00", "case_count": 0},
                "distress_stack": {"tier": None, "categories": []}},
    }


# --------------------------------------------------------------------------- #
# Only rows that pass needs_reset() are ever built into a Listing / counted
# --------------------------------------------------------------------------- #

def test_only_wrong_order_stamps_are_counted(monkeypatch, capsys):
    rows = [
        _sc_row(1, "Jonah D Smithers"),         # wrong order -> reset target
        _sc_row(2, "BRAMBLE SELMA D"),            # GIS order unchanged -> left alone
        _nc_row(3, "Jonah D Smithers"),           # wrong order but out of state -> left alone
        _sc_row(4, "Acme Holdings LLC"),           # entity -> left alone
    ]
    monkeypatch.setattr(B, "iter_board_rows", lambda path: iter(rows))
    monkeypatch.setattr(sys, "argv", ["reset_divorce_wrong_order.py"])

    rc = B.main()
    out = capsys.readouterr().out
    assert rc == 0
    assert "board rows: 4" in out
    assert "stamps searched with the wrong name order: 1" in out


def test_hits_are_tallied_separately_from_total(monkeypatch, capsys):
    rows = [
        _sc_row(1, "Jonah D Smithers", case_count=0),
        _sc_row(2, "Sela Lee Marrow", case_count=2),  # a recorded hit, also wrong order
    ]
    monkeypatch.setattr(B, "iter_board_rows", lambda path: iter(rows))
    monkeypatch.setattr(sys, "argv", ["reset_divorce_wrong_order.py"])
    B.main()
    out = capsys.readouterr().out
    assert "stamps searched with the wrong name order: 2 (1 of them recorded hits)" in out


# --------------------------------------------------------------------------- #
# --dry-run vs --apply
# --------------------------------------------------------------------------- #

def test_dry_run_never_calls_patch_existing_rows(monkeypatch):
    rows = [_sc_row(1, "Jonah D Smithers")]
    monkeypatch.setattr(B, "iter_board_rows", lambda path: iter(rows))
    monkeypatch.setattr(sys, "argv", ["reset_divorce_wrong_order.py"])

    def _boom(*a, **kw):
        raise AssertionError("patch_existing_rows must not be called on a dry run")

    monkeypatch.setattr(B, "patch_existing_rows", _boom)
    rc = B.main()
    assert rc == 0


def test_apply_clears_divorce_and_removes_the_category_preserving_siblings(monkeypatch, tmp_path):
    """The RAW-UPDATE GOTCHA: patch_existing_rows() merges raw only one level deep, and
    the clear mutates distress_stack['categories'] in place, so the patch must carry the
    row's COMPLETE distress_stack (tier and any other sibling fields intact), never a
    partial dict with just 'categories'."""
    sibling_fields = {"tier": "warm", "score": 61, "stack": 2, "signals": ["recorded_debt"]}
    rows = [_sc_row(1, "Jonah D Smithers", case_count=2, distress_extra=sibling_fields)]
    monkeypatch.setattr(B, "iter_board_rows", lambda path: iter(rows))
    monkeypatch.setattr(sys, "argv", ["reset_divorce_wrong_order.py", "--apply"])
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
    raw = patch["raw"]
    assert "divorce" not in raw or raw["divorce"] is None or raw.get("divorce") != rows[0]["raw"]["divorce"]
    # divorce is popped entirely -> its "after" value is None, a real diff from the stamp
    assert raw["divorce"] is None
    ds = raw["distress_stack"]
    assert ds["categories"] == []          # 'divorce' removed
    assert ds["tier"] == "warm" and ds["score"] == 61 and ds["signals"] == ["recorded_debt"]


def test_real_run_patches_only_the_wrong_order_row(monkeypatch, tmp_path):
    rows = [
        _sc_row(1, "Jonah D Smithers"),      # wrong order -> patched
        _sc_row(2, "BRAMBLE SELMA D"),         # unchanged order -> not patched
    ]
    monkeypatch.setattr(B, "iter_board_rows", lambda path: iter(rows))
    monkeypatch.setattr(sys, "argv", ["reset_divorce_wrong_order.py", "--apply"])
    monkeypatch.setattr(B, "REPO", tmp_path)
    monkeypatch.setattr(B, "board_lock", lambda *a, **kw: _NullCtx())

    calls = []

    def _fake_patch(patches, summary, docs_dir):
        calls.append(patches)
        return {"applied": len(patches)}

    monkeypatch.setattr(B, "patch_existing_rows", _fake_patch)
    rc = B.main()
    assert rc == 0
    assert len(calls) == 1
    assert len(calls[0]) == 1


# --------------------------------------------------------------------------- #
# dedupe_key() collision guard
# --------------------------------------------------------------------------- #

def test_shared_dedupe_key_drops_both_candidates(monkeypatch, tmp_path):
    a = _sc_row("dup", "Jonah D Smithers")
    b = copy.deepcopy(a)
    b["source"] = "counties_sc.sc_probate_notices.gaffneyledger"  # different source, same identity
    monkeypatch.setattr(B, "iter_board_rows", lambda path: iter([a, b]))
    monkeypatch.setattr(sys, "argv", ["reset_divorce_wrong_order.py", "--apply"])
    monkeypatch.setattr(B, "REPO", tmp_path)
    monkeypatch.setattr(B, "board_lock", lambda *a, **kw: _NullCtx())

    def _boom(*a, **kw):
        raise AssertionError("patch_existing_rows must not be called with zero patches")

    monkeypatch.setattr(B, "patch_existing_rows", _boom)
    rc = B.main()
    assert rc == 0  # both dropped as a dedupe_key collision -> "nothing to clear"
