"""land_labels.py (burndown R14, R24, R29, R33). Made-up rows only; no network."""
from __future__ import annotations

import io
import json
import sys
from datetime import date
from pathlib import Path

from foreclosure_scraper import land_labels as L
from foreclosure_scraper.publish_internal import scrub_raw
from foreclosure_scraper.web_artifact import RAW_KEEP

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import road_frontage as R  # noqa: E402

TODAY = date(2026, 12, 29)
BANDS = {("NC", "alpha"): ("rural", 9000)}


def rec(**raw_and_fields):
    raw = raw_and_fields.pop("raw", {})
    return {"state": "NC", "county": "Alpha", "raw": raw, **raw_and_fields}


def hw(**extra):
    return {"distress_stack": {"tier": "WARM"}, **extra}


def test_every_new_block_is_kept_and_person_cautions_is_never_published():
    for key in L.NEW_BLOCKS:
        assert key in RAW_KEEP
    public, kept = scrub_raw({"person_cautions": {"cautions": ["minor"]}, "deed_out": {}},
                             internal=True)
    assert "person_cautions" not in public and "person_cautions" in kept and "deed_out" in public


def test_value_split_keeps_halves_apart_and_drops_a_contradicted_zero():
    row = rec(raw={"arcgis_distress": {"LANDVAL": 100, "BLDGVAL": 0, "IMPROVED": "YES"}})
    assert L.value_split(row)["building_value"] is None
    both = rec(raw={"land_ratio": {"land_value": 10, "improvement_value": 90}})
    assert L.value_split(both) == {"land_value": 10, "building_value": 90, "basis": "appraised",
                                   "source": "land_ratio"}
    assert L.value_split(rec(), {"land_value": 10, "bldg_value": 0,
                                 "market_value": 100})["building_value"] is None
    assert L.value_split(rec()) is None


def test_road_access_and_landlocked_are_labels():
    far = {"distance_m": 80.0, "threshold_m": 30.0, "checked_at": "2026-12-29"}
    row = rec(raw=hw())
    access = L.road_access(row, far)
    assert access["access"] == "none found"
    assert L.landlocked_caution(row, access)["caution"] == "landlocked: unverified"
    assert L.road_access(row, {**far, "distance_m": 4.0})["access"] == "frontage"
    assert L.road_access(row)["access"] == "unverified"
    assert L.road_access(rec()) is None
    checked = rec(raw=hw(road_access=L.road_access(row, far)))
    assert "road_access" not in L.row_patch(checked, bands=BANDS, cutoffs={}, today=TODAY)


def test_county_size_and_competition():
    assert L.county_size(rec(), BANDS)["tier"] == "rural"
    row = rec(owner_name="DOE JANE HEIRS", sale_date="2027-01-05", raw=hw())
    reasons = L.competition_labels(row, {}, TODAY)["reasons"]
    assert "estate naming on the roll (heirs of)" in reasons and "sale inside 14 days" in reasons
    assert L.competition_labels(rec(owner_name="DOE JANE"), {}, TODAY) is None
    assert L.arrears_cutoffs({"k": [float(i) for i in range(1, 101)], "few": [1.0]}) == {"k": 96.0}


def test_code_problem_count():
    assert L.code_problems(rec(raw={"code_enforcement": {"open_violations": 2}}))["open"] == 2
    closed = rec(raw={"code_enforcement": {"open_violations": 2}, "verification": [
        {"signal": "code_enforcement", "verdict": "stale", "checked_at": "2026-12-01"}]})
    assert L.code_problems(closed)["open"] == 0
    assert L.code_problems(rec(raw=hw()))["open"] is None
    assert L.code_problems(rec()) is None


def test_person_cautions_skip_entities_and_owner_associations():
    assert L.person_cautions(rec(owner_name="GUARDIAN HOLDINGS LLC")) is None
    assert L.person_cautions(rec(owner_name="LAKE VIEW POA")) is None
    assert L.person_cautions(rec(owner_name="DOE JOHN LIFE ESTATE"))["cautions"] == ["life estate"]


