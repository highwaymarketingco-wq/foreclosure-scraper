"""The checkout-root marker routes a process that was started without BOARD_DB."""
from pathlib import Path

from foreclosure_scraper import board_db


def test_marker_used_when_env_unset(monkeypatch, tmp_path):
    marker = tmp_path / board_db.MARKER_NAME
    marker.write_text(str(tmp_path / "b.db") + "\n", encoding="utf-8")
    monkeypatch.delenv("BOARD_DB", raising=False)
    monkeypatch.delenv("BOARD_DB_NO_MARKER", raising=False)
    monkeypatch.setattr(board_db, "_marker_path", lambda: marker.read_text().strip())
    assert board_db.db_path() == Path(tmp_path / "b.db")


def test_env_wins_over_marker(monkeypatch, tmp_path):
    monkeypatch.setenv("BOARD_DB", str(tmp_path / "env.db"))
    monkeypatch.setattr(board_db, "_marker_path", lambda: str(tmp_path / "marker.db"))
    assert board_db.db_path() == tmp_path / "env.db"


def test_no_marker_env_disables_it(monkeypatch):
    monkeypatch.delenv("BOARD_DB", raising=False)
    monkeypatch.setenv("BOARD_DB_NO_MARKER", "1")
    assert board_db._marker_path() == ""
    assert board_db.db_path() is None
