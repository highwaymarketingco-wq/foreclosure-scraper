"""scripts/plan_sc_value_split.py and scripts/count_sc_sale_dates.py (made-up data, no network)."""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import count_sc_sale_dates as C  # noqa: E402
import plan_sc_value_split as V  # noqa: E402

ROW = {"id": 1, "dedupe_key": "k", "county": "spartanburg", "owner_name": "DOE JANE",
       "property_kind": "unknown", "market_value": 100000.0, "year_built": None}


def test_spellings_add_the_richland_punctuation():
    assert "R18000-03-66" in V.spellings("R180000366")
    assert V.spellings("2-14-01-009.01") == {"2-14-01-009.01", "21401009 01".replace(" ", "")}


def test_land_bldg_needs_one_agreeing_pair():
    one = {"CurrentAppraisedLandValue": 20000, "CurrentAppraisedBuildingValue": 80000}
    other = {"CurrentAppraisedLandValue": 5000, "CurrentAppraisedBuildingValue": 80000}
    assert V.land_bldg([one, dict(one)], "Spartanburg") == (20000.0, 80000.0)
    assert V.land_bldg([one, other], "Spartanburg") is None
    assert V.land_bldg([{}], "Spartanburg") is None


def test_entry_keeps_only_a_split_that_matches_the_county_total():
    ans = {"found": True, "pair": [20000.0, 80000.0]}
    line, outcome = V.entry(ROW, ans, 100000.0)
    assert outcome == "planned"
    assert line["fills"]["value_split"]["land_value"] == 20000.0
    assert line["fills"]["value_split"]["building_value"] == 80000.0
    assert V.entry(ROW, ans, 400000.0)[0] is None
    assert V.entry(ROW, {"found": False}, 100000.0)[1] == "parcel not in the county layer"


def test_fetch_asks_once_per_parcel(tmp_path):
    asked = []

    class Reply:
        status_code = 200

        def json(self):
            return {"features": [{"attributes": {"parid": "2050603054", "market_value_land": 31640,
                                                 "market_value_building": 105086}}]}

    class Client:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def post(self, url, data, timeout):
            asked.append(data["where"])
            return Reply()

    path = tmp_path / "a.jsonl"
    assert V.fetch({"Sumter": ["2050603054", "2260502019"]}, path, client=Client()) == 1
    got = {e["id"]: e for e in map(json.loads, open(path))}
    assert got["2050603054"]["pair"] == [31640.0, 105086.0]
    assert got["2260502019"]["found"] is False
    assert V.fetch({"Sumter": ["2050603054"]}, path, client=Client()) == 0
    assert len(asked) == 1


def test_a_date_counts_wherever_it_is_held():
    listed = {"raw": {"sc_county_sale": {"sales": [{"sale_date": "2026-11-02"}]}}}
    stage = {"raw": {"sc_tax_stage": {"sale_date": "2026-11-02"}}}
    none = {"raw": {"sc_county_sale": {"sales": [], "date_status": "no published date"}}}
    assert C.date_state({"sale_date": "2026-11-02"}) == "dated"
    assert C.date_state(listed) == "dated"
    assert C.date_state(stage) == "dated"
    assert C.date_state(none) == "no published date"
    assert C.date_state({"raw": {}}) == "not looked at"


def test_flood_reads_the_parcel_only_when_the_record_is_the_rows_own():
    import hw_flood_zone as hf
    attrs = {"ownname": "DOE JANE", "siteadd": "12 OAK ST"}
    assert hf.own_parcel(attrs, "Jane Doe", None, {})
    assert not hf.own_parcel(attrs, "SMITH JOHN", "900 PINE RD", {})
    assert not hf.own_parcel(None, "Jane Doe", "12 OAK ST", {})
    assert not hf.own_parcel(attrs, "Jane Doe", None, {"resolved_from_name": {"matched_owner": "x"}})


