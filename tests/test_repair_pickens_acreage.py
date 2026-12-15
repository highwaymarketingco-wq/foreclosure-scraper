"""The Pickens acreage-as-value repair must clear exactly the corrupted rows.

parcel_cache once mapped Pickens market_value to CalcAcres. 2,030 leads carried an
acreage (0.59, 1.24, 6.59 ...) as their market value, and the rounded acreage as
assessed_value. The rule is scoped to Pickens SC and must not touch real values or
other counties' cheap-but-genuine land values.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import repair_pickens_acreage_as_value as B  # noqa: E402
from repair_pickens_acreage_as_value import acreage_as_value, plan_changes  # noqa: E402


class _NullCtx:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _row(i, market_value, acreage=None, assessed_value=None, tax_value=None):
    return {"state": "SC", "county": "Pickens", "parcel_id": f"P{i}",
            "street_address": f"{i} Main St", "zip_code": "29601", "case_number": None,
            "source_url": f"https://example.test/{i}", "source": "x", "owner_name": "A",
            "market_value": market_value, "acreage": acreage, "assessed_value": assessed_value,
            "tax_value": tax_value}


def test_acreage_stored_as_value_is_caught():
    assert acreage_as_value("SC", "Pickens", 0.591124577422, 0.591124577422, 1.0)
    assert acreage_as_value("SC", "Pickens", 1.24492774496, 1.18, 1.0)      # CalcAcres vs deeded acres
    assert acreage_as_value("SC", "Pickens", 6.59038371361, 6.44, 7.0)


def test_fractions_of_an_acre_with_a_real_assessed_value_are_caught():
    # 0.24 "dollars" on a parcel whose real assessed value is $46,000
    assert acreage_as_value("SC", "Pickens", 0.24, None, 46000.0)


def test_a_plausible_low_price_not_near_the_acreage_is_kept():
    assert not acreage_as_value("SC", "Pickens", 500.0, 12.0, None)


def test_real_values_are_never_touched():
    assert not acreage_as_value("SC", "Pickens", 85000.0, 0.5, 46000.0)
    assert not acreage_as_value("SC", "Pickens", 1000.0, 1000.0, None)     # not tiny


def test_other_counties_and_missing_values_are_left_alone():
    assert not acreage_as_value("SC", "Spartanburg", 700.0, 0.89, None)    # genuinely cheap land
    assert not acreage_as_value("NC", "Pickens", 0.5, 0.5, None)           # wrong state
    assert not acreage_as_value("SC", "Pickens", None, 0.5, None)
    assert not acreage_as_value("SC", "Pickens", 0, 0.5, None)


def test_county_suffix_is_tolerated():
    assert acreage_as_value("SC", "Pickens County", 0.5, 0.5, 1.0)


def test_only_tiny_companion_values_are_cleared():
    assert plan_changes(0.59, 1.0, None) == {"market_value": True, "assessed_value": True, "tax_value": False}
    assert plan_changes(0.24, 46000.0, None) == {"market_value": True, "assessed_value": False, "tax_value": False}
    assert plan_changes(0.5, 1.0, 2.0)["tax_value"] is True


# --------------------------------------------------------------------------- #
# --apply: streamed rewrite (2026-12-14)
# --------------------------------------------------------------------------- #

def test_apply_clears_only_the_corrupt_columns_on_unique_rows(monkeypatch, tmp_path):
    rows = [
        _row(1, market_value=0.59, acreage=0.59, assessed_value=1.0),     # mv + assessed clear
        _row(2, market_value=0.24, acreage=None, assessed_value=46000.0),  # only mv clears
        _row(3, market_value=85000.0, acreage=0.5, assessed_value=46000.0),  # untouched: real value
    ]
    monkeypatch.setattr(B, "iter_board_rows", lambda path: iter(rows))
    monkeypatch.setattr(sys, "argv", ["repair_pickens_acreage_as_value.py", "--apply"])
    monkeypatch.setattr(B, "REPO", tmp_path)
    monkeypatch.setattr(B, "board_lock", lambda *a, **kw: _NullCtx())

    captured = {}

    def _fake_patch(patches, summary, docs_dir):
        captured["patches"] = patches
        return {"applied": len(patches)}

    monkeypatch.setattr(B, "patch_existing_rows", _fake_patch)
    rc = B.main()
    assert rc == 0
    patches = captured["patches"]
    assert len(patches) == 2
    vals = sorted(patches.values(), key=len)
    assert vals[0] == {"market_value": None}
    assert vals[1] == {"market_value": None, "assessed_value": None}


def test_dry_run_takes_the_dry_run_path_not_apply(monkeypatch):
    """main() without --apply must call the unchanged _dry_run(), never touch
    patch_existing_rows/board_lock. _dry_run() keeps its own lazy, zero-argument
    iter_board_rows() call (unchanged, already safe) -- stub the whole function
    rather than try to intercept that import, or this falls through to the real
    913,536-row board (safe but slow; caught exactly this in flag_unverified_sc_
    phones.py's test earlier today)."""
    called = {"dry_run": False}

    def _stub_dry_run():
        called["dry_run"] = True
        return 0

    def _boom(*a, **kw):
        raise AssertionError("--apply path must not run on a dry run")

    monkeypatch.setattr(B, "_dry_run", _stub_dry_run)
    monkeypatch.setattr(B, "patch_existing_rows", _boom)
    monkeypatch.setattr(B, "board_lock", _boom)
    monkeypatch.setattr(sys, "argv", ["repair_pickens_acreage_as_value.py"])
    rc = B.main()
    assert rc == 0 and called["dry_run"] is True


def test_nothing_to_clear_skips_the_lock(monkeypatch, tmp_path):
    rows = [_row(1, market_value=85000.0, acreage=0.5, assessed_value=46000.0)]
    monkeypatch.setattr(B, "iter_board_rows", lambda path: iter(rows))
    monkeypatch.setattr(sys, "argv", ["repair_pickens_acreage_as_value.py", "--apply"])
    monkeypatch.setattr(B, "REPO", tmp_path)

    def _boom(*a, **kw):
        raise AssertionError("must not be called when there is nothing to clear")

    monkeypatch.setattr(B, "board_lock", _boom)
    monkeypatch.setattr(B, "patch_existing_rows", _boom)
    rc = B.main()
    assert rc == 0


def test_shared_dedupe_key_drops_both_candidates(monkeypatch, tmp_path):
    import copy
    a = _row("dup", market_value=0.59, acreage=0.59, assessed_value=1.0)
    b = copy.deepcopy(a)
    b["source"] = "other_source"
    monkeypatch.setattr(B, "iter_board_rows", lambda path: iter([a, b]))
    monkeypatch.setattr(sys, "argv", ["repair_pickens_acreage_as_value.py", "--apply"])
    monkeypatch.setattr(B, "REPO", tmp_path)
    monkeypatch.setattr(B, "board_lock", lambda *a, **kw: _NullCtx())

    def _boom(*a, **kw):
        raise AssertionError("patch_existing_rows must not be called with zero patches")

    monkeypatch.setattr(B, "patch_existing_rows", _boom)
    rc = B.main()
    assert rc == 0
