"""scripts/reset_divorce_slow_rounds.py -- streaming --apply rewrite (2026-12-14).

in_scope()/suspect_rounds()/is_suspect()/_dry_run() are unchanged and already
covered by tests/test_reset_divorce_slow_rounds.py (pure-function tests, plus
_dry_run() was already streaming). These tests cover the NEW _apply_run(): two
small streaming passes (a tiny fetched_at Counter, then a bounded Listing+patch
pass for only the is_suspect() rows) replacing the old load_board()+write_artifact()
call, writing via patch_existing_rows() with the lock narrowed to just that write.
"""
from __future__ import annotations

import copy
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import reset_divorce_slow_rounds as B  # noqa: E402

SMALL = "2026-09-18T03:25:41.109530+00:00"     # a small pre-fix round -> suspect
HEALTHY = "2026-09-18T08:17:00.000000+00:00"   # a healthy round -> not suspect


class _NullCtx:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _sc_row(i, owner="John Smith", fetched_at=SMALL, case_count=0, distress_extra=None,
            county="Cherokee", round_count=10, source="national.foreclosure_dot_com"):
    """A row stamped in a round of `round_count` leads sharing `fetched_at` -- callers
    pass enough same-`fetched_at` rows (via `round_count` siblings) for suspect_rounds()
    to classify it as small/healthy per SMALL_ROUND_MAX; this helper itself only builds
    ONE row, the siblings are built separately in each test."""
    ds = {"tier": "warm", "categories": []}
    if distress_extra:
        ds.update(distress_extra)
    return {
        "state": "SC", "county": county, "parcel_id": f"P{i}", "street_address": f"{i} Main St",
        "zip_code": "29601", "case_number": None, "source_url": f"https://example.test/{i}",
        "source": source, "owner_name": owner,
        "raw": {"divorce": {"fetched_at": fetched_at, "case_count": case_count},
                "distress_stack": ds},
    }


def _round(fetched_at, n, start=0):
    """n distinct SC person-owned negative rows all stamped with the same fetched_at,
    i.e. one round of size n."""
    return [_sc_row(start + i, owner=f"Person {start + i}", fetched_at=fetched_at)
            for i in range(n)]


def test_small_pre_fix_round_is_cleared_healthy_round_is_not(monkeypatch, tmp_path):
    rows = _round(SMALL, 5) + _round(HEALTHY, 200)  # 5 <= SMALL_ROUND_MAX, 200 is not
    monkeypatch.setattr(B, "iter_board_rows", lambda path: iter(copy.deepcopy(rows)))
    monkeypatch.setattr(sys, "argv", ["reset_divorce_slow_rounds.py", "--apply"])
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
    assert len(calls[0]) == 5  # only the 5 small-round rows, none of the 200 healthy-round rows


def test_positives_and_companies_in_a_small_round_are_left_alone(monkeypatch, tmp_path):
    rows = (
        _round(SMALL, 5)
        + [_sc_row(100, owner="Won Case", fetched_at=SMALL, case_count=2)]   # positive
        + [_sc_row(101, owner="Acme Holdings LLC", fetched_at=SMALL)]          # entity
    )
    monkeypatch.setattr(B, "iter_board_rows", lambda path: iter(copy.deepcopy(rows)))
    monkeypatch.setattr(sys, "argv", ["reset_divorce_slow_rounds.py", "--apply"])
    monkeypatch.setattr(B, "REPO", tmp_path)
    monkeypatch.setattr(B, "board_lock", lambda *a, **kw: _NullCtx())

    calls = []
    monkeypatch.setattr(B, "patch_existing_rows",
                        lambda patches, summary, docs_dir: calls.append(patches) or {"applied": len(patches)})
    rc = B.main()
    assert rc == 0
    assert len(calls[0]) == 5  # the positive and the entity are excluded


