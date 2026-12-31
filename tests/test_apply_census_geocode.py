"""scripts/apply_census_geocode.py: what is held, and apply then undo on a scratch board."""
import json
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import apply_census_geocode as cg  # noqa: E402
from foreclosure_scraper import board_db, web_artifact as wa  # noqa: E402
from foreclosure_scraper.models import Listing  # noqa: E402


class Fit:
    def __init__(self, inside=True, zipcode="28052"):
        self.inside, self.zipcode = inside, zipcode

    def in_county(self, *a):
        return self.inside

    def zip_at(self, *a):
        return self.zipcode


def rec(**kw):
    return {"state": "NC", "county": "Gaston", "street_address": "2800 South York Road",
            "city": "Gastonia", "zip_code": "", **kw}


def got(matched="2800 S YORK RD, GASTONIA, NC, 28052", exactness="Exact"):
    return {"matched": matched, "exactness": exactness, "lat": 35.227, "lon": -81.198}


def fills(r=None, g=None, fit=None, shared=()):
    c = Counter()
    return cg.fills_for(r or rec(), g or got(), fit or Fit(), set(shared), {}, c), c


def test_fills_only_empty_fields():
    f, _ = fills()
    assert f == {"zip_code": "28052", "latitude": 35.227, "longitude": -81.198}
    f, _ = fills(rec(city="", zip_code="28052", latitude=35.0, longitude=-81.0))
    assert f == {"city": "Gastonia"}


def test_holds():
    for kw in ({"g": got(exactness="Non_Exact")},
               {"g": got("2800 N YORK RD, GASTONIA, NC, 28052")},
               {"g": got("2800 S YORK ST, GASTONIA, NC, 28052")},
               {"g": got("2801 S YORK RD, GASTONIA, NC, 28052")},
               {"fit": Fit(inside=False)},
               {"fit": Fit(inside=None)},
               {"r": rec(city="San Diego")},
               {"r": rec(raw={"address_is_approximate": True})},
               {"shared": [("NC", cg.lf.norm_county("Gaston"), ("2800", "S", "YORK", "RD"))]}):
        assert fills(**kw)[0] == {}, kw


def test_zip_outside_its_polygon_keeps_the_point():
    f, _ = fills(fit=Fit(zipcode="28054"))
    assert "zip_code" not in f and f["latitude"] == 35.227


def test_apply_and_undo_on_a_scratch_board(tmp_path, monkeypatch):
    monkeypatch.delenv(board_db.ENV, raising=False)
    monkeypatch.setenv("BOARD_DB_NO_MARKER", "1")
    board_db._BOUND_CACHE.clear()
    docs = tmp_path / "docs"
    wa.write_artifact([
        Listing(source="counties_nc.example", source_url="https://example.invalid/1", state="NC",
                county="Gaston", parcel_id="123456", street_address="2800 South York Road", city="Gastonia"),
        Listing(source="counties_nc.example", source_url="https://example.invalid/2", state="NC",
                county="Gaston", street_address="10 Elm Street", city="Gastonia"),
    ], {}, docs)
    db = tmp_path / "board.db"
    monkeypatch.setenv(board_db.ENV, str(db))
    board_db.import_from_docs(docs)
    results = tmp_path / "results.jsonl"
    results.write_text("".join(json.dumps(
        {"addr": [s, "GASTONIA", "NC", ""], "match": "Match", "exactness": "Exact",
         "matched": m, "lat": 35.227, "lon": -81.198}) + "\n" for s, m in (
        ("2800 SOUTH YORK ROAD", "2800 S YORK RD, GASTONIA, NC, 28052"),
        ("10 ELM STREET", "10 ELM ST, GASTONIA, NC, 28052"))))
    monkeypatch.setattr(cg.geo_fit, "load", lambda data: Fit())

    def rows():
        ro = board_db.connect_ro()
        return {i: (k, r) for i, k, r in cg.el.load_chunk(ro, [x[0] for x in ro.execute("select id from listings")])}

    before = rows()
    args = ["--results", str(results), "--plan-out", str(tmp_path / "plan.jsonl")]
    assert cg.main(args) == 0 and rows() == before                 # dry run writes nothing
    assert cg.main(args + ["--apply"]) == 0
    after = rows()
    for _, r in after.values():
        assert r["zip_code"] == "28052" and r["latitude"] == 35.227
        assert r["raw"]["geo_imprecise"] == "census_interpolated"
    assert sum(after[i][0] != before[i][0] for i in before) == 1   # only the address-keyed row
    undo = next((tmp_path / "data" / "undo").glob("census_geocode_*.jsonl"))
    assert cg.main(["--undo", str(undo), "--apply"]) == 0
    back = rows()
    for i, (k, r) in before.items():
        assert back[i][0] == k
        for f in ("zip_code", "city", "latitude", "longitude"):
            assert back[i][1].get(f) == r.get(f), f
        assert "geo_imprecise" not in (back[i][1].get("raw") or {})
    board_db._BOUND_CACHE.clear()


def test_interpolated_point_gives_no_parcel():
    from foreclosure_scraper.enrichment_geocode import imprecise_point_flag
    assert imprecise_point_flag({"geo_imprecise": cg.FLAG})


def test_more_holds():
    c = Counter()
    for r, centroids in ((rec(source="counties_sc.sc_dor_tax_lien"), set()),
                         (rec(parcel_id="123456"), {("NC", cg.lf.norm_county("Gaston"), "123456")})):
        f = cg.fills_for(r, got(), Fit(), set(), {}, c, centroids)
        assert "latitude" not in f and f["zip_code"] == "28052"


def test_row_changed_since_the_plan_is_left(monkeypatch):
    e = {"id": 1, "key": "k", "fields": {"city": "Gastonia"}, "identity": {}, "raw": {},
         "before": {"city": None}, "raw_before": {}}
    monkeypatch.setattr(cg.el, "load_chunk", lambda ro, ids: [(1, "k", {"city": "Lowell"})])
    assert cg.unchanged([e], None, Counter()) == []
    monkeypatch.setattr(cg.el, "load_chunk", lambda ro, ids: [(1, "k", {"city": None})])
    assert cg.unchanged([e], None, Counter()) == [e]


def test_point_readers_skip_an_interpolated_point():
    from foreclosure_scraper import enrichment_flood, parcel_resolver
    li = Listing(source="x", source_url="https://example.invalid/3", state="SC", county="Spartanburg",
                 latitude=34.9, longitude=-81.9, raw={"geo_imprecise": cg.FLAG})
    assert not enrichment_flood._needs_flood(li)
    import asyncio
    assert asyncio.run(parcel_resolver.resolve_sc_parcel_key(li)) is None


def test_flood_planner_asks_a_census_point_only_when_told(tmp_path):
    import sqlite3
    import hw_flood_zone as hw
    db = tmp_path / "b.db"
    con = sqlite3.connect(db)
    con.execute("create table listings(id integer primary key,dedupe_key,state,county,parcel_id,doc)")
    doc = {"latitude": 35.227, "longitude": -81.198, "raw": {"geo_imprecise": cg.FLAG,
                                                             "distress_stack": {"tier": "HOT"}}}
    con.execute("insert into listings values(1,'k','NC','Gaston','',?)", (json.dumps(doc),))
    con.commit()
    assert hw.targets(str(db), {}, Fit())[0] == []
    out = hw.targets(str(db), {}, Fit(), census_points=True)[0]
    assert out[0]["point"] == [35.227, -81.198] and out[0]["basis"] == hw.INTERPOLATED_BASIS
