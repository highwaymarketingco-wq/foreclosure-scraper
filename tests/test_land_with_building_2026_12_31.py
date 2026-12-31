"""A row typed land from acreage alone, when its county record values a building on it."""
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import apply_kind_quality as A  # noqa: E402

from foreclosure_scraper import kind_evidence as KE  # noqa: E402
from foreclosure_scraper.models import PropertyKind as K  # noqa: E402

OK = {"bldg_ok": True, "class_ok": True, "zero_ok": True, "as_of": "2026-12-30"}
LAND = {"property_kind": "land", "source": "counties_nc.nc_its_public_tax",
        "street_address": "12 Example Rd", "state": "NC", "county": "Duplin", "parcel_id": "01-1--"}


def test_building_value_takes_the_larger_column():
    assert KE.building_value({"bldg_value": 0, "improvement_value": 25000}) == 25000
    assert KE.building_value({"bldg_value": "30000"}) == 30000
    assert KE.building_value(None) == 0


def test_built_parcel_with_no_class_becomes_unknown():
    kind, basis = KE.land_with_building(LAND, {"bldg_value": 80000}, OK)
    assert kind == K.UNKNOWN and basis == "unknown:county_shows_building_type_not_published"


def test_county_class_names_the_dwelling():
    got = KE.land_with_building(LAND, {"bldg_value": 80000, "land_use": "SINGLE FAMILY RESIDENCE"}, OK)
    assert got == (K.SINGLE_FAMILY, "county_land_use")


def test_land_stays_without_a_building_or_a_usable_county_column():
    assert KE.land_with_building(LAND, {"bldg_value": 9999}, OK) is None
    assert KE.land_with_building(LAND, None, OK) is None
    assert KE.land_with_building(LAND, {"bldg_value": 80000}, {**OK, "bldg_ok": False}) is None


def test_an_empty_lot_address_or_source_is_left_alone():
    rec = {"bldg_value": 80000}
    assert KE.land_with_building({**LAND, "street_address": "0 Example Rd"}, rec, OK) is None
    assert KE.land_with_building({**LAND, "source": "counties_sc.spartanburg_vacant"}, rec, OK) is None
    assert KE.land_with_building({**LAND, "property_kind": "single_family"}, rec, OK) is None


def test_plan_holds_a_value_figured_on_land(monkeypatch):
    monkeypatch.setattr(KE, "own_parcel_record", lambda *a, **k: {"bldg_value": 80000})
    monkeypatch.setattr(KE, "county_stats", lambda *a, **k: OK)
    counts = Counter()
    p = A.plan_land({**LAND, "raw": {"calc": {"arv_expected": 1}}}, counts)
    assert p["set"] == {"property_kind": "unknown"}
    assert p["raw"]["calc"]["value_hold"] == A.HOLD
    assert p["raw"]["property_kind_evidence"]["matched_by"] == "parcel_id"
    assert A.plan_land({**LAND, "raw": {"property_kind_basis": "from_description"}}, counts) is None


def test_crosswalk_needs_one_record_naming_the_owner(monkeypatch):
    rec = {"owner": "PUBLIC JANE Q", "address": "12 EXAMPLE RD", "bldg_value": 5e4,
           "improvement_value": None, "land_use": None}
    monkeypatch.setattr(A, "_by_house_number", lambda *a: {"12": [rec, dict(rec)]})
    row = {**LAND, "owner_name": "Public, Jane Q"}
    assert A.crosswalk_record(row) == rec
    assert A.crosswalk_record({**row, "owner_name": "Someone Else"}) is None
    assert A.crosswalk_record({**row, "county": "Wake"}) is None
    monkeypatch.setattr(A, "_by_house_number", lambda *a: {"12": [rec, {**rec, "bldg_value": 0}]})
    assert A.crosswalk_record(row) is None
