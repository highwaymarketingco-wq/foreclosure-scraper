"""Placeholder address / acreage / market value and unproven wildfire rows (junk_values)."""
import importlib.util
import json
from pathlib import Path

import pytest

from foreclosure_scraper import board_db, gis_fill, junk_values as jv
from foreclosure_scraper.distress_score import _collect
from foreclosure_scraper.models import Listing

_SPEC = importlib.util.spec_from_file_location(
    "repair_junk_values", Path(__file__).resolve().parents[1] / "scripts" / "repair_junk_values.py")
repair = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(repair)


@pytest.mark.parametrize("addr,want", [
    ("00000 OLD MILL RD", "zero_house_number"), ("0 MAIN ST", "zero_house_number"),
    ("FLOYD RD EXT", "road_name_only"), ("HWY 70", "road_name_only"), ("1ST ST", "road_name_only"),
    ("12 MAIN ST", None), ("0012 MAIN ST", None), ("Midtown Motor Inn", None), ("", None)])
def test_street_junk(addr, want):
    assert jv.street_junk(addr) == want


def test_field_rules():
    rec = {"parcel_id": "1", "street_address": "OAK RD", "acreage": 2.3e-05, "market_value": 500.0, "raw": {}}
    assert set(jv.field_junk(rec)) == {"street_address", "acreage", "market_value"}
    rec["raw"] = {"avalon_wildfire": {"assessed_real_value": 500.0}}
    assert "market_value" not in jv.field_junk(rec)          # the county's own real value
    rec["parcel_id"] = None
    assert "street_address" not in jv.field_junk(rec)        # only locator: kept


def test_gis_parsers_drop_placeholders():
    got = gis_fill.parse_nc_attrs({"parval": 500, "gisacres": 0.00002, "siteadd": "00000 OAK RD"})
    assert (got["market"], got["acres"], got["address"]) == (None, None, None)
    got = gis_fill.parse_nc_attrs({"parval": 52000, "gisacres": 0.4, "siteadd": "7 OAK RD"})
    assert (got["market"], got["acres"], got["address"]) == (52000, 0.4, "7 OAK RD")


def test_patch_never_writes_junk_but_keeps_a_clear():
    row = {"parcel_id": "1", "raw": {}}
    assert jv.filter_patch({"market_value": 0, "acreage": 0, "street_address": "OAK RD"}, row) == {}
    assert jv.filter_patch({"market_value": None}, row) == {"market_value": None}


def test_name_only_jail_row_never_scores():
    li = Listing(source="national.jail_bookings", source_url="x", listing_type="bankruptcy",
                 state="NC", county="Polk", raw={"bankruptcy": {"case": "1"}})
    assert _collect(li, None, __import__("datetime").date(2026, 12, 28)).signals == []


def _proxy(**kw):
    base = dict(source="burke_wildfire_proxy", source_url="burke_wildfire_proxy", listing_type="tax_lien",
                state="NC", county="Burke", parcel_id="BillPK-1", raw={})
    return Listing(**{**base, **kw})


def test_intake_gate():
    li = _proxy()
    assert jv.scrub_listing(li)
    assert li.listing_type.value == "tax_bill_not_due" and li.parcel_id is None
    assert li.source_url.endswith("#rec=BillPK-1")


def test_repair_and_undo(tmp_path):
    db = tmp_path / "b.db"
    rows = [_proxy(), _proxy(parcel_id="BillPK-2"),
            Listing(source="s", source_url="u", listing_type="tax_lien", state="NC", county="Burke",
                    parcel_id="99", street_address="00000 OAK RD", acreage=0.0, market_value=500,
                    raw={"equity": {"value": 500.0}})]
    conn = board_db.connect(db)
    shared = board_db._Shared(conn)
    with board_db.write_txn(conn):
        for li in rows:
            board_db._insert(conn, li.model_dump(mode="json"), shared)
    dump = lambda: [(k, json.loads(d)) for k, d in conn.execute("SELECT dedupe_key, doc FROM listings ORDER BY id")]
    before = dump()
    assert repair.run(db, False)["counts"]["rows"] == 3 and dump() == before
    undo_file = tmp_path / "undo.jsonl"
    assert repair.run(db, True, undo_file)["counts"]["rows"] == 3
    after = [d for _, d in dump()]
    assert after[0]["parcel_id"] is None and after[0]["listing_type"] == "tax_bill_not_due"
    assert after[2]["street_address"] is None and after[2]["market_value"] is None
    assert "equity" not in after[2]["raw"] and after[2]["raw"]["junk_removed"]["street_address"] == "00000 OAK RD"
    assert repair.run(db, False)["counts"] == {}
    assert repair.undo(db, undo_file) == {"restored": 3}
    assert dump() == before


