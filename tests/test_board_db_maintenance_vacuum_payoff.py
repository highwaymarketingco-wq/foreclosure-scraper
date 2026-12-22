"""scripts/board_db_maintenance.py's VACUUM payoff gate (2026-12-22): VACUUM's own
exclusive hold can run for a long time -- 996s measured on VM3 to reclaim 320MB of an
8.6GB database, only 3.7% -- so it should not run just because the disk-margin rule
(_vacuum_fits) says there is room to spare. Covers:
  1. _vacuum_payoff() reports a real freelist_count/page_count ratio, computed from a
     database that actually has free pages to reclaim after a DELETE.
  2. run()'s VACUUM decision composes the disk-margin check with the payoff check --
     either one failing skips VACUUM, with a skip reason that says which, and
     --vacuum-min-reclaim-pct 0 disables the payoff gate so the margin rule alone decides
     (matches VM1's/Mac's existing behavior, which passes 0 implicitly via --skip-vacuum
     instead -- this is the path for a machine that wants the margin rule without this gate).
  3. The gate does not block VACUUM when the payoff is actually worth it.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import board_db_maintenance as bdm  # noqa: E402

from foreclosure_scraper import board_db  # noqa: E402


@pytest.fixture
def board(tmp_path, monkeypatch):
    monkeypatch.setenv("BOARD_DB_NO_MARKER", "1")
    path = tmp_path / "board.db"
    with board_db.closing(board_db.connect(path)) as conn:
        conn.execute("CREATE TABLE _scratch (blob TEXT)")
        conn.executemany("INSERT INTO _scratch VALUES (?)", [("x" * 2000,) for _ in range(800)])
    return path


def test_vacuum_payoff_reports_a_real_freelist_ratio(board):
    before = bdm._vacuum_payoff(board)
    assert before["freelist_count"] == 0  # nothing deleted yet -- no free pages to reclaim

    with board_db.closing(board_db.connect(board)) as conn:
        conn.execute("DELETE FROM _scratch")

    after = bdm._vacuum_payoff(board)
    assert after["freelist_count"] > 0
    assert after["estimated_reclaim_pct"] > 10.0  # most of the file is now free pages
    assert after["estimated_reclaim_bytes"] == after["freelist_count"] * after["page_size"]


def test_run_skips_vacuum_when_payoff_is_below_the_minimum(board, tmp_path, monkeypatch):
    monkeypatch.setattr(bdm, "_vacuum_payoff", lambda db_path: {
        "page_count": 1000, "freelist_count": 37, "page_size": 4096,
        "estimated_reclaim_bytes": 37 * 4096, "estimated_reclaim_pct": 3.7,
    })
    result = bdm.run(board, tmp_path, apply=True, vacuum_margin=0.0, wait=5,
                      vacuum_min_reclaim_pct=10.0)
    assert result["vacuum_eligible"] is False
    assert "estimated reclaim 3.7% < 10%" in result["vacuum_skipped"]
    assert "vacuum_seconds" not in result


def test_run_vacuums_when_payoff_clears_the_minimum(board, tmp_path, monkeypatch):
    monkeypatch.setattr(bdm, "_vacuum_payoff", lambda db_path: {
        "page_count": 1000, "freelist_count": 400, "page_size": 4096,
        "estimated_reclaim_bytes": 400 * 4096, "estimated_reclaim_pct": 40.0,
    })
    result = bdm.run(board, tmp_path, apply=True, vacuum_margin=0.0, wait=5,
                      vacuum_min_reclaim_pct=10.0)
    assert result["vacuum_eligible"] is True
    assert "vacuum_seconds" in result
    assert "vacuum_skipped" not in result


def test_vacuum_min_reclaim_pct_zero_disables_the_payoff_gate(board, tmp_path, monkeypatch):
    monkeypatch.setattr(bdm, "_vacuum_payoff", lambda db_path: {
        "page_count": 1000, "freelist_count": 0, "page_size": 4096,
        "estimated_reclaim_bytes": 0, "estimated_reclaim_pct": 0.0,
    })
    result = bdm.run(board, tmp_path, apply=True, vacuum_margin=0.0, wait=5,
                      vacuum_min_reclaim_pct=0.0)
    assert result["vacuum_eligible"] is True
    assert "vacuum_seconds" in result


def test_margin_failure_still_reports_its_own_reason_not_the_payoff_ones(
        board, tmp_path, monkeypatch):
    monkeypatch.setattr(bdm, "_vacuum_payoff", lambda db_path: {
        "page_count": 1000, "freelist_count": 400, "page_size": 4096,
        "estimated_reclaim_bytes": 400 * 4096, "estimated_reclaim_pct": 40.0,
    })
    result = bdm.run(board, tmp_path, apply=True, vacuum_margin=1_000_000.0, wait=5,
                      vacuum_min_reclaim_pct=10.0)
    assert result["vacuum_eligible"] is False
    assert "free" in result["vacuum_skipped"] and "x db" in result["vacuum_skipped"]
