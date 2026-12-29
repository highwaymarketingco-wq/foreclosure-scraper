"""A matcher that copies data from a record must take only the row's own house and street."""
from __future__ import annotations

import pytest

from foreclosure_scraper.situs_match import exact_house_street


@pytest.mark.parametrize("row,record,city,ok", [
    ("1 Elm St", "1 Elm Street", None, True),
    ("1 Elm St", "11 Elm St", None, False),
    ("11 Elm St", "1 Elm St", None, False),
    ("1 Elm St", "100 Elm St", None, False),
    ("1 Oak St", "1 Oak Hill Dr", None, False),
    ("1 Elm St", "1 Elm Dr", None, False),
    ("1 Elm", "1 Elm St", None, True),
    ("1 N Main St", "1 S Main St", None, False),
    ("123 Main St", "123 1/2 Main St", None, False),
    ("Elm St", "1 Elm St", None, False),
    ("", "1 Elm St", None, False),
    ("1 Elm St", "1 ELM ST SHELBY, NC 28150", None, True),
    ("1 Elm St", "1 ELM ST SHELBY, NC", "Shelby", True),
    ("6700 South Blvd", "6700 SOUTH BV CHARLOTTE, NC", "Charlotte", True),
    ("6700 South Blvd", "6700 EAST BV CHARLOTTE, NC", "Charlotte", False),
    ("3830 BROWNE'S FERRY RD", "3830 BROWNES FERRY RD", None, True),
])
def test_exact_house_street(row, record, city, ok):
    assert exact_house_street(row, record, city=city) is ok


def _li(street="1 Elm St", **kw):
    from foreclosure_scraper.models import Listing
    base = dict(source="t", source_url="https://example.test/r", state="NC", county="Test", street_address=street,
                zip_code="28000", city="Testville")
    base.update(kw)
    return Listing(**base)


def _sold(street, **kw):
    base = {"street": street, "zip_code": "28000", "city": "Testville", "sqft": 1500.0,
            "beds": 3.0, "full_baths": 2.0, "year_built": 1990.0, "lot_sqft": 9000.0}
    base.update(kw)
    return base


def test_spec_backfill_never_takes_a_neighbour_with_a_longer_number():
    from foreclosure_scraper.enrichment_comps import _backfill_property_data
    li = _li()
    _backfill_property_data(li, [_sold("11 Elm St"), _sold("1 Elm Station Rd")])
    assert (li.living_sqft, li.bedrooms, li.year_built, li.lot_size_sqft) == (None,) * 4
    assert "spec_fill" not in li.raw


def test_spec_backfill_exact_record_marks_every_field():
    from foreclosure_scraper.enrichment_comps import _backfill_property_data
    li = _li()
    _backfill_property_data(li, [_sold("11 Elm St", sqft=900.0), _sold("1 Elm Street")])
    assert (li.living_sqft, li.bedrooms, li.bathrooms, li.year_built, li.lot_size_sqft) == (
        1500.0, 3.0, 2.0, 1990, 9000.0)
    assert set(li.raw["spec_fill"]) == {"living_sqft", "bedrooms", "bathrooms", "year_built",
                                        "lot_size_sqft"}
    assert li.raw["spec_fill"]["bedrooms"]["record_street"] == "1 Elm Street"


@pytest.mark.parametrize("record", [
    _sold("1 Elm St", zip_code="28111"),
    _sold("1 Elm St", zip_code="", city="Otherburg"),
    _sold("1 Elm St", unit="Unit 4"),
])
def test_spec_backfill_refuses_other_zip_city_or_unit(record):
    from foreclosure_scraper.enrichment_comps import _backfill_property_data
    li = _li()
    _backfill_property_data(li, [record])
    assert li.living_sqft is None


def test_county_gis_records_are_filtered_to_the_address():
    from foreclosure_scraper.enrichment_arcgis import _records_at_address
    rows = [{"SITUS_ADDR": "11 ELM ST"}, {"SITUS_ADDR": "1 ELM HILL RD"}, {"SITUS_ADDR": "1 ELM ST"},
            {"OWNER": "no situs"}]
    assert _records_at_address(rows, "1 Elm St") == [rows[2]]


