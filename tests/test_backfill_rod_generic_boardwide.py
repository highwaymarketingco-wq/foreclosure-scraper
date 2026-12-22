"""scripts/backfill_rod_generic_boardwide.py: raw['rod'] production for the NC ROD platform
families cleared 2026-12-21 (nc_cott_v4, nc_lookup, nc_tyler), with the owner's same-day
safety conditions -- county benching on a wall, family pause on 3 walls/24h, a 500/5000
lookup checkpoint. No real network: every test fakes the board and the state file."""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import backfill_rod_generic_boardwide as mod  # noqa: E402
import rod_wall_state as ws  # noqa: E402

_ROWS = [
    {"state": "NC", "county": "Rutherford County", "owner_name": "SMITH JOHN",
     "case_number": "24SP001", "raw": {}},
    {"state": "NC", "county": "Rutherford", "owner_name": None, "defendant": "DOE JANE",
     "case_number": "24SP002", "raw": {}},
    {"state": "NC", "county": "Rutherford", "owner_name": "ALREADY DONE",
     "case_number": "24SP003", "raw": {"rod": {"instrument_count": 1}}},
    {"state": "NC", "county": "Rutherford", "owner_name": None, "defendant": None,
     "case_number": "24SP004", "raw": {}},
    {"state": "NC", "county": "Alamance", "owner_name": "OTHER COUNTY OWNER",
     "case_number": "24SP005", "raw": {}},
    {"state": "SC", "county": "Rutherford", "owner_name": "WRONG STATE",
     "case_number": "24SP006", "raw": {}},
]


def _fake_iter(docs_path):
    for r in _ROWS:
        yield dict(r)


def test_count_eligible_counts_owner_name_or_defendant_no_existing_rod(monkeypatch, tmp_path):
    monkeypatch.setattr(mod, "iter_board_rows", _fake_iter)
    n = mod.count_eligible(tmp_path, "nc_cott_v4")
    # Rutherford+Alamance are nc_cott_v4 counties: SMITH JOHN (owner_name), DOE JANE
    # (defendant fallback), OTHER COUNTY OWNER. Excluded: no-name row, already-done row,
    # wrong-state row.
    assert n == 3


def test_count_eligible_excludes_benched_counties(monkeypatch, tmp_path):
    monkeypatch.setattr(mod, "iter_board_rows", _fake_iter)
    n = mod.count_eligible(tmp_path, "nc_cott_v4", benched={"Rutherford"})
    assert n == 1  # only Alamance's OTHER COUNTY OWNER remains


def test_eligible_rows_sets_owner_name_from_defendant_fallback(monkeypatch, tmp_path):
    monkeypatch.setattr(mod, "iter_board_rows", _fake_iter)
    rows = mod.eligible_rows(tmp_path, "nc_cott_v4", limit=10, benched=set())
    owners = {li.owner_name for _, li in rows}
    assert "DOE JANE" in owners  # came from defendant, not owner_name
    assert "ALREADY DONE" not in owners
    assert "WRONG STATE" not in owners


def test_eligible_rows_respects_limit(monkeypatch, tmp_path):
    monkeypatch.setattr(mod, "iter_board_rows", _fake_iter)
    rows = mod.eligible_rows(tmp_path, "nc_cott_v4", limit=1, benched=set())
    assert len(rows) == 1


def test_family_counties_restricts_nc_cchs_classic_to_surry():
    # real ROD_CONFIG, no monkeypatch: Orange and Stanly stay off this driver (Hermes's
    # lane) even though ROD_CONFIG lists all three under nc_cchs_classic.
    counties = mod.family_counties("nc_cchs_classic")
    assert counties == ["Surry"]


def test_family_counties_is_unrestricted_for_a_family_with_no_entry():
    assert "RESTRICTED_COUNTIES" in dir(mod)
    assert "nc_cott_v4" not in mod.RESTRICTED_COUNTIES


def test_wall_labels_nc_cchs_classic_blocked_for_plain_http_others_walled():
    assert mod.WALL_LABELS.get("nc_cchs_classic") == "blocked for plain HTTP"
    assert mod.WALL_LABELS.get("nc_cott_v4", "walled") == "walled"
    assert mod.WALL_LABELS.get("nc_lookup", "walled") == "walled"
    assert mod.WALL_LABELS.get("nc_tyler", "walled") == "walled"