def test_deed_out_needs_a_register_search_for_no():
    chain = {"transfers": [{"date": "2010-01-02", "source": "gis.last_sale"}]}
    stored = L.deed_out(rec(raw={"deed_chain": chain}))
    assert stored["status"] == "unknown" and stored["latest_stored_transfer"] == "2010-01-02"
    searched = {"status": "ok", "fetched_at": "2026-12-01T00:00:00Z", "owner_searched": "DOE, JANE",
                "binding": {"status": "book_page"}, "conveyed_out_since": []}
    own = "DOE JANE Q"
    assert L.deed_out(rec(owner_name=own, raw={"rod_chain": searched}))["status"] == "no"
    assert L.deed_out(rec(owner_name=own, raw={"rod_chain": {
        **searched, "binding": {"status": "sale_date"}}}))["status"] == "no"
    for change, owner in (({"binding": {"status": "name_only"}}, own), ({"binding": None}, own),
                          ({"owner_searched": "DOE, JOHN"}, own), ({"owner_searched": "DOE"}, own),
                          ({}, "ROE RICHARD")):
        got = L.deed_out(rec(owner_name=owner, raw={"rod_chain": {**searched, **change}}))
        assert got["status"] == "unknown", (change, owner)


def test_deed_out_is_not_no_when_deeds_out_were_never_checked():
    base = {"status": "ok", "owner_searched": "DOE, JANE", "binding": {"status": "book_page"}}
    for chain in (base, {**base, "conveyed_out_since": [], "truncated": True}):
        got = L.deed_out(rec(owner_name="DOE JANE", raw={"rod_chain": chain}))
        assert got["status"] == "unknown", chain


def test_deed_out_leaves_estate_rows_alone():
    assert L.deed_out(rec(owner_name="ESTATE OF JOHN DOE", raw={"deed_chain": {"transfers": []}, "distress_stack": {"tier": "HOT"}})) is None


def test_deed_out_yes_only_for_a_conveyance_confirmed_for_the_parcel():
    entry = {"book": "1", "page": "2", "recorded": "2026-02-02", "grantees": ["X"]}
    chain = {"status": "ok", "owner_searched": "DOE, JANE", "binding": {"status": "name_only"},
             "conveyed_out_since": [entry]}
    loose = L.deed_out(rec(owner_name="DOE JANE", raw={"rod_chain": chain}))
    assert loose["status"] == "unknown" and "not confirmed" in loose["reason"]
    tied = L.deed_out(rec(owner_name="DOE JANE", raw={
        "rod_chain": chain, "county_deed_ref": {"book": "1", "page": "2"}}))
    assert tied["status"] == "yes" and tied["tie"] == "book_page"
    assert tied["instrument"] == {"book": "1", "page": "2", "recorded": "2026-02-02"}
    by_pin = L.deed_out(rec(parcel_id="12345678", raw={"rod_chain": {
        **chain, "conveyed_out_since": [{**entry, "description": "PIN 1234-5678"}]}}))
    assert by_pin["status"] == "yes"


def test_life_estate_and_real_estate_are_not_estate_naming():
    for name in ("DOE JOHN LIFE ESTATE", "ALPHA REAL ESTATE", "REAL ESTATE OF ALPHA LLC",
                 "DOE JOHN LIFE EST"):
        row = rec(owner_name=name, raw=hw())
        assert L.competition_labels(row, {}, TODAY) is None, name
        assert not L.is_estate_row(row), name
    both = rec(owner_name="ESTATE OF JOHN DOE LIFE ESTATE")
    assert L.is_estate_row(both) and L.competition_labels(both, {}, TODAY)
    assert L.is_estate_row(rec(owner_name="DOE JOHN ESTATE"))


def test_zero_building_on_an_improved_parcel_reads_any_spelling_of_the_flag():
    for flag, yes in (("IMPROVED", "YES"), ("improved", "yes"), ("Improved", "Y")):
        row = rec(raw={"greenville_distress": {"land_value": 100, "building_value": 0, flag: yes}})
        assert L.value_split(row)["building_value"] is None, flag
    vacant = rec(raw={"greenville_distress": {"land_value": 100, "building_value": 0,
                                              "improved": "NO"}})
    assert L.value_split(vacant)["building_value"] == 0


