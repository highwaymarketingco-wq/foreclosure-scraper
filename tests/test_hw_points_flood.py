"""Parcel points (R44, R48, R29) and flood zone (R45). Every value here is invented."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import fetch_parcel_points as fp  # noqa: E402
import hw_flood_zone as hf  # noqa: E402
import location_fill as lf  # noqa: E402


def square(lon, lat, d=0.001):
    return [[lon, lat], [lon, lat + d], [lon + d, lat + d], [lon + d, lat], [lon, lat]]


def test_centroid_and_answer():
    assert fp.centroid([square(-80.0, 35.0)]) == (35.0005, -79.9995)
    assert fp.centroid([square(10.0, 50.0)]) is None
    one = {"geometry": {"rings": [square(-80.0, 35.0)]}, "attributes": {"siteadd": "1 TEST RD", "scity": "A"}}
    far = {"geometry": {"rings": [square(-79.0, 35.0)]}, "attributes": {"siteadd": "1 TEST RD"}}
    two = {"geometry": {"rings": [square(-80.0, 35.0)]}, "attributes": {"siteadd": "2 TEST RD", "scity": "A"}}
    assert fp.answer([one, far]) is None
    # features that disagree on an attribute give no value for it
    assert fp.answer([one, two])["attrs"] == {"scity": "A"}


def test_layer_city_drops_county_names():
    assert lf.layer_city("county of testwood") == ""
    assert lf.layer_city("TESTWOOD COUNTY") == ""
    assert lf.layer_city("Sample Springs") == "SAMPLE SPRINGS"
    assert lf.layer_city("27000") == ""


def row(**kw):
    r = {"tier": "HOT", "block": None, "state": "NC", "county": "Testwood", "parcel_id": "0000-11111",
         "latitude": None, "longitude": None, "fills": {}, "src": {}, "why": {}}
    r.update(kw)
    return r


POINTS = {("NC", "Testwood", "000011111"): ({"lat": 35.1, "lon": -80.1, "attrs": {
    "landval": 100.0, "improvval": 50.0, "parval": 150.0}}, "NC OneMap parcels")}


def test_step_points_fills_only_readable_parcels():
    a, b, c = row(), row(block="no parcel id on the row"), row(latitude=35.0, longitude=-80.0)
    lf.step_points([a, b, c], POINTS)
    assert (a["fills"]["latitude"], a["fills"]["longitude"]) == (35.1, -80.1)
    assert a["fills"]["value_split"]["land_value"] == 100.0
    assert b["fills"] == {}
    assert "latitude" not in c["fills"]


def test_flood_blocks():
    assert hf.blocks({})["flood_zone"]["zone"] == "none mapped"
    assert hf.blocks({})["flood_zone"]["in_sfha"] is None
    got = hf.blocks({"FLD_ZONE": "AE", "SFHA_TF": "T"})
    assert got["flood"]["in_sfha"] and got["flood_zone"]["flood_risk"] == "high"


def test_flood_entry_waits_for_its_point():
    e = {"point": [35.1, -80.1], "raw": {}}
    assert "no point yet" in hf.still_applies(e, {"raw": {}})
    assert hf.still_applies(e, {"latitude": 35.1, "longitude": -80.1, "raw": {}}) is None
    assert hf.still_applies(e, {"latitude": 35.2, "longitude": -80.1, "raw": {}}) == "row's point changed"
    assert hf.still_applies(e, {"raw": {"flood_zone": {"zone": "X"}}}) == "row has a flood zone now"


def test_flood_drops_the_no_elevation_sentinel():
    got = hf.blocks({"FLD_ZONE": "X", "SFHA_TF": "F", "STATIC_BFE": -9999.0})
    assert got["flood"]["static_bfe"] is None


def test_second_pass_match_needs_owner_or_street():
    f = {"attributes": {"ownname": "EXAMPLE PAT Q", "siteadd": "12 SAMPLE RD"}}
    assert fp.corroborated(f, "PAT Q EXAMPLE", "")
    assert fp.corroborated(f, "", "12 Sample Road")
    assert not fp.corroborated(f, "OTHER PERSON", "99 SAMPLE RD")
    assert "123456 789" in fp.id_variants("123456789")


def test_county_filler_sale_dates_are_dropped():
    pts = {("NC", "Testwood", str(i)): ({"attrs": {"saledate": "2001-01-01" if i < 30 else f"2010-03-{i}"}}, "x")
           for i in range(40)}
    lf.drop_default_dates(pts)
    assert "saledate" not in pts[("NC", "Testwood", "0")][0]["attrs"]
    assert pts[("NC", "Testwood", "31")][0]["attrs"]["saledate"] == "2010-03-31"


def test_doubtful_parcel_and_far_point_are_not_used():
    r = {"owner_name": "EXAMPLE PAT", "street_address": "12 SAMPLE RD"}
    assert lf.other_property(r, {"ownname": "OTHER PERSON", "siteadd": "99 TEST ST"})
    assert not lf.other_property(r, {"ownname": "OTHER PERSON", "siteadd": "12 SAMPLE RD"})
    assert hf.far_from_parcel(35.0, -80.0, (35.1, -80.0))
    assert not hf.far_from_parcel(35.0, -80.0, (35.005, -80.0))
    assert not hf.far_from_parcel(35.0, -80.0, None)


class Fit:
    def __init__(self, zip_code="27000", inside=True):
        self.zip_code, self.inside = zip_code, inside

    def zip_at(self, lat, lon):
        return self.zip_code

    def in_county(self, state, county, lat, lon):
        return self.inside


def test_point_in_polygon_and_county():
    from foreclosure_scraper import geo_fit
    fit = geo_fit.Fit({("NC", "Testwood"): [square(-80.0, 35.0, 1.0)]}, {"27000": [square(-80.0, 35.0, 0.5)]})
    assert fit.in_county("NC", "testwood county", 35.2, -79.8) is True
    assert fit.in_county("NC", "Testwood", 36.5, -79.8) is False
    assert fit.in_county("NC", "Elsewhere", 35.2, -79.8) is None
    assert fit.zip_at(35.2, -79.8) == "27000" and fit.zip_at(35.9, -79.1) is None


def test_layer_city_and_zip_must_fit_the_point():
    r = row(latitude=35.0, longitude=-80.0)
    pairs = {("SAMPLE", "27000")}
    assert lf.fitting_situs(r, "SAMPLE", "27000", Fit(), pairs, {}, True) == ("SAMPLE", "27000")
    assert lf.fitting_situs(r, "FARAWAY", "28999", Fit(), pairs, {}, True) == (None, None)
    assert lf.fitting_situs(row(), "SAMPLE", "27000", Fit(), pairs, {}, True) == (None, None)


def test_location_note_keeps_earlier_provenance():
    prior = {"at": "2026-01-01", "filled": ["city"], "source": {"city": "a"},
             "unknown": {"year_built": "no", "sale": "no"}}
    note = {"at": "2026-01-02", "filled": ["year_built"], "source": {"year_built": "b", "city": "not written"}}
    got = lf.merged_note(prior, note)
    assert got["filled"] == ["city", "year_built"]
    assert got["source"] == {"city": "a", "year_built": "b"}
    assert got["unknown"] == {"sale": "no"} and got["first_at"] == "2026-01-01"


def test_split_must_reconcile_and_zero_building_on_a_house_is_unknown():
    from foreclosure_scraper.land_labels import sound_split
    s = {"land_value": 100.0, "building_value": 0.0}
    assert sound_split(s, {"property_kind": "land"}, totals=(100.0,)) == s
    assert sound_split(s, {"property_kind": "single_family"}, totals=(100.0,))["building_value"] is None
    assert sound_split(s, {"year_built": 1970}, totals=(100.0,))["building_value"] is None
    assert sound_split(s, {}, totals=(20.0,)) is None
    assert sound_split({"land_value": 60.0, "building_value": 60.0}, {"market_value": 100.0})
    assert sound_split({"land_value": 90.0, "building_value": 60.0}, {"market_value": 100.0}) is None


def test_flood_undo_leaves_a_value_changed_since(tmp_path):
    import json, sqlite3
    from collections import Counter
    db = sqlite3.connect(tmp_path / "b.db")
    db.execute("create table listings(id,dedupe_key,doc)")
    db.execute("insert into listings values(1,'k',?)", (json.dumps({"raw": {"flood_zone": {"zone": "X"}}}),))
    db.execute("insert into listings values(2,'k2',?)", (json.dumps({"raw": {"flood_zone": {"zone": "AE"}}}),))
    items = [{"id": i, "key": k, "old": {"flood_zone": None}, "new": {"flood_zone": {"zone": "X"}}}
             for i, k in ((1, "k"), (2, "k2"))]
    counts = Counter()
    assert list(hf.undo_patches(db, items, counts)) == [1]
    assert counts["left: value changed since the apply"] == 1