def test_sc_layer_is_asked_by_number_and_returns_owner_for_checking():
    import fetch_parcel_points as f
    asked, got = [], []

    class Src:
        def query(self, url, data):
            asked.append(data["where"])
            ring = [[-80.0, 34.0], [-80.0, 34.001], [-79.999, 34.001], [-80.0, 34.0]]
            return {"features": [{"attributes": {"PINtext": "43701010016", "Owner1": "DOE", "Owner2": "JANE"},
                                  "geometry": {"rings": [ring]}}]}

    f.run_sc_by_id(Src(), "Horry", {"43701010016": "437-01-01-0016"}, "u", ["PINtext", "PIN"],
                   lambda st, co, n, ans, source: got.append(ans), {"owner": ["Owner1", "Owner2"]})
    assert "PIN IN" not in asked[0].replace("PINtext IN", "")      # numeric id never quoted
    assert got[0]["attrs"]["ownname"] == "DOE JANE"


def test_a_bill_on_farm_sized_land_is_not_a_land_value():
    from foreclosure_scraper import land_labels as L
    bill = {"land_appraisal": 1158.0, "building_appraisal": 0.0, "acres": "12.03"}
    rec = {"raw": {"qpaybill_roll": {"detail": bill}}, "market_value": 204790.0}
    assert L.value_split(rec) is None
    small = dict(bill, acres="0.40", land_appraisal=20000.0, building_appraisal=80000.0)
    assert L.value_split({"raw": {"qpaybill_roll": {"detail": small}}})["land_value"] == 20000.0


def test_building_only_needs_the_cache_to_state_the_sum():
    import fix_spartanburg_building_only as S
    row = {"market_value": 8400.0, "tax_value": 8400.0}
    assert S.new_fields(row, 35800, 8400, {"market_value": 44200.0, "tax_value": 30000.0}) == \
        {"market_value": 44200.0, "tax_value": 30000.0}
    assert S.new_fields(row, 35800, 8400, {"market_value": 8400.0}) == {}
    assert S.new_fields({"market_value": 44200.0}, 35800, 8400, {"market_value": 44200.0}) == {}


def test_spartanburg_apply_skips_a_moved_row_and_writes_an_undo(tmp_path, monkeypatch):
    import sqlite3
    import fix_spartanburg_building_only as S
    db = tmp_path / "board.db"
    c = sqlite3.connect(db)
    c.execute("create table listings(id integer, dedupe_key text, state text, county text, doc text, shared_refs text)")
    c.execute("create table shared_blobs(hash text, blob text)")
    for i, mv in ((1, 8400.0), (2, 9999.0)):
        c.execute("insert into listings values(?,?,?,?,?,?)",
                  (i, f"k{i}", "SC", "Spartanburg", json.dumps({"market_value": mv, "raw": {}}), None))
    c.commit()
    plan = tmp_path / "p.json"
    plan.write_text(json.dumps({str(i): {"key": f"k{i}", "patch": {"market_value": 44200.0, "raw": {}},
                                         "old": {"market_value": 8400.0, "raw": {}}} for i in (1, 2)}))
    wrote = {}
    monkeypatch.setattr(S.board_db, "db_path", lambda: str(db))
    monkeypatch.setattr(S, "write", lambda patches, note: wrote.update(patches) or len(patches))
    assert S.main(["--apply", "--plan", str(plan)]) == 0
    assert list(wrote) == [1]
    undo = next((tmp_path / "data" / "undo").glob("*.jsonl"))
    assert json.loads(undo.read_text())["old"]["market_value"] == 8400.0


def test_bill_land_is_kept_only_when_the_county_confirms_it():
    import plan_farm_land_removal as F
    def row(county, land, appraised=65400.0, acres="10"):
        return {"county": county, "raw": {"value_split": {"land_value": land, "building_value": 0.0},
                "qpaybill_roll": {"detail": {"acres": acres, "appraised_value": appraised}}}}
    assert F.confirmed(row("Barnwell", 20582.0), {"land": 180000.0}, None) is None
    assert F.confirmed(row("Barnwell", 20582.0), {"land": 20600.0}, None)
    assert F.confirmed(row("Lee", 65400.0), None, 65400.0)
    assert F.confirmed(row("Lee", 1158.0), None, 65400.0) is None          # under $500 an acre
    assert F.confirmed(row("Lee", 65400.0), None, None) is None
    assert F.taken_back({"land_value": 1.0, "building_value": 0.0}) is None
    assert F.taken_back({"land_value": 1.0, "building_value": 5.0})["land_value"] is None


def test_buncombe_split_stays_held_in_the_label_pass():
    from foreclosure_scraper import land_labels as L
    assert L.split_held({"state": "NC", "county": "Buncombe"})
    assert not L.split_held({"state": "NC", "county": "Durham"})
