"""scripts/rod_wall_state.py: the 24h county cooldown, 3-strikes family pause, and
500/5000 lookup checkpoint bookkeeping for scripts/backfill_rod_generic_boardwide.py."""
from __future__ import annotations

import sys
from datetime import timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import rod_wall_state as ws  # noqa: E402


def test_a_fresh_state_file_has_nothing_benched_or_paused(tmp_path):
    state_path = tmp_path / "state.json"
    st = ws.status(state_path, "nc_tyler")
    assert st["benched_counties"] == set()
    assert st["family_paused_until"] is None
    assert st["lookups_done"] == 0
    assert st["checkpoint"] is None


def test_record_walls_benches_the_county_for_24h(tmp_path):
    state_path = tmp_path / "state.json"
    ws.record_walls(state_path, "nc_ors", ["Guilford"])
    st = ws.status(state_path, "nc_ors")
    assert "Guilford" in st["benched_counties"]


def test_record_walls_defaults_to_the_walled_label(tmp_path):
    state_path = tmp_path / "state.json"
    ws.record_walls(state_path, "nc_tyler", ["Durham"])
    st = ws.status(state_path, "nc_tyler")
    assert st["benched_labels"]["Durham"] == "walled"


def test_record_walls_stores_a_custom_label_per_county(tmp_path):
    state_path = tmp_path / "state.json"
    ws.record_walls(state_path, "nc_cchs_classic", ["Surry"], label="blocked for plain HTTP")
    st = ws.status(state_path, "nc_cchs_classic")
    assert st["benched_labels"]["Surry"] == "blocked for plain HTTP"


def test_a_pre_existing_state_file_without_wall_labels_still_loads(tmp_path):
    """A state file written before wall_labels existed (just walled_counties/family_walls_24h/
    etc.) must not crash status() -- _load() backfills the missing key."""
    import json

    state_path = tmp_path / "state.json"
    state_path.write_text(json.dumps({
        "walled_counties": {}, "family_walls_24h": {}, "family_paused_until": {},
        "lookups_done": {}, "checkpoint": {},
    }))
    st = ws.status(state_path, "nc_tyler")
    assert st["benched_labels"] == {}


def test_three_walled_counties_in_24h_pauses_the_whole_family(tmp_path):
    state_path = tmp_path / "state.json"
    ws.record_walls(state_path, "nc_cchs_classic", ["Orange"])
    ws.record_walls(state_path, "nc_cchs_classic", ["Stanly"])
    r = ws.record_walls(state_path, "nc_cchs_classic", ["Surry"])
    assert r["strikes_24h"] == 3
    assert r["family_paused"] is True
    st = ws.status(state_path, "nc_cchs_classic")
    assert st["family_paused_until"] is not None


def test_two_walled_counties_does_not_pause_the_family(tmp_path):
    state_path = tmp_path / "state.json"
    ws.record_walls(state_path, "nc_ors", ["Guilford"])
    r = ws.record_walls(state_path, "nc_ors", ["Forsyth"])
    assert r["strikes_24h"] == 2
    assert r["family_paused"] is False


def test_a_wall_older_than_24h_does_not_count_toward_the_strike_or_the_bench(tmp_path, monkeypatch):
    import json
    from datetime import datetime, timezone

    state_path = tmp_path / "state.json"
    ws.record_walls(state_path, "nc_ors", ["Guilford"])

    # backdate the one recorded wall past the 24h cooldown
    state = json.loads(state_path.read_text())
    old = (datetime.now(timezone.utc) - timedelta(hours=25)).isoformat()
    state["walled_counties"]["Guilford"] = old
    state["family_walls_24h"]["nc_ors"] = [old]
    state_path.write_text(json.dumps(state))

    st = ws.status(state_path, "nc_ors")
    assert st["benched_counties"] == set()

    r = ws.record_walls(state_path, "nc_ors", ["Forsyth"])
    assert r["strikes_24h"] == 1  # the stale one was pruned, not counted


def test_add_lookups_crosses_the_500_handcheck_checkpoint(tmp_path):
    state_path = tmp_path / "state.json"
    r = ws.add_lookups(state_path, "nc_cott_v4", 499)
    assert r["crossed"] is None
    r = ws.add_lookups(state_path, "nc_cott_v4", 1)
    assert r["crossed"] == "handcheck_500"
    assert r["total"] == 500
    st = ws.status(state_path, "nc_cott_v4")
    assert st["checkpoint"] == "handcheck_500"


