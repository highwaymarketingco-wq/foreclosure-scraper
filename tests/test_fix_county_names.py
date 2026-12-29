"""R43: one canonical county name, at intake and in the board fix."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import fix_county_names as fx  # noqa: E402
from foreclosure_scraper import board_db, junk_values  # noqa: E402
from foreclosure_scraper.county_name import board_county  # noqa: E402
from foreclosure_scraper.models import Listing  # noqa: E402


@pytest.mark.parametrize("county,state,source,want", [
    ("Surry County", "NC", None, "Surry"),
    ("GEORGETOWN County", "SC", None, "Georgetown"),
    ("Mcdowell", "NC", None, "McDowell"),
    ("", "SC", None, None),
    (None, "NC", None, None),
    ("Statewide", "SC", "counties_sc.sc_des_brownfields", None),
    ("Statewide", "NC", "national.fema_disasters", "Statewide"),
    ("Fulton County", "NC", None, "Fulton County"),
    ("Fulton County", "GA", None, "Fulton County"),
])
def test_board_county(county, state, source, want):
    assert board_county(county, state, source) == want


def test_intake_gate_renames_before_keys():
    li = Listing(source="national.bid4assets", source_url="https://example.invalid/1", state="NC",
                 county="Wilkes County", case_number="24 CVD 1")
    assert junk_values.scrub_listing(li)
    assert li.county == "Wilkes"
    assert li.dedupe_key().startswith("case:NC:wilkes:")


class _Ev:
    caches = {"NC": []}

    def add_board_row(self, *a):
        pass

    def resolve(self, state, z, city, pid):
        if z == "00001":
            return {"status": "resolved", "county": "Surry", "evidence": "zip", "note": "zip:cache"}
        return {"status": "none", "county": None, "evidence": None, "note": "no_evidence"}


def test_build_plan_and_collision(tmp_path):
    db = tmp_path / "board.db"
    rows = [("Surry County", "24 E 1", None), ("Surry", "24 E 2", None), ("Surry County", "24 E 2", None),
            (None, "24 E 3", "00001"), (None, "24 E 4", None)]
    conn = board_db.connect(db)
    board_db.ensure_schema(conn) if hasattr(board_db, "ensure_schema") else None
    shared = board_db._Shared(conn)
    with board_db.write_txn(conn):
        for i, (county, case, z) in enumerate(rows):
            board_db._insert(conn, {"source": "x", "source_url": f"https://example.invalid/{i}",
                                    "state": "NC", "county": county, "case_number": case,
                                    "zip_code": z, "raw": {}}, shared)
    conn.close()
    plan, counts = fx.build(board_db.connect_ro(db), _Ev())
    assert counts["renamed to the canonical name"] == 2
    assert counts["held: new key already on another row (case)"] == 1   # row 3 would land on row 2
    assert sorted((p["old"] or "", p["new"] or "") for p in plan.values()) == [
        ("", ""), ("", "Surry"), ("Surry County", "Surry")]
    assert any("county_unknown" in p["raw"] for p in plan.values())
    json.dumps(plan)


def test_apply_then_undo(tmp_path, monkeypatch):
    db, docs = tmp_path / "board.db", tmp_path / "docs"
    docs.mkdir()
    monkeypatch.setenv(board_db.ENV, str(db))
    conn = board_db.connect(db)
    shared = board_db._Shared(conn)
    with board_db.write_txn(conn):
        board_db.set_meta(conn, "docs_dir", str(docs.resolve()))
        for i, county in enumerate(["Surry County", None]):
            board_db._insert(conn, {"source": "x", "source_url": f"https://example.invalid/{i}",
                                    "state": "NC", "county": county, "case_number": f"24 E {i}",
                                    "raw": {}}, shared)
    conn.close()
    board_db._BOUND_CACHE.clear()

    def snapshot():
        return list(board_db.connect_ro(db).execute(
            "select county,dedupe_key,json_extract(doc,'$.raw') from listings order by id"))

    before = snapshot()
    plan, _ = fx.build(board_db.connect_ro(db), _Ev())
    fx.apply(plan, tmp_path / "undo.jsonl", tmp_path)
    after = snapshot()
    assert after[0][0] == "Surry" and ":surry:" in after[0][1]
    assert "county_unknown" in after[1][2]
    fx.undo(str(tmp_path / "undo.jsonl"), tmp_path)
    assert snapshot() == before