def test_cleared_families_includes_nc_cchs_classic_with_its_env_flag():
    assert mod.CLEARED_FAMILIES["nc_cchs_classic"] == "FORECLOSURE_NC_CCHS_CLASSIC_ROD"


def test_search_failed_re_extracts_county_from_a_real_log_line():
    line = ('2026-12-22 01:44:25 [warning  ] nc_rod.search_failed           county=Stanly '
            'error="ConnectTimeout: ..." platform=cchs_classic')
    assert mod._SEARCH_FAILED_RE.findall(line) == ["Stanly"]


def test_3_search_failed_lines_for_one_county_cross_the_host_unreachable_threshold(tmp_path, capsys):
    buf = ("nc_rod.search_failed county=Stanly error=X\n"
           "nc_rod.search_failed county=Stanly error=X\n"
           "nc_rod.search_failed county=Durham error=X\n"
           "nc_rod.search_failed county=Stanly error=X\n")
    from collections import Counter
    counts = Counter(mod._SEARCH_FAILED_RE.findall(buf))
    unreachable = sorted(c for c, n in counts.items() if n >= mod.HOST_UNREACHABLE_THRESHOLD)
    assert unreachable == ["Stanly"]  # Durham only failed once, below the threshold

    state_path = tmp_path / "state.json"
    wr = ws.record_walls(state_path, "nc_cchs_classic", unreachable, label="host unreachable")
    st = ws.status(state_path, "nc_cchs_classic")
    assert st["benched_labels"]["Stanly"] == "host unreachable"
    assert "Durham" not in st["benched_counties"]


def test_enrich_with_timeout_returns_timed_out_flag_when_the_call_hangs(monkeypatch):
    async def _hangs_forever(listings):
        await asyncio.sleep(10)
        return {"searched": 999}  # never reached
    monkeypatch.setattr(mod, "enrich_generic_rod", _hangs_forever)
    monkeypatch.setattr(mod, "CHUNK_TIMEOUT_S", 0.05)
    result = asyncio.run(mod._enrich_with_timeout([]))
    assert result == {"timed_out": True}


def test_enrich_with_timeout_passes_through_a_normal_result(monkeypatch):
    async def _fast(listings):
        return {"searched": 5}
    monkeypatch.setattr(mod, "enrich_generic_rod", _fast)
    monkeypatch.setattr(mod, "CHUNK_TIMEOUT_S", 5)
    result = asyncio.run(mod._enrich_with_timeout([]))
    assert result == {"searched": 5}


def test_county_start_re_extracts_county_from_a_real_log_line():
    line = "2026-12-22 08:12:34 [info     ] generic_rod.county_start       county=McDowell module=nc_lookup targets=33"
    assert mod._COUNTY_START_RE.findall(line) == ["McDowell"]


def test_a_chunk_timeout_benches_every_county_that_was_started_as_host_unreachable(tmp_path):
    # Mirrors main()'s own handling: on stats["timed_out"], every county_start line in the
    # chunk's captured buffer is benched, since a hung chunk gives no way to tell which
    # specific county caused it (unlike 3 consecutive search_failed lines for ONE county).
    buf = ("generic_rod.county_start county=McDowell module=nc_lookup targets=33\n"
           "generic_rod.county_start county=Transylvania module=nc_lookup targets=27\n")
    counties = sorted(set(mod._COUNTY_START_RE.findall(buf)))
    assert counties == ["McDowell", "Transylvania"]
    state_path = tmp_path / "state.json"
    wr = ws.record_walls(state_path, "nc_lookup", counties, label="host unreachable")
    st = ws.status(state_path, "nc_lookup")
    assert st["benched_labels"] == {"McDowell": "host unreachable", "Transylvania": "host unreachable"}


def test_orange_is_structurally_unreachable_via_restricted_counties():
    # nc_cchs_classic is the only family Orange appears under in ROD_CONFIG (per Hermes's
    # 2026-12-22 probe); RESTRICTED_COUNTIES already allows only Surry for that family, so
    # this driver was never reachable for Orange in the first place -- no extra guard needed,
    # but this test pins that fact down so a future RESTRICTED_COUNTIES edit cannot reopen it.
    assert "Orange" not in mod.RESTRICTED_COUNTIES.get("nc_cchs_classic", set())
    assert mod.family_counties("nc_cchs_classic") == ["Surry"]