def test_add_lookups_does_not_recross_the_same_checkpoint_twice(tmp_path):
    state_path = tmp_path / "state.json"
    ws.add_lookups(state_path, "nc_cott_v4", 500)
    r = ws.add_lookups(state_path, "nc_cott_v4", 10)
    assert r["crossed"] is None  # still past 500, nothing new to flag


def test_add_lookups_crosses_the_5000_hard_stop_checkpoint(tmp_path):
    state_path = tmp_path / "state.json"
    ws.add_lookups(state_path, "nc_lookup", 4999)
    r = ws.add_lookups(state_path, "nc_lookup", 1)
    assert r["crossed"] == "stop_5000"
    st = ws.status(state_path, "nc_lookup")
    assert st["checkpoint"] == "stop_5000"


def test_a_checkpoint_recorded_as_cleared_ever_does_not_recross(tmp_path):
    # 2026-12-22: clearing a checkpoint (popping state["checkpoint"]) is not enough on its
    # own -- lookups_done only grows, so the very next add_lookups() call saw total still
    # >= 500 and re-set handcheck_500 immediately. checkpoint_cleared_ever is what a real
    # clear must also update so this doesn't recross once a family is past the threshold.
    import json

    state_path = tmp_path / "state.json"
    ws.add_lookups(state_path, "nc_cott_v4", 500)
    assert ws.status(state_path, "nc_cott_v4")["checkpoint"] == "handcheck_500"

    state = json.loads(state_path.read_text())
    state["checkpoint"].pop("nc_cott_v4", None)
    state.setdefault("checkpoint_cleared_ever", {})["nc_cott_v4"] = ["handcheck_500"]
    state_path.write_text(json.dumps(state))

    r = ws.add_lookups(state_path, "nc_cott_v4", 100)  # total now 600, still >= 500
    assert r["crossed"] is None
    assert ws.status(state_path, "nc_cott_v4")["checkpoint"] is None


def test_stop_5000_also_does_not_recross_once_cleared_ever(tmp_path):
    # Realistic incremental growth (each threshold crossed and cleared in its own call,
    # as real chunks of tens of lookups do) -- not one jump past both at once, which only
    # ever records the later-overwriting checkpoint name into a single clear.
    import json

    state_path = tmp_path / "state.json"
    ws.add_lookups(state_path, "nc_lookup", 500)  # crosses handcheck_500
    state = json.loads(state_path.read_text())
    state["checkpoint"].pop("nc_lookup", None)
    state.setdefault("checkpoint_cleared_ever", {})["nc_lookup"] = ["handcheck_500"]
    state_path.write_text(json.dumps(state))

    ws.add_lookups(state_path, "nc_lookup", 4500)  # total 5000, crosses stop_5000
    assert ws.status(state_path, "nc_lookup")["checkpoint"] == "stop_5000"
    state = json.loads(state_path.read_text())
    state["checkpoint"].pop("nc_lookup", None)
    state["checkpoint_cleared_ever"]["nc_lookup"].append("stop_5000")
    state_path.write_text(json.dumps(state))

    r = ws.add_lookups(state_path, "nc_lookup", 10)  # total 5010, still >= both thresholds
    assert r["crossed"] is None
    assert ws.status(state_path, "nc_lookup")["checkpoint"] is None


def test_clearing_the_checkpoint_lets_status_report_none_again(tmp_path):
    import json

    state_path = tmp_path / "state.json"
    ws.add_lookups(state_path, "nc_tyler", 500)
    assert ws.status(state_path, "nc_tyler")["checkpoint"] == "handcheck_500"

    state = json.loads(state_path.read_text())
    state["checkpoint"].pop("nc_tyler", None)
    state_path.write_text(json.dumps(state))

    assert ws.status(state_path, "nc_tyler")["checkpoint"] is None


def test_families_track_lookups_independently(tmp_path):
    state_path = tmp_path / "state.json"
    ws.add_lookups(state_path, "nc_cott_v4", 100)
    st_cott = ws.status(state_path, "nc_cott_v4")
    st_lookup = ws.status(state_path, "nc_lookup")
    assert st_cott["lookups_done"] == 100
    assert st_lookup["lookups_done"] == 0


def test_benched_counties_is_global_not_family_scoped(tmp_path):
    """Documents the module's own stated scope limit: county keys are bare names, not
    state-qualified, so a bench applies across every family's status() call. Safe today
    because ROD_CONFIG has no county-name collisions across families -- see the module
    docstring."""
    state_path = tmp_path / "state.json"
    ws.record_walls(state_path, "nc_lookup", ["Transylvania"])
    assert "Transylvania" in ws.status(state_path, "nc_lookup")["benched_counties"]
    assert "Transylvania" in ws.status(state_path, "nc_cott_v4")["benched_counties"]
