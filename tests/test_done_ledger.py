"""The done ledger and its checker: scripts/build_done_ledger.py, scripts/check_done_ledger.py."""
import json
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import build_done_ledger as B  # noqa: E402
import check_done_ledger as C  # noqa: E402

COUNTIES = {"wake": {"NC"}, "greenville": {"SC"}, "york": {"SC"}, "person": {"NC"}, "gates": {"NC"}}

LEDGER = """# Done ledger

## Manual entries

<!-- manual:start -->
| date | kind | state | county | subject | status | evidence | note |
|---|---|---|---|---|---|---|---|
| 2026-12-21 | backfill | NC | Rowan | multiyear_tax | done | commit abc1234 | Rowan multiyear tax backfill finished |
<!-- manual:end -->

## Generated (4)

| date | kind | state | county | subject | status | evidence | note |
|---|---|---|---|---|---|---|---|
| 2026-12-01 | dead-end | NC | Gates | tax_lien | closed, do not redo | memory project_gates | Gates NC tax_lien portal returns HTTP 500 |
| 2026-11-16 | dead-end | SC | 2 counties: Greenville York | code_enforcement | declined, no path | declined_registry.json | no public code enforcement list |
| 2026-12-19 | dead-end |  |  | HUD | permanently excluded | memory reference | owner-confirmed |
| 2026-12-17 | backfill |  | 2 counties | comps | at 100% of target | gap_matrix x.json | Greenville-SC Wake-NC |
"""

LANES = """# Fleet lanes

### VM1 (somewhere)
Running: `backfill_gis_attrs_boardwide.py`, `backfill_greenville_tax.py`,
`backfill_comps.py --counties Mecklenburg:NC`.

### VM3 (elsewhere)
Loops: `backfill_jail_rosters.py --apply` (running).

## New lanes

| Lane | Machine | County | Field |
|---|---|---|---|
| `backfill_rowan_multiyear_tax.py` | VM3 | Rowan, NC | `rowan_multiyear_tax` |
| Wake rollback_exposure | VM2→Mac | Wake, NC | `rollback_exposure` |
"""

MATRIX = {
    "date": "2026-12-21",
    "rows_by_county": {"NC|Wake": 10, "SC|Greenville": 10},
    "cells": {
        "header": ["state", "county", "column", "applicable", "target", "target_pct", "gap_class"],
        "rows": [
            ["NC", "Wake", "comps", 100, 100, 100.0, ""],
            ["NC", "Wake", "divorce", 100, 40, 40.0, "built-but-low-yield"],
            ["SC", "Greenville", "comps", 200, 50, 25.0, "built-but-low-yield"],
            ["NC", "Wake", "usps_vacancy", 100, 0, 0.0, "walled (HUD eligibility wall)"],
        ],
    },
}


def files(tmp_path):
    led = tmp_path / "DONE_LEDGER.md"
    led.write_text(LEDGER)
    lanes = tmp_path / "fleet_lanes_2026-12-21.md"
    lanes.write_text(LANES)
    matrix = tmp_path / "gap_matrix_2026-12-21.json"
    matrix.write_text(json.dumps(MATRIX))
    return {"ledger": led, "lanes": lanes, "matrix": matrix}


def test_parse_ledger_reads_manual_and_generated_rows(tmp_path):
    rows = B.parse_ledger(files(tmp_path)["ledger"])
    assert len(rows) == 5
    assert rows[0]["county"] == "Rowan" and rows[1]["kind"] == "dead-end"


def test_manual_block_survives(tmp_path):
    block = B.manual_block(files(tmp_path)["ledger"])
    assert "commit abc1234" in block and "Gates" not in block
    assert B.manual_block(tmp_path / "absent.md").startswith("| date ")


def test_find_place_skips_ordinary_words():
    assert B.find_place("gates_tax_lien_itspublic_portal_broken", COUNTIES) == ("NC", "Gates")
    assert B.find_place("davidson_person_name_search_shipped", COUNTIES) == ("", "")
    assert B.find_place("Person NC tax wall", COUNTIES) == ("NC", "Person")
    assert B.find_place("York County SC tax portal bot-wall", COUNTIES) == ("SC", "York")


def test_find_subject_prefers_the_longer_name():
    assert B.find_subject("greenville_tax_lien_anomaly") == "tax_lien"
    assert B.find_subject("Watauga rollback-exposure scraper") == "rollback_exposure"


def test_find_kind():
    assert B.find_kind("york_tax_portal_waf") == "wall"
    assert B.find_kind("currituck_nc_tax_munis_webforms_dead_end") == "dead-end"
    assert B.find_kind("alias_is_pin_fix") == "bug-fix"
    assert B.find_kind("alamance_tax_backfill_landed") == "backfill"


def test_scrub_removes_addresses_and_pipes():
    out = B.scrub("ssh opc@10.1.2.3 | see /Users/someone/x and a@b.co")
    assert "10.1.2.3" not in out and "someone" not in out and "a@b.co" not in out and "|" not in out


def test_memory_filter_keeps_project_notes_only():
    assert B.memory_is_project("gates_tax_lien_itspublic_portal_broken", COUNTIES)
    assert B.memory_is_project("board_lock_wide_scope", COUNTIES)
    assert not B.memory_is_project("fullmer_buybox", COUNTIES)
    assert not B.memory_is_project("person_of_interest", COUNTIES)


def test_closed_entry_says_do_not_redo(tmp_path):
    res = C.check("Gates tax_lien", **files(tmp_path))
    assert res["verdict"].startswith("CLOSED")
    assert res["closed"][0]["evidence"] == "memory project_gates"