def test_main_family_flag_refuses_a_paused_family(monkeypatch, tmp_path, capsys):
    state_path = tmp_path / "state.json"
    ws.record_walls(state_path, "nc_cott_v4", ["A"])
    ws.record_walls(state_path, "nc_cott_v4", ["B"])
    ws.record_walls(state_path, "nc_cott_v4", ["C"])
    monkeypatch.setattr(mod, "STATE_PATH", state_path)
    monkeypatch.setattr(sys, "argv", ["prog", "--family", "nc_cott_v4"])
    assert mod.main() == 1
    assert "paused" in capsys.readouterr().out.lower()


def test_main_family_flag_refuses_a_checkpointed_family(monkeypatch, tmp_path, capsys):
    state_path = tmp_path / "state.json"
    ws.add_lookups(state_path, "nc_tyler", 500)
    monkeypatch.setattr(mod, "STATE_PATH", state_path)
    monkeypatch.setattr(sys, "argv", ["prog", "--family", "nc_tyler"])
    assert mod.main() == 1
    assert "checkpoint" in capsys.readouterr().out.lower()


def test_clear_checkpoint_removes_the_block(monkeypatch, tmp_path, capsys):
    state_path = tmp_path / "state.json"
    ws.add_lookups(state_path, "nc_tyler", 500)
    monkeypatch.setattr(mod, "STATE_PATH", state_path)
    monkeypatch.setattr(sys, "argv", ["prog", "--family", "nc_tyler", "--clear-checkpoint"])
    assert mod.main() == 0
    assert ws.status(state_path, "nc_tyler")["checkpoint"] is None


def test_clear_checkpoint_stops_it_recrossing_on_the_next_chunk(monkeypatch, tmp_path):
    # 2026-12-22 live bug: nc_cott_v4 and nc_lookup were each hand-checked and cleared at
    # 540, then both re-tripped handcheck_500 on the very next chunk at 600 -- clearing
    # popped the block but total stayed >= 500, so the next add_lookups() call re-set it.
    # --clear-checkpoint must record the clear so it sticks past the next increment.
    state_path = tmp_path / "state.json"
    ws.add_lookups(state_path, "nc_cott_v4", 540)
    assert ws.status(state_path, "nc_cott_v4")["checkpoint"] == "handcheck_500"
    monkeypatch.setattr(mod, "STATE_PATH", state_path)
    monkeypatch.setattr(sys, "argv", ["prog", "--family", "nc_cott_v4", "--clear-checkpoint"])
    assert mod.main() == 0
    r = ws.add_lookups(state_path, "nc_cott_v4", 60)  # total now 600, still >= 500
    assert r["crossed"] is None
    assert ws.status(state_path, "nc_cott_v4")["checkpoint"] is None


def test_main_status_prints_without_touching_the_network(monkeypatch, tmp_path, capsys):
    state_path = tmp_path / "state.json"
    monkeypatch.setattr(mod, "STATE_PATH", state_path)
    monkeypatch.setattr(sys, "argv", ["prog", "--status"])
    assert mod.main() == 0
    out = capsys.readouterr().out
    assert "nc_cott_v4" in out and "nc_lookup" in out and "nc_tyler" in out


def test_main_list_refuses_no_network_and_shows_benched(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(mod, "iter_board_rows", _fake_iter)
    state_path = tmp_path / "state.json"
    ws.record_walls(state_path, "nc_cott_v4", ["Rutherford"])
    monkeypatch.setattr(mod, "STATE_PATH", state_path)
    monkeypatch.setattr(sys, "argv", ["prog", "--list"])
    assert mod.main() == 0
    out = capsys.readouterr().out
    assert "nc_cott_v4" in out
    assert "Rutherford" in out


def test_main_auto_pick_returns_3_when_every_family_paused_or_empty(monkeypatch, tmp_path):
    monkeypatch.setattr(mod, "iter_board_rows", lambda p: iter(()))
    state_path = tmp_path / "state.json"
    monkeypatch.setattr(mod, "STATE_PATH", state_path)
    monkeypatch.setattr(sys, "argv", ["prog"])
    assert mod.main() == 3
