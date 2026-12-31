"""Applying flood zones fetched elsewhere. Every value here is invented."""
import json
import sqlite3
import sys
from argparse import Namespace
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import hw_flood_zone as hf  # noqa: E402
from foreclosure_scraper.enrichment_tail_extras import mirror_flood_zone  # noqa: E402


class Fit:
    def in_county(self, state, county, lat, lon):
        return lat < 36


def fz(lat, lon, zone="X", **kw):
    return {"zone": zone, "in_sfha": False, "source": "fema_nfhl", "checked": "2000-01-01",
            "lat": lat, "lon": lon, **kw}


def test_an_answer_is_used_only_at_the_rows_own_readable_point(tmp_path, monkeypatch):
    db = tmp_path / "board.db"
    con = sqlite3.connect(db)
    con.execute("create table listings(id integer primary key, dedupe_key text, state text, "
                "county text, parcel_id text, doc text, source text)")
    docs = [("same", {"latitude": 35.1, "longitude": -80.1}),
            ("moved", {"latitude": 35.2, "longitude": -80.2}),
            ("held", {"latitude": 35.3, "longitude": -80.3, "raw": {"flood_zone": {"zone": "AE"}}}),
            ("outside", {"latitude": 36.5, "longitude": -80.4}),
            ("approx", {"latitude": 35.5, "longitude": -80.5, "raw": {"geo_imprecise": "zip"}}),
            ("nomap", {"latitude": 35.6, "longitude": -80.6}),
            ("unasked", {"latitude": 35.7, "longitude": -80.7}),
            ("census", {"latitude": 35.8, "longitude": -80.8}),
            ("oak", {"latitude": 35.9, "longitude": -80.9, "street_address": "1 OAK ST"}),
            ("elm", {"latitude": 35.9, "longitude": -80.9, "street_address": "2 ELM ST"})]
    for i, (key, d) in enumerate(docs):
        con.execute("insert into listings values(?,?,?,?,?,?,'county.test')",
                    (i, key, "NC", "Testwood", "", json.dumps(d)))
    con.commit()
    answers = tmp_path / "a.jsonl"
    got = {"same": fz(35.1, -80.1), "moved": fz(35.25, -80.25), "held": fz(35.3, -80.3),
           "outside": fz(36.5, -80.4), "approx": fz(35.5, -80.5),
           "nomap": fz(35.6, -80.6, zone=None), "census": fz(35.8, -80.8),
           "oak": fz(35.9, -80.9), "elm": fz(35.9, -80.9)}
    (tmp_path / "geocode_x").mkdir()
    (tmp_path / "geocode_x" / "results.jsonl").write_text('{"lat": 35.8, "lon": -80.8}\n')
    answers.write_text("".join(json.dumps({"key": k, "flood_zone": v}) + "\n" for k, v in got.items()))
    monkeypatch.setattr(hf.geo_fit, "load", lambda _: Fit())
    out = tmp_path / "plan.jsonl"
    hf.answers_plan(Namespace(board=str(db), answers=str(answers), points=None, data=str(tmp_path),
                              census_points=False, out=str(out)))
    plan = {e["key"]: e for e in map(json.loads, out.read_text().splitlines())}
    assert sorted(plan) == ["nomap", "same"]
    assert plan["same"]["raw"]["flood_zone"]["zone"] == "X"
    assert "lat" not in plan["same"]["raw"]["flood_zone"]
    assert plan["nomap"]["raw"]["flood_zone"]["zone"] == "none mapped"
    assert plan["nomap"]["raw"]["flood_zone"]["in_sfha"] is None
    assert "flood" not in plan["nomap"]["raw"]
    assert plan["same"]["raw"]["flood"]["zone"] == "X"


def test_the_runs_mirror_leaves_the_written_zone_as_it_is():
    for zone, sub, sfha, risk in (("X", "0.2 PCT ANNUAL CHANCE FLOOD HAZARD", False, "moderate"),
                                  ("X", "AREA OF MINIMAL FLOOD HAZARD", False, "low"),
                                  ("AE", "FLOODWAY", True, "high"), ("AE", "", True, "high")):
        raw = hf.answer_blocks(fz(35.1, -80.1, zone=zone, zone_description=sub, in_sfha=sfha))
        assert raw["flood_zone"]["flood_risk"] == risk
        li = SimpleNamespace(raw=json.loads(json.dumps(raw)))
        assert mirror_flood_zone([li])["changed"] == 0


def test_street_names_are_compared_whole():
    assert hf.street_name("12 Old Mill Road") != hf.street_name("14 Old Farm Rd")
    assert hf.street_name("12 Old Mill Road") == hf.street_name("14 OLD MILL RD.")
    assert hf.street_name("1 N Main St") != hf.street_name("1 S Main St")


def test_points_written_like_census_answers_are_estimates():
    assert hf.street_estimate(35.123456789012, -80.1, set())
    assert not hf.street_estimate(35.123456, -80.1, set())
    assert not hf.street_estimate(35.12345678901234, -80.12345678901234, set())


def test_apply_rechecks_that_the_point_is_still_trusted():
    entry = {"point": [35.1, -80.1], "raw": hf.answer_blocks(fz(35.1, -80.1))}
    rec = {"latitude": 35.1, "longitude": -80.1, "raw": {}}
    assert hf.still_applies(entry, rec) is None
    assert hf.still_applies(entry, {**rec, "raw": {"geo_imprecise": "centroid_snap"}})
    assert hf.still_applies(entry, {**rec, "raw": {"flood": {"zone": "AE"}}})


def test_apply_refuses_an_unrouted_board(tmp_path, monkeypatch):
    db = tmp_path / "board.db"
    db.touch()
    monkeypatch.setattr(hf.board_db, "db_path", lambda: str(db))
    monkeypatch.setattr(hf.board_db, "routes", lambda _: False)
    assert hf.apply(Namespace(apply=True, plan="x", data="x")) == 2


def test_rough_points_are_held(tmp_path):
    db = tmp_path / "board.db"
    con = sqlite3.connect(db)
    con.execute("create table listings(id integer primary key, source text, doc text)")
    for i, source, street in ((1, "county.test", "1 OAK ST"), (2, "national.distressed", "OAK ST"),
                              (3, "national.distressed", "4 OAK ST"), (4, "county.test", "OAK ST")):
        con.execute("insert into listings values(?,?,?)", (i, source, json.dumps({"street_address": street})))
    con.commit()
    got = hf.rough_points(str(db), {1: (36.1, -79.5), 2: (35.1234, -80.1234),
                                    3: (35.1234, -80.1234), 4: (35.1234, -80.1234)})
    assert sorted(got) == [1, 2]