def test_apply_clears_divorce_preserving_distress_stack_siblings(monkeypatch, tmp_path):
    """RAW-UPDATE GOTCHA: the clear mutates distress_stack['categories'] in place, so the
    patch must carry the row's COMPLETE distress_stack, not a partial dict."""
    sibling_fields = {"tier": "warm", "score": 48, "stack": 1, "signals": ["recorded_debt"],
                      "categories": ["divorce"]}
    rows = _round(SMALL, 4)
    rows[0]["raw"]["distress_stack"] = dict(sibling_fields)
    monkeypatch.setattr(B, "iter_board_rows", lambda path: iter(copy.deepcopy(rows)))
    monkeypatch.setattr(sys, "argv", ["reset_divorce_slow_rounds.py", "--apply"])
    monkeypatch.setattr(B, "REPO", tmp_path)
    monkeypatch.setattr(B, "board_lock", lambda *a, **kw: _NullCtx())

    captured = {}

    def _fake_patch(patches, summary, docs_dir):
        captured["patches"] = patches
        return {"applied": len(patches)}

    monkeypatch.setattr(B, "patch_existing_rows", _fake_patch)
    rc = B.main()
    assert rc == 0

    key0 = B._dedupe_key(B.Listing.model_construct(
        **{k: rows[0].get(k) for k in B._IDENTITY_FIELDS}))
    patch = captured["patches"][key0]["raw"]
    assert patch["divorce"] is None
    ds = patch["distress_stack"]
    assert ds["categories"] == []  # 'divorce' removed
    assert ds["tier"] == "warm" and ds["score"] == 48 and ds["signals"] == ["recorded_debt"]


def test_dry_run_still_works_unchanged(monkeypatch, capsys):
    """_dry_run() is untouched by this rewrite -- confirm --apply vs default routing
    in main() still dispatches correctly (not a behavior test of _dry_run() itself,
    which has its own test coverage and its own board-reading convention). _dry_run()
    is stubbed here too: unmocked, it reads the REAL production board (its own
    zero-argument iter_board_rows() call, resolved relative to cwd) -- safe (read-only,
    streaming) but exactly the kind of accidental real-board coupling a unit test
    should never do."""
    monkeypatch.setattr(sys, "argv", ["reset_divorce_slow_rounds.py"])

    called = {"apply": False, "dry_run": False}

    def _boom_apply():
        called["apply"] = True
        return 0

    def _stub_dry_run():
        called["dry_run"] = True
        return 0

    monkeypatch.setattr(B, "_apply_run", _boom_apply)
    monkeypatch.setattr(B, "_dry_run", _stub_dry_run)
    rc = B.main()
    assert rc == 0
    assert called["dry_run"] is True
    assert called["apply"] is False


def test_nothing_suspect_clears_nothing(monkeypatch, tmp_path):
    rows = _round(HEALTHY, 150)  # 150 > SMALL_ROUND_MAX (120) -> genuinely healthy, not suspect
    monkeypatch.setattr(B, "iter_board_rows", lambda path: iter(copy.deepcopy(rows)))
    monkeypatch.setattr(sys, "argv", ["reset_divorce_slow_rounds.py", "--apply"])
    monkeypatch.setattr(B, "REPO", tmp_path)
    monkeypatch.setattr(B, "board_lock", lambda *a, **kw: _NullCtx())

    def _boom(*a, **kw):
        raise AssertionError("patch_existing_rows must not be called when nothing is suspect")

    monkeypatch.setattr(B, "patch_existing_rows", _boom)
    rc = B.main()
    assert rc == 0


# --------------------------------------------------------------------------- #
# dedupe_key() collision guard
# --------------------------------------------------------------------------- #

def test_shared_dedupe_key_drops_both_candidates(monkeypatch, tmp_path):
    a = _sc_row("dup", fetched_at=SMALL)
    siblings = _round(SMALL, 4, start=1)  # pad the round so it still counts as "small" (<=120)
    b = copy.deepcopy(a)
    b["source"] = "counties_sc.sc_rod_acclaim"  # different source, same identity fields
    rows = [a, b] + siblings
    monkeypatch.setattr(B, "iter_board_rows", lambda path: iter(copy.deepcopy(rows)))
    monkeypatch.setattr(sys, "argv", ["reset_divorce_slow_rounds.py", "--apply"])
    monkeypatch.setattr(B, "REPO", tmp_path)
    monkeypatch.setattr(B, "board_lock", lambda *a, **kw: _NullCtx())

    calls = []
    monkeypatch.setattr(B, "patch_existing_rows",
                        lambda patches, summary, docs_dir: calls.append(patches) or {"applied": len(patches)})
    rc = B.main()
    assert rc == 0
    (patches,) = calls
    key = B._dedupe_key(B.Listing.model_construct(**{k: a.get(k) for k in B._IDENTITY_FIELDS}))
    assert key not in patches  # the colliding pair dropped; the 4 siblings still cleared
    assert len(patches) == 4
