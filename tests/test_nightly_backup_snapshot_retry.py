"""One momentary open failure must not cost the night's backup."""
import importlib.util
import sqlite3
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location(
    "nbb", Path(__file__).resolve().parents[1] / "scripts" / "nightly_board_backup.py")
nbb = importlib.util.module_from_spec(spec)
spec.loader.exec_module(nbb)


def _fail(times, calls):
    def once(dst):
        calls.append(1)
        if len(calls) <= times:
            raise sqlite3.OperationalError("unable to open database file")
        return 7
    return once


def test_retries_then_succeeds(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(nbb, "_snapshot_once", _fail(2, calls))
    monkeypatch.setattr(nbb, "log", lambda m: None)
    assert nbb.snapshot(tmp_path / "s.db", wait=0) == 7
    assert len(calls) == 3


def test_gives_up_after_the_last_try(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(nbb, "_snapshot_once", _fail(9, calls))
    monkeypatch.setattr(nbb, "log", lambda m: None)
    with pytest.raises(sqlite3.OperationalError):
        nbb.snapshot(tmp_path / "s.db", tries=3, wait=0)
    assert len(calls) == 3