@pytest.mark.parametrize("raw", [
    {"arcgis_distress": {"TAXMKTVAL": 500, "TOTTAX": 298.27}},
    {"arcgis_distress": {"FAIRMKTVAL": 500}}, {"lincoln_vacant": {"TOTALVALUE": 500}},
    {"mecklenburg_tax_foreclosure": {"total_value": 500.0}}, {"cama": {"appraised_value": 500.0}},
    {"berkeley_paystar_tax": {"appraised_value": 500.0}}, {"gis_attrs_full": {"parval": 500.0}},
    {"qpaybill_roll": {"detail": {"appraised_value": 500.0, "assessed_value": 30.0}}},
    {"greenville_distress": {"land_value": 500.0, "building_value": 0.0}}])
def test_county_record_value_is_kept(raw):
    rec = {"market_value": 500.0, "tax_value": 500.0, "raw": raw}
    assert jv.field_junk(rec) == {}


def test_derived_figures_and_one_dollar_are_not_proof():
    derived = {"calc": {"arv_expected": 500}, "fullmer": {"cad_value": 500}, "equity": {"value": 500},
               "qpaybill_roll": {"detail": {"assessed_value": 500}}}
    assert jv.market_junk(500, derived)
    assert jv.market_junk(1, {"cama": {"appraised_value": 1}})


def test_publish_scrub_takes_the_copies_and_equity():
    rec = {"market_value": 500.0, "tax_value": 500.0, "assessed_value": 30.0,
           "raw": {"equity": {"value": 500.0}}}
    jv.scrub_record(rec)
    assert rec["market_value"] is None and rec["tax_value"] is None and rec["assessed_value"] == 30.0
    assert "equity" not in rec["raw"] and rec["raw"]["junk_removed"]["tax_value"] == 500.0


def test_shared_key_rows_are_repaired_and_dry_run_agrees(tmp_path):
    db = tmp_path / "b.db"
    conn = board_db.connect(db)
    shared = board_db._Shared(conn)
    with board_db.write_txn(conn):
        for pid in ("BillPK-1", "BillPK-2", "BillPK-3"):          # one address, three bills
            board_db._insert(conn, _proxy(parcel_id=pid, street_address="19 OAK RD",
                                          acreage=0.0).model_dump(mode="json"), shared)
    dump = lambda: [(k, json.loads(d)) for k, d in conn.execute("SELECT dedupe_key, doc FROM listings ORDER BY id")]
    before = dump()
    dry = repair.run(db, False)["counts"]
    undo_file = tmp_path / "undo.jsonl"
    assert repair.run(db, True, undo_file)["counts"] == dry
    assert dry["rows"] == 3 and dry["hash_parcel_id"] == 1
    assert dry["kept (dropping it would share a row key): hash_parcel_id"] == 2
    after = dump()
    assert len({k for k, _ in after}) == 3
    assert all(d["listing_type"] == "tax_bill_not_due" and d["acreage"] is None for _, d in after)
    assert repair.undo(db, undo_file) == {"restored": 3}
    assert dump() == before


def test_undo_survives_a_regrade_of_equity(tmp_path):
    db = tmp_path / "b.db"
    conn = board_db.connect(db)
    shared = board_db._Shared(conn)
    with board_db.write_txn(conn):
        board_db._insert(conn, Listing(source="s", source_url="u", listing_type="tax_lien", state="NC",
                                       county="Burke", parcel_id="99", acreage=0.0, market_value=500,
                                       raw={"equity": {"value": 500.0}}).model_dump(mode="json"), shared)
    undo_file = tmp_path / "undo.jsonl"
    repair.run(db, True, undo_file)
    conn.execute("UPDATE listings SET doc=json_set(doc,'$.raw.equity.value',0)")
    assert repair.undo(db, undo_file) == {"restored": 1}
    doc = json.loads(conn.execute("SELECT doc FROM listings").fetchone()[0])
    assert doc["market_value"] == 500 and doc["raw"]["equity"] == {"value": 500.0}
