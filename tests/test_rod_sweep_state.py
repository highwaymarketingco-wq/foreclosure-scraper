"""scripts/rod_sweep_state.py: the truncated-row exclusion and zero-progress county cooldown
that stop scripts/backfill_rod_lien_priority_sweep.py spinning on the same unproductive
county forever (the real SC Sumter incident, 2026-12-21/22)."""
from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import rod_sweep_state as ss  # noqa: E402


def test_fresh_state_has_nothing_excluded_or_cooling_down(tmp_path):
    state_path = tmp_path / "state.json"
    assert ss.truncated_keys(state_path) == set()
    assert ss.cooled_down_counties(state_path) == set()


def test_record_truncated_adds_to_the_exclusion_set(tmp_path):
    state_path = tmp_path / "state.json"
    ss.record_truncated(state_path, ["k1", "k2"])
    assert ss.truncated_keys(state_path) == {"k1", "k2"}


def test_clear_truncated_removes_specific_keys(tmp_path):
    state_path = tmp_path / "state.json"
    ss.record_truncated(state_path, ["k1", "k2", "k3"])
    ss.clear_truncated(state_path, ["k2"])
    assert ss.truncated_keys(state_path) == {"k1", "k3"}


def test_record_zero_progress_cools_the_county_down(tmp_path):
    state_path = tmp_path / "state.json"
    ss.record_zero_progress(state_path, "SC", "Sumter")
    assert ("SC", "Sumter") in ss.cooled_down_counties(state_path)


def test_a_county_not_recorded_is_never_cooling_down(tmp_path):
    state_path = tmp_path / "state.json"
    ss.record_zero_progress(state_path, "SC", "Sumter")
    assert ("NC", "Durham") not in ss.cooled_down_counties(state_path)


def test_an_expired_cooldown_falls_off(tmp_path):
    import json

    state_path = tmp_path / "state.json"
    ss.record_zero_progress(state_path, "SC", "Sumter")
    state = json.loads(state_path.read_text())
    past = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    state["county_cooldown"]["SC:Sumter"] = past
    state_path.write_text(json.dumps(state))

    assert ("SC", "Sumter") not in ss.cooled_down_counties(state_path)


def test_clear_county_cooldown_removes_it_explicitly(tmp_path):
    state_path = tmp_path / "state.json"
    ss.record_zero_progress(state_path, "SC", "Sumter")
    ss.clear_county_cooldown(state_path, "SC", "Sumter")
    assert ("SC", "Sumter") not in ss.cooled_down_counties(state_path)


def test_truncated_and_cooldown_are_independent(tmp_path):
    state_path = tmp_path / "state.json"
    ss.record_truncated(state_path, ["k1"])
    ss.record_zero_progress(state_path, "NC", "Rutherford")
    assert ss.truncated_keys(state_path) == {"k1"}
    assert ("NC", "Rutherford") in ss.cooled_down_counties(state_path)
    # clearing one does not touch the other
    ss.clear_truncated(state_path, ["k1"])
    assert ("NC", "Rutherford") in ss.cooled_down_counties(state_path)
