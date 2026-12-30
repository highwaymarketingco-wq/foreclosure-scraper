"""An SC assessed figure is never a market value (2026-12-30). Invented data."""
import json
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import fix_sc_assessed_values as F  # noqa: E402
from foreclosure_scraper import board_db  # noqa: E402
from foreclosure_scraper import parcel_cache as pc  # noqa: E402


def _cache(tmp_path, version):
    p = tmp_path / "c.sqlite"
    con = sqlite3.connect(p)
    con.execute(f"PRAGMA user_version={version}")
    con.commit()
    con.close()
    return p


def test_only_a_cache_built_with_the_market_figure_is_read(tmp_path):
    old = _cache(tmp_path, 0)
    assert pc.holds_assessed_value("Barnwell", old) and pc.holds_assessed_value("Jasper", old)
    new = _cache(tmp_path, pc.CACHE_MARKET_VERSION)
    assert not pc.holds_assessed_value("Barnwell", new) and pc.holds_assessed_value("Jasper", new)
    assert not pc.holds_assessed_value("York", old)


def test_the_county_market_figure_is_the_sum_of_its_parts():
    spec = pc.PARCEL_LAYERS["Barnwell"]["map"]["market_value"]
    rec = {"Tot_Market_Acres": 1000, "Tot_Market_Lots": 0, "Tot_Market_Bldgs": 9000, "Tot_Assesd_Value": 600}
    assert pc._map_val(rec, "market_value", spec) == 10000.0


def test_an_assessed_value_is_replaced_or_blanked_and_others_stay():
    row = {"market_value": 600.0, "tax_value": 24600.0, "raw": {}}
    assert F.new_values(row, {600.0}, 10000.0) == {"market_value": 10000.0}
    assert F.new_values(row, {600.0}, None) == {"market_value": None}
    assert F.new_values(row, set(), None) == {}
    assert F.new_values(row, set(), 10000.0) == {"market_value": 10000.0}     # 6% of it: assessed
    assert F.new_values(row, set(), 10000.0, {600.0}) == {}      # a county use value stays


def test_old_and_new_caches_of_one_name_are_read_apart(tmp_path):
    for name, value in (("old", 600.0), ("new", 10000.0)):
        d = tmp_path / name
        d.mkdir()
        con = sqlite3.connect(d / "barnwell.sqlite")
        con.execute(pc.PARCELS_DDL)
        con.execute("INSERT INTO parcels(id, market_value) VALUES ('1110001', ?)", (value,))
        con.commit()
        con.close()
    for name, value in (("old", 600.0), ("new", 10000.0), ("old", 600.0)):
        assert F._hit(tmp_path / name, "Barnwell", "111-00-01")["market_value"] == value


def test_a_saved_plan_removes_keys_instead_of_writing_a_marker():
    saved = json.loads(json.dumps({"market_value": None, "raw": {"calc": None, "grade": {"a": 1}}}))
    got = F.ready(saved)
    assert got["market_value"] is None and got["raw"]["calc"] is board_db.DELETE_RAW_FIELD
    assert got["raw"]["grade"] == {"a": 1}


def test_a_record_of_a_different_size_is_not_the_billed_land():
    assert F.other_land("12.10", 2.0) and not F.other_land("9.50", 9.5) and not F.other_land(".00", 2.0)


def test_a_refresh_that_blanks_the_values_does_not_replace_the_cache(tmp_path):
    def cache(name, values):
        p = tmp_path / name
        con = sqlite3.connect(p)
        con.execute(pc.PARCELS_DDL)
        con.executemany("INSERT INTO parcels(id, market_value) VALUES (?, ?)", list(enumerate(values)))
        con.commit()
        con.close()
        return p
    old = cache("old", [1.0] * 10)
    assert pc.lost_market_values(old, cache("blank", [None] * 10))
    assert pc.lost_market_values(old, cache("full", [2.0] * 10)) is None
    assert pc.lost_market_values(tmp_path / "none", old) is None


def test_lane_scores_can_be_written_for_chosen_parcels_only():
    import lane_scores as L
    members = {1: [(10, "k", None, True), (11, "k", None, True)], 2: [(20, "j", None, True)]}
    assert L.only_parcels(members, {11}) == {1: members[1]}


def test_jasper_is_read_only_when_its_sales_show_market_figures(tmp_path):
    def cache(name, value):
        p = tmp_path / name
        con = sqlite3.connect(p)
        con.execute(pc.PARCELS_DDL)
        con.executemany("INSERT INTO parcels(id, market_value, sale_price) VALUES (?, ?, 100000)",
                        [(str(i), value) for i in range(5)])
        con.commit()
        con.close()
        return p
    assert pc.holds_assessed_value("Jasper", cache("assessed", 4000.0))
    assert not pc.holds_assessed_value("Jasper", cache("market", 90000.0))
