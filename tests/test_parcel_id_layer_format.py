"""Three rolls published a parcel id the county layer does not key on (Forsyth suffix, Guilford
'-000', Hyde account number). The writers now publish the layer's form. No network."""
import asyncio
import json

from foreclosure_scraper.models import _normalize_parcel
from foreclosure_scraper.scrapers.counties_nc import guilford_tax_foreclosures as g
from foreclosure_scraper.scrapers.counties_nc import nc_ptscloud_delinquent_tax as m
from foreclosure_scraper.tax_binding import BOUND, bind_block

HEAD = ("BILL_TYPE,PARCEL_NUM,TAX_YEAR,OWNER_NAME,MAIL_ADDR1,MAIL_CITY,MAIL_STATE,MAIL_ZIP,"
        "ABSTRACT_ASSESS_VALUE,TOTAL_DUE_AMOUNT,BILL_NUMBER\n")


def _leads(county, parcel, owner="DOE, JANE"):
    row = f'REI,{parcel},2024,"{owner}",,,,,50000,100.00,B1\n'
    return m._parse_csv(HEAD + row, county, "NC", county)


def test_forsyth_publishes_two_digit_suffix_and_keeps_the_roll_string():
    li = _leads("Forsyth", "1111-22-3333.000")[0]
    assert li.parcel_id == "1111-22-3333.00"
    assert li.raw["nc_ptscloud_delinquent_tax"]["parcel_raw"] == "1111-22-3333.000"
    assert _normalize_parcel(li.parcel_id) == _normalize_parcel("1111-22-3333.000")
    assert bind_block(li, "nc_ptscloud_delinquent_tax", li.raw["nc_ptscloud_delinquent_tax"]) in BOUND


def test_other_counties_are_untouched():
    assert _leads("Madison", "1111-22-3333.000")[0].parcel_id == "1111-22-3333.000"


def test_guilford_adds_the_layer_suffix():
    li = g.build_listing({"PIN": "7899000001", "Owner": "DOE JANE"})
    assert li.parcel_id == "7899000001-000"
    assert _normalize_parcel(li.parcel_id) == "7899000001"
    assert g.build_listing({"PARCEL_ID": "12345"}).parcel_id == "12345"


def _run(monkeypatch, tmp_path, leads, answer):
    async def fake(_c, _accounts):
        if isinstance(answer, Exception):
            raise answer
        return answer
    monkeypatch.setattr(m, "_query_hyde_layer", fake)
    monkeypatch.setattr(m, "HYDE_MAP_PATH", tmp_path / "map.json")
    return asyncio.run(m._apply_hyde_pins(None, leads))


def test_hyde_account_swapped_only_on_one_hit_with_the_same_owner(monkeypatch, tmp_path):
    hit = {"altparno": "1234", "parno": "9500000001", "ownname": "DOE JANE"}
    leads = _leads("Hyde", "1234")
    assert _run(monkeypatch, tmp_path, leads, [hit]) == 1
    assert leads[0].parcel_id == "9500000001"
    assert leads[0].raw["nc_ptscloud_delinquent_tax"]["parcel_raw"] == "1234"
    assert bind_block(leads[0], "nc_ptscloud_delinquent_tax",
                      leads[0].raw["nc_ptscloud_delinquent_tax"]) in BOUND
    for answer in ([hit, dict(hit, parno="9500000002")], [dict(hit, ownname="ROE RICHARD")], []):
        other = _leads("Hyde", "1234")
        assert _run(monkeypatch, tmp_path, other, answer) == 0
        assert other[0].parcel_id == "1234"


def test_hyde_failed_query_uses_the_saved_pair(monkeypatch, tmp_path):
    (tmp_path / "map.json").write_text(json.dumps({"1234": "9500000001"}))
    leads = _leads("Hyde", "1234")
    assert _run(monkeypatch, tmp_path, leads, RuntimeError("down")) == 1
    assert leads[0].parcel_id == "9500000001"