def test_ncpts_never_takes_a_substring_or_the_only_result():
    from foreclosure_scraper.enrichment_ncpts_lrc import _match_parcel
    li = _li()
    assert _match_parcel([{"propertyAddress1": "11 ELM ST"}], li) is None
    assert _match_parcel([{"propertyAddress1": "1 OAK ST"}], li) is None
    good = {"propertyAddress1": "1 ELM ST"}
    assert _match_parcel([{"propertyAddress1": "11 ELM ST"}, good], li) is good


def test_estate_index_address_is_whole_words():
    from foreclosure_scraper.estate_case_side_index import address_match
    assert not address_match({"executor": "X, 11 Elm St"}, {"street_address": "1 Elm St"})
    assert address_match({"executor": "X, 1 Elm St"}, {"street_address": "1 Elm St"})


def test_voter_street_key_uses_the_whole_street():
    from foreclosure_scraper.enrichment_voter_phone import _street_key
    assert _street_key("12 Oak Hill Rd") != _street_key("12 Oak Ridge Rd")
    assert _street_key("12 Northwood Dr") != _street_key("12 Northwind Dr")
    assert _street_key("12 OAK HILL ROAD") == _street_key("12 Oak Hill Rd")


@pytest.mark.parametrize("a,b", [
    ("12 US Hwy 70", "12 US Hwy 25"), ("12 NC 9", "12 NC 150"), ("12 N Main St", "12 S Main St"),
    ("12 N Main St", "12 Main St"), ("12A Oak St", "12 Oak St"), ("12A Oak St", "12B Oak St"),
    ("12 Oak St Ext", "12 Oak St"), ("12 Big Cove Branch Rd", "12 Big Cove Rd"),
])
def test_voter_street_key_keeps_route_direction_letter_and_ext(a, b):
    from foreclosure_scraper.enrichment_voter_phone import _street_key
    assert _street_key(a) != _street_key(b)


def test_voter_street_key_normalises_spelling_order_and_city_tail():
    from foreclosure_scraper.enrichment_voter_phone import _street_key
    assert _street_key("12 70 Highway E") == _street_key("12 E Hwy 70")
    assert _street_key("12 Oak Street Extension") == _street_key("12 OAK ST EXT")
    assert _street_key("12-A Oak St") == _street_key("12A Oak St")
    assert _street_key("12 Elm St Testville NC 28000") == _street_key("12 ELM ST")
    assert _street_key("PO Box 12") is None


def test_zillow_search_result_must_be_the_address():
    import json
    from foreclosure_scraper.enrichment_zestimate import _extract_zestimate_from_next_data

    def page(street):
        data = {"props": {"pageProps": {"searchPageState": {"cat1": {"searchResults": {
            "listResults": [{"addressStreet": street, "unformattedPrice": 100000}]}}}}}}
        return f'<script id="__NEXT_DATA__" type="application/json">{json.dumps(data)}</script>'

    assert _extract_zestimate_from_next_data(page("11 Elm St"), "1 Elm St") is None
    assert _extract_zestimate_from_next_data(page("1 Elm St"), "1 Elm St")["zestimate"] == 100000


def test_cama_condition_by_address_takes_only_the_address():
    import asyncio
    from foreclosure_scraper.enrichment_cama_condition import _fetch_by_address

    class _R:
        status_code = 200

        def json(self):
            return {"features": [{"attributes": {"ADDR": "11 ELM ST", "C": "Poor"}},
                                 {"attributes": {"ADDR": "1 ELM ST", "C": "Good"}}]}

    class _C:
        async def get(self, *a, **k):
            return _R()

    cfg = {"url": "http://x", "addr_field": "ADDR", "condition_field": "C"}
    got = asyncio.run(_fetch_by_address(_C(), cfg, "1 Elm St"))
    assert got["condition"] == "Good"
