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


def test_plan_drops_a_value_figured_on_land(monkeypatch):
    monkeypatch.setattr(KE, "own_parcel_record", lambda *a, **k: {"bldg_value": 80000})
    monkeypatch.setattr(KE, "county_stats", lambda *a, **k: OK)
    counts = Counter()
    p = A.plan_land({**LAND, "raw": {"calc": {"arv_expected": 1}}}, counts)
    assert p["set"] == {"property_kind": "unknown"}
    assert "arv_expected" not in p["raw"]["calc"]
    assert p["raw"]["property_kind_evidence"]["kind"] == "unknown"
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


def test_vacant_class_block_and_bare_improvement_value_are_left_alone():
    rec = {"bldg_value": 80000}
    assert KE.land_with_building({**LAND, "raw": {"vacant_lot": {"land_use": "VACANT"}}}, rec, OK) is None
    assert KE.land_with_building(LAND, {"improvement_value": 50000, "market_value": 50000}, OK) is None


def test_bare_land_figures_come_off_and_the_county_value_stays():
    raw = {"calc": {"as_is_value": 90000, "arv_expected": 500000, "max_bid_70": 375000,
                    "rehab_tier": "land", "offer_low": 1, "value_hold": "x"}, "grade": {"overall": "B"}}
    out = A.without_land_figures({**LAND, "raw": raw}, "unknown")
    assert set(out["calc"]) == {"as_is_value", "notes"}
    assert out["grade"] is None
    assert raw["calc"]["arv_expected"] == 500000


def test_a_later_land_scrape_does_not_undo_it():
    from datetime import datetime
    from foreclosure_scraper.enrichment_property_kind import enrich_property_kind
    from foreclosure_scraper.models import Listing, ListingType
    now = datetime.now()
    li = Listing(source="x.y", source_url="u", listing_type=ListingType.TAX_LIEN, state="NC",
                 property_kind=K.LAND, first_seen=now, last_seen=now,
                 raw={"property_kind_evidence": {"building_value": 80000, "kind": "single_family",
                                                 "basis": "county_land_use"}})
    enrich_property_kind([li])
    assert li.property_kind == K.SINGLE_FAMILY and li.raw["property_kind_basis"] == "county_land_use"


def test_the_evidence_survives_a_board_write_and_a_recompute_gives_no_offer():
    from datetime import datetime
    from foreclosure_scraper import web_artifact
    from foreclosure_scraper.models import Listing, ListingType
    from foreclosure_scraper.valuation import calc
    assert web_artifact.RAW_KEEP["property_kind_evidence"] == "*"
    now = datetime.now()
    li = Listing(source="x.y", source_url="u", listing_type=ListingType.TAX_LIEN, state="NC",
                 market_value=90000, property_kind=K.UNKNOWN, first_seen=now, last_seen=now,
                 raw={"property_kind_evidence": {"building_value": 80000}})
    c = calc.compute(li)
    assert c.max_bid_70 is None and c.offer_low is None and c.arv_expected is None
    assert c.as_is_value


def test_a_bill_value_far_from_the_county_record_is_marked_not_replaced(monkeypatch):
    monkeypatch.setattr(KE, "own_parcel_record", lambda *a, **k: {"market_value": 90000})
    row = {"state": "NC", "county": "Madison", "parcel_id": "1", "market_value": 20000,
           "raw": {"nc_ptscloud_delinquent_tax": {"assessed_value": 20000}}}
    p = A.plan_bill_value(row, Counter())
    assert p["set"] == {} and p["raw"]["value_check"]["status"] == "unverified"
    assert p["raw"]["value_check"]["board_value"] == 20000
    assert A.plan_bill_value({**row, "market_value": 85000}, Counter()) is None


def test_no_offer_rests_on_an_unverified_value():
    from datetime import datetime
    from foreclosure_scraper.models import Listing, ListingType
    from foreclosure_scraper.valuation import calc
    now = datetime.now()
    check = {"status": "unverified", "board_value": 90000, "county_value": 20000}
    li = Listing(source="x.y", source_url="u", listing_type=ListingType.TAX_LIEN, state="NC",
                 market_value=90000, living_sqft=1200, property_kind=K.SINGLE_FAMILY,
                 first_seen=now, last_seen=now, raw={"value_check": check})
    c = calc.compute(li)
    assert c.offer_low is None and c.max_bid_70 is None and c.as_is_value
    li.raw = {}
    assert calc.compute(li).offer_low is not None