def test_county_inside_a_grouped_declined_row(tmp_path):
    assert C.check("York code_enforcement", **files(tmp_path))["verdict"].startswith("CLOSED")
    assert C.check("Wake code_enforcement", **files(tmp_path))["verdict"] == "OPEN"


def test_done_from_the_gap_matrix(tmp_path):
    res = C.check("Wake NC comps", **files(tmp_path))
    assert res["verdict"] == "DONE" and res["matrix"][0]["target_pct"] == 100.0


def test_done_from_a_manual_ledger_line(tmp_path):
    f = files(tmp_path)
    f["lanes"].write_text("# nothing running\n")
    assert C.check("Rowan multiyear_tax", **f)["verdict"] == "DONE"


def test_open_when_the_matrix_is_below_target(tmp_path):
    res = C.check("Wake divorce", **files(tmp_path))
    assert res["verdict"] == "OPEN" and res["matrix"][0]["target_pct"] == 40.0


def test_in_progress_names_the_machine(tmp_path):
    f = files(tmp_path)
    assert C.check("Greenville tax", **f)["verdict"] == "IN PROGRESS on VM1"
    assert C.check("Wake rollback_exposure", **f)["verdict"] == "IN PROGRESS on VM2→Mac"
    # a boardwide lane covers every county
    assert C.check("Wake gis_attrs", **f)["verdict"] == "IN PROGRESS on VM1"
    # a lane for another county does not count
    assert C.check("Wake jail", **f)["verdict"] == "OPEN"


def test_running_lane_on_finished_work_warns(tmp_path):
    f = files(tmp_path)
    f["lanes"].write_text("### VM3 (x)\nLoop: `backfill_comps.py --counties Wake:NC`.\n")
    res = C.check("Wake comps", **f)
    assert res["verdict"].startswith("IN PROGRESS on VM3") and "WARNING" in res["verdict"]


def test_permanent_exclusion_applies_to_any_county(tmp_path):
    assert C.check("Wake HUD", **files(tmp_path))["verdict"].startswith("CLOSED")


def test_render_is_plain_text(tmp_path):
    text = C.render(C.check("Wake divorce", **files(tmp_path)))
    assert text.startswith("OPEN: Wake") and "gap matrix 2026-12-21" in text


def test_rework_scan_flags_closed_then_reworked():
    rows = [
        {"date": "2026-11-16", "kind": "wall", "state": "SC", "county": "York", "subject": "tax",
         "status": "wall confirmed", "evidence": "memory x", "note": ""},
        {"date": "2026-12-08", "kind": "wall", "state": "SC", "county": "York", "subject": "tax",
         "status": "done", "evidence": "hermes t_1", "note": ""},
        {"date": "2026-12-09", "kind": "change", "state": "NC", "county": "Wake", "subject": "comps",
         "status": "done", "evidence": "commit a", "note": ""},
    ]
    tasks = [{"id": "t_1", "title": "Brunswick NC liens: fix result-aggregation bug ONLY"},
             {"id": "t_2", "title": "Brunswick NC liens: fix result-aggregation bug again"}]
    found = B.rework_scan(rows, tasks, today=date(2026, 12, 21))
    assert any(f.startswith("York tax: closed 2026-11-16") for f in found)
    assert any(f.startswith("Hermes: 2 tasks") for f in found)
    assert not any(f.startswith("Wake") for f in found)


def test_walled_cell_in_the_matrix_is_closed(tmp_path):
    assert C.check("Wake usps_vacancy", **files(tmp_path))["verdict"].startswith("CLOSED")


def test_table_lane_matches_on_lane_county_field_only(tmp_path):
    f = files(tmp_path)
    f["lanes"].write_text("| Lane | Machine | County | Field | Mechanism |\n|---|---|---|---|---|\n"
                          "| Wake rollback | VM2 | Wake, NC | `rollback_exposure` | same as Greenville comps |\n")
    assert C.check("Greenville comps", **f)["running"] == []


def test_table_lane_marked_retired_or_done_is_not_running(tmp_path):
    lanes = tmp_path / "lanes.md"
    lanes.write_text(
        "| Lane | Machine | County | Field | Outcome |\n|---|---|---|---|---|\n"
        "| Wake rollback_exposure | VM2 | Wake, NC | rollback_exposure | **Retired, not run as a loop** |\n"
        "| backfill_rowan_multiyear_tax.py | VM3 | Rowan, NC | rowan_multiyear_tax | Done, loop self-stopped |\n"
        "| backfill_gis_fill_boardwide.py | VM3 | Mecklenburg, NC | county_deed_ref | Launched, running |\n")
    assert C.lane_matches(lanes, "Wake", "rollback_exposure") == []
    assert C.lane_matches(lanes, "Rowan", "rowan_multiyear_tax") == []
    assert len(C.lane_matches(lanes, "Mecklenburg", "county_deed_ref")) == 1


def test_section_whose_heading_says_the_lane_ended_lists_nothing_running(tmp_path):
    lanes = tmp_path / "lanes.md"
    lanes.write_text(
        "### VM2: Wake NC rollback_exposure — retired, not kept as a loop\n"
        "The one-time script (`backfill_wake_rollback_exposure.py`) found 26 matches.\n"
        "### VM3 (running)\n"
        "`backfill_gis_fill_boardwide.py` rollback_exposure boardwide\n")
    got = C.lane_matches(lanes, "Wake", "rollback_exposure")
    assert [g["machine"] for g in got] == ["VM3"]
