"""Rest rules added 2026-12-24 for lanes that kept re-running with nothing to do."""
import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO = Path(__file__).resolve().parent.parent


def _load(name):
    spec = importlib.util.spec_from_file_location(name, REPO / "scripts" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def _li(queried):
    return SimpleNamespace(raw={"gis": {"queried": True}} if queried else {})


def test_gis_attrs_row_refused_by_the_save_is_not_finished():
    mod = _load("backfill_gis_attrs_boardwide")
    keyed = {"a": _li(True), "b": _li(True), "c": _li(False)}
    assert mod.finished_rows(keyed) == {"a": True, "b": True, "c": False}
    assert mod.finished_rows(keyed, not_saved={"b"}) == {"a": True, "b": False, "c": False}


def test_refused_rows_rest_after_three_passes(tmp_path):
    from foreclosure_scraper.patch_identity import UnreachedRows
    mod = _load("backfill_gis_attrs_boardwide")
    u = UnreachedRows(tmp_path / "u.json")
    keyed = {"shared": _li(True)}
    for _ in range(3):
        assert not u.resting("shared")
        for k, fin in mod.finished_rows(keyed, not_saved={"shared"}).items():
            u.record(k, finished=fin)
    assert u.resting("shared")


@pytest.mark.parametrize("script,marker", [
    ("backfill_mecklenburg_tax", "backfill_mecklenburg_tax.idle"),
    ("backfill_mecklenburg_code_enforcement", "backfill_mecklenburg_code_enforcement.idle"),
    ("backfill_deed_chain_v2", "backfill_deed_chain_v2.idle"),
    ("backfill_gis_attrs_boardwide", "backfill_gis_attrs_boardwide.idle"),
])
def test_a_fresh_idle_marker_ends_the_run_before_any_board_read(script, marker, tmp_path,
                                                                monkeypatch, capsys):
    mod = _load(script)
    (tmp_path / "logs").mkdir()
    (tmp_path / "logs" / marker).write_text("2026-12-24T00:00:00Z\n")
    monkeypatch.setattr(mod, "REPO", tmp_path)
    if hasattr(mod, "_load_resume_skip"):
        monkeypatch.setattr(mod, "_load_resume_skip", lambda: 0)
    argv = [script] + (["--max-rows", "3000"] if script == "backfill_gis_attrs_boardwide" else [])
    monkeypatch.setattr(sys, "argv", argv)

    def boom(*a, **k):
        raise AssertionError("the board was read during a rest")
    for name in ("iter_board_rows", "board_patch_size_state", "patch_existing_rows"):
        if hasattr(mod, name):
            monkeypatch.setattr(mod, name, boom)
    assert mod.main() == 0
    assert "resting:" in capsys.readouterr().out


def test_rest_hours_zero_does_not_rest(tmp_path, monkeypatch):
    mod = _load("backfill_mecklenburg_code_enforcement")
    (tmp_path / "logs").mkdir()
    (tmp_path / "logs" / "backfill_mecklenburg_code_enforcement.idle").write_text("x\n")
    monkeypatch.setattr(mod, "REPO", tmp_path)
    monkeypatch.setattr(sys, "argv", ["x", "--rest-hours", "0"])

    class Reached(Exception):
        pass

    def reached(*a, **k):
        raise Reached
    for name in ("iter_board_rows", "board_patch_size_state"):
        if hasattr(mod, name):
            monkeypatch.setattr(mod, name, reached)
    with pytest.raises(Reached):
        mod.main()
