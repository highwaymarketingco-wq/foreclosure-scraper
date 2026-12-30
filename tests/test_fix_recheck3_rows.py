"""The third HOT recheck's fixes (2026-12-29)."""
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import fix_recheck3_rows as F  # noqa: E402

PIN = "0000000123"


def _county(**kw):
    a = {"PIN": PIN, "Property_Owner": "SAMPLE, PAT HEIRS", "Physical_Address": "12 TEST RD",
         "Land_Class": "SINGLE FAMILY RES", "Total_Building_Value_Assessed": 7000,
         "Total_Outbuilding_Value": 7000, "Heated_Area": None, "Owner_Mailing_Address_1": "PO BOX 1",
         "Owner_Mailing_Address_City": "SAMPLETON", "Owner_Mailing_Address_State": "NC",
         "Owner_Mailing_Address_Zip": "28000"}
    a.update(kw)
    return F.index({"Rutherford": [a]})


def _row(**kw):
    row = {"source": F.HEIR, "state": "NC", "county": "Rutherford", "parcel_id": PIN,
           "owner_name": "SAMPLE, PAT", "street_address": "12 TEST RD",
           "property_kind": "single_family", "living_sqft": 700.0, "raw": {}}
    row.update(kw)
    return row


def test_a_building_value_that_is_all_outbuilding_is_no_house():
    row = _row()
    F.change_for(row, {"sheds"}, _county(), Counter())
    assert row["property_kind"] == "land" and row["living_sqft"] is None


def test_the_heated_area_replaces_a_wrong_house_size_only_on_the_same_address():
    county = _county(Heated_Area=1400, Total_Building_Value_Assessed=90000)
    row = _row()
    F.change_for(row, {"sheds", "sqft"}, county, Counter())
    assert row["property_kind"] == "single_family" and row["living_sqft"] == 1400
    other = _row(street_address="99 TEST RD")
    F.change_for(other, {"sqft"}, county, Counter())
    assert other["living_sqft"] == 700.0


def test_a_land_row_with_a_county_dwelling_is_a_house():
    county = F.index({"Buncombe": [{"pin": "1111111111", "Class": "100", "BuildingValue": "159500"}]})
    row = _row(county="Buncombe", parcel_id="1111111111", property_kind="land", living_sqft=None)
    F.change_for(row, {"houses"}, county, Counter())
    assert row["property_kind"] == "single_family"


def test_a_debt_signal_with_no_figure_goes_and_the_tier_stays():
    ds = {"tier": "HOT", "stack": 2, "categories": ["FINANCIAL", "LIFE_EVENT"],
          "signals": ["estate_lead", "recorded_debt"]}
    row = _row(raw={"distress_stack": dict(ds)})
    F.change_for(row, {"debt"}, {}, Counter())
    assert row["raw"]["distress_stack"]["signals"] == ["estate_lead"]
    assert row["raw"]["distress_stack"]["tier"] == "HOT"
    owed = _row(raw={"distress_stack": dict(ds), "amount_owed": {"value": 5}})
    F.change_for(owed, {"debt"}, {}, Counter())
    assert "recorded_debt" in owed["raw"]["distress_stack"]["signals"]


def test_mailing_follows_the_county_only_for_a_shared_surname():
    row = _row(raw={"owner_mailing": {"mailing": "12 TEST RD SAMPLETON"}})
    F.change_for(row, {"mailing"}, _county(), Counter())
    assert row["raw"]["owner_mailing"]["mailing"] == "PO BOX 1 SAMPLETON NC 28000"
    sold = _row(owner_name="EXAMPLE, ROBIN", raw={"owner_mailing": {"mailing": "12 TEST RD SAMPLETON"}})
    F.change_for(sold, {"mailing"}, _county(), Counter())
    assert sold["raw"]["owner_mailing"]["mailing"] == "12 TEST RD SAMPLETON"
    same = _row(raw={"owner_mailing": {"mailing": "PO BOX 1 SAMPLETON"}})
    F.change_for(same, {"mailing"}, _county(), Counter())
    assert same["raw"]["owner_mailing"] == {"mailing": "PO BOX 1 SAMPLETON"}


def test_a_row_with_house_facts_or_a_mobile_home_class_keeps_its_house():
    for extra in ({"bedrooms": 3}, {"bathrooms": 1.0}, {"year_built": 1950},
                  {"raw": {"assessor_card_check": {"beds_baths": True}}}):
        row = _row(**extra)
        F.change_for(row, {"sheds"}, _county(), Counter())
        assert row["property_kind"] == "single_family", extra
    for land_class in ("MOBILE HOME", "COMMERCIAL"):
        row = _row()
        F.change_for(row, {"sheds"}, _county(Land_Class=land_class), Counter())
        assert row["property_kind"] == "single_family", land_class


def test_a_care_of_line_is_never_dropped():
    for line in ("C/O ROBIN EXAMPLE, PO BOX 1 SAMPLETON NC 28000", "C/O ROBIN EXAMPLE 9 OTHER RD SAMPLETON"):
        row = _row(raw={"owner_mailing": {"mailing": line}})
        F.change_for(row, {"mailing"}, _county(), Counter())
        assert row["raw"]["owner_mailing"]["mailing"] == line


def test_a_shared_given_name_is_not_a_shared_surname():
    row = _row(owner_name="SAMPLE, PAT", raw={"owner_mailing": {"mailing": "12 TEST RD SAMPLETON"}})
    F.change_for(row, {"mailing"}, _county(Property_Owner="EXAMPLE, ROBIN SAMPLE"), Counter())
    assert row["raw"]["owner_mailing"]["mailing"] == "12 TEST RD SAMPLETON"
