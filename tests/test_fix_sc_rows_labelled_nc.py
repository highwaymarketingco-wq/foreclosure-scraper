import importlib.util
from pathlib import Path

_P = Path(__file__).resolve().parents[1] / "scripts" / "fix_sc_rows_labelled_nc.py"
_spec = importlib.util.spec_from_file_location("fix_sc_rows_t", _P)
F = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(F)


def rec(**kw):
    base = {"state": "NC", "county": None, "parcel_id": None, "city": "Lot 1\nFort Mill",
            "raw": {"location_fill": {"removed_zip": {"zip": "29708"}}}}
    return dict(base, **kw)


def test_a_countyless_row_naming_an_sc_town_moves():
    change, why = F.plan_row(rec())
    assert why == "move to SC" and change["state"] == "SC" and change["zip_code"] == "29708"


def test_nc_county_parcel_or_no_town_is_left():
    assert F.plan_row(rec(county="Union"))[0] is None
    assert F.plan_row(rec(parcel_id="1"))[0] is None
    assert F.plan_row(rec(city="Test Street Ln"))[0] is None
    # a mistyped ZIP on an NC beach town, and a town name inside a street name
    assert F.plan_row(rec(city="OSEAN ISLE BEACH"))[0] is None
    assert F.plan_row(rec(city="York Ridge Dr"))[0] is None
