"""Vacant-lot stamps against the county's building figure, and heir deed dates held as sale dates.
Made-up rows and caches."""
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import fix_vacant_and_deed_dates as F  # noqa: E402
from foreclosure_scraper import enrichment_vacant_landuse as V  # noqa: E402
from foreclosure_scraper import parcel_cache  # noqa: E402
from foreclosure_scraper.models import Listing, ListingType, PropertyKind  # noqa: E402


def _li(county="Example"):
    return Listing(source="counties_nc.example", source_url="https://example.org", state="NC", county=county,
                   parcel_id="1001", listing_type=ListingType.TAX_LIEN, property_kind=PropertyKind.UNKNOWN, raw={})


def _cache(tmp_path, monkeypatch, county, rows):
    monkeypatch.setattr(parcel_cache, "CACHE_DIR", tmp_path)
    path = parcel_cache._db_path(county, "NC")
    con = sqlite3.connect(path)
    con.execute("create table parcels(id text, land_use text)")
    con.executemany("insert into parcels values (?,?)", rows)
    con.commit()
    con.close()


def _enrich(monkeypatch, rec, li):
    monkeypatch.setattr(parcel_cache, "lookup", lambda *a, **k: rec)
    V.enrich_vacant_landuse([li])
    return li


def test_vacant_label_with_a_building_is_not_stamped(tmp_path, monkeypatch):
    _cache(tmp_path, monkeypatch, "Example", [("1001", "Vacant"), ("1002", "Improved")])
    li = _enrich(monkeypatch, {"land_use": "Vacant", "bldg_value": 80_000}, _li())
    assert "vacant_lot" not in li.raw and not li.land_use


def test_vacant_label_without_a_building_is_stamped(tmp_path, monkeypatch):
    _cache(tmp_path, monkeypatch, "Example", [("1001", "Vacant"), ("1002", "Improved")])
    li = _enrich(monkeypatch, {"land_use": "Vacant", "bldg_value": 0}, _li())
    assert li.raw["vacant_lot"]["land_use"] == "Vacant"


def test_a_cache_that_calls_every_parcel_vacant_says_nothing(tmp_path, monkeypatch):
    _cache(tmp_path, monkeypatch, "Example", [(str(i), "Vacant") for i in range(1200)])
    li = _enrich(monkeypatch, {"land_use": "Vacant"}, _li())
    assert "vacant_lot" not in li.raw


def test_patch_needs_every_county_record_to_show_a_building():
    assert F.built([{"building": 50_000}]) and F.built([{"building": "24000"}])
    assert not F.built([{"building": 50_000}, {"building": 0}])
    assert not F.built([]) and not F.built(None) and not F.built([{"building": None}])
    p = F.vacant_patch({"land_use": "Vacant", "raw": {"vacant_lot": {"source": "parcel_cache_landuse"}}})
    assert p["patch"] == {"raw": {"vacant_lot": None}, "land_use": "Improved"}


def test_only_an_heir_rows_past_deed_date_is_moved():
    row = {"source": F.HEIR, "listing_type": "estate_lead", "sale_date": "1999-01-02T00:00:00",
           "raw": {"heir_estate": {"last_deed_date": "1999-01-02"}}}
    p = F.deed_patch(row, "2026-12-30")
    assert p["patch"]["sale_date"] is None and p["patch"]["raw"]["heir_estate"]["last_deed_date"] == "1999-01-02"
    assert F.deed_patch({**row, "sale_date": "2027-02-01"}, "2026-12-30") is None
    assert F.deed_patch({**row, "source": "counties_sc.other"}, "2026-12-30") is None
    assert F.deed_patch({**row, "raw": {**row["raw"], "also_seen_in": ["x"]}}, "2026-12-30") is None
    assert F.deed_patch({**row, "raw": {"heir_estate": {"last_deed_date": "2001-01-01"}}}, "2026-12-30") is None


def test_a_row_that_moved_since_the_plan_is_left():
    old = {"sale_date": "x", "raw": {"vacant_lot": {"a": 1}}}
    assert F.unmoved({"sale_date": "x", "raw": {"vacant_lot": {"a": 1}}}, old)
    assert not F.unmoved({"sale_date": "y", "raw": {"vacant_lot": {"a": 1}}}, old)
    assert not F.unmoved({"sale_date": "x", "raw": {}}, old)


def test_a_shed_sized_value_is_not_a_building_unless_the_record_describes_a_dwelling():
    assert not V.has_building({"bldg_value": 15_000})
    assert V.has_building({"bldg_value": 15_000, "year_built": 1965})
    assert V.has_building({"bldg_value": 15_000, "living_sqft": 900})
    assert not V.has_building({"bldg_value": 8_000, "year_built": 1965})
    assert V.has_building({"improvement_value": 20_000})


def test_davidsons_flat_site_value_is_not_a_building():
    assert not V.has_building({"bldg_value": 12_000}, "Davidson", "NC")
    assert not V.has_building({"bldg_value": 24_000}, "Davidson County", "NC")
    assert V.has_building({"bldg_value": 32_000}, "Davidson", "NC")
    assert V.has_building({"bldg_value": 24_000}, "Surry", "NC")


def test_restore_puts_back_only_a_stamp_that_was_removed():
    old = {"raw": {"vacant_lot": {"a": 1}}, "land_use": "Vacant"}
    p = F.restore_patch({"raw": {}, "land_use": "Improved"}, old)
    assert p == {"raw": {"vacant_lot": {"a": 1}}, "land_use": "Vacant"}
    assert F.restore_patch({"raw": {"vacant_lot": {"a": 1}}, "land_use": "Vacant"}, old) is None


def test_the_write_call_matches_the_board_writers_signature():
    import inspect
    inspect.signature(F.patch_rows_by_id).bind({}, {}, docs_dir=Path("docs"))


def test_the_rows_own_county_figures_count_when_the_cache_has_no_building_value(tmp_path, monkeypatch):
    _cache(tmp_path, monkeypatch, "Example", [("1001", "Vacant"), ("1002", "Improved")])
    li = _li()
    li.raw["value_split"] = {"building_value": 90_000}
    assert "vacant_lot" not in _enrich(monkeypatch, {"land_use": "Vacant"}, li).raw
    assert V.has_building({"living_sqft": 1200})