class FakeSource:
    requests = 0

    def __init__(self, road_y):
        self.road_y = road_y

    def query(self, url, data):
        if url == R.B.NC1MAP_PARCELS_URL:
            ring = [[-80.001, 35.001], [-80.0, 35.001], [-80.0, 35.002], [-80.001, 35.002],
                    [-80.001, 35.001]]
            return {"features": [{"attributes": {"parno": "1"}, "geometry": {"rings": [ring]}}]}
        return {"features": [{"attributes": {"st_name": "A"},
                              "geometry": {"paths": [[[-80.01, self.road_y], [-79.99, self.road_y]]]}}]}


def test_road_frontage_run_measures_the_parcel_edge():
    for road_y, near in ((35.00095, True), (35.004, False)):
        out = io.StringIO()
        assert R.run({"Alpha": ["1"]}, out, FakeSource(road_y)) == 1
        got = json.loads(out.getvalue())
        assert (got["distance_m"] <= got["threshold_m"]) is near


# --- apply and undo on a temp database ------------------------------------------------------

from test_board_db import _lead, boards  # noqa: E402,F401  (fixture)

import apply_land_labels as A  # noqa: E402
from foreclosure_scraper import board_db  # noqa: E402


def test_apply_and_undo_round_trip(boards, tmp_path, monkeypatch):
    _, docs = boards
    root = docs.parent
    (root / "board.db").symlink_to(tmp_path / "board.db")
    monkeypatch.setattr(A, "ROOT", root)
    with board_db.closing(board_db.connect()) as c:
        lid, key = c.execute("select id,dedupe_key from listings order by id limit 1").fetchone()

    def raw():
        with board_db.closing(board_db.connect()) as c:
            return json.loads(c.execute("select doc from listings where id=?",
                                        (lid,)).fetchone()[0])["raw"]

    before = raw()
    plan = tmp_path / "plan.jsonl"
    new = {"county_size": {"tier": "metro"}, "person_cautions": {"cautions": ["minor"]}}
    plan.write_text(json.dumps({"id": lid, "key": key, "raw": new}) + "\n"
                    + json.dumps({"id": lid, "key": "some-other-row", "raw": {"deed_out": {}}}) + "\n")
    A.apply(type("Args", (), {"plan": str(plan)})())
    after = raw()
    assert after["county_size"] == {"tier": "metro"} and "deed_out" not in after
    assert after["person_cautions"]["cautions"] == ["minor"]
    undo_file = next((root / "data" / "undo").glob("land_labels_*.jsonl"))
    A.undo(type("Args", (), {"undo": str(undo_file)})())
    assert raw() == before


def test_apply_and_undo_shut_out_other_writers(boards, tmp_path, monkeypatch):
    """Both read a row and then write it, so a shared hold would let another writer in between."""
    from foreclosure_scraper import web_artifact as wa
    _, docs = boards
    root = docs.parent
    (root / "board.db").symlink_to(tmp_path / "board.db")
    monkeypatch.setattr(A, "ROOT", root)
    held, real = [], wa.board_lock

    def spy(*args, **kw):
        held.append((kw.get("owner"), kw.get("exclusive", False)))
        return real(*args, **kw)

    monkeypatch.setattr(wa, "board_lock", spy)
    with board_db.closing(board_db.connect()) as c:
        lid, key = c.execute("select id,dedupe_key from listings order by id limit 1").fetchone()
    plan = tmp_path / "plan.jsonl"
    plan.write_text(json.dumps({"id": lid, "key": key, "raw": {"county_size": {"tier": "metro"}}}) + "\n")
    A.apply(type("Args", (), {"plan": str(plan)})())
    A.undo(type("Args", (), {"undo": str(next((root / "data" / "undo").glob("land_labels_*.jsonl")))})())
    # the script's own two holds come first of their name; the board writer's inner holds differ
    assert ("land_labels", True) in held and ("land_labels_undo", True) in held

