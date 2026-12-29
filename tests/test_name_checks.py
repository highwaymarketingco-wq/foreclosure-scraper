"""Rule 57: a name-only match counts until every second check has failed."""
from datetime import date

from foreclosure_scraper import name_checks as N
from foreclosure_scraper.distress_score import _score_group
from foreclosure_scraper.models import Listing

TODAY = date(2026, 12, 29)


def row(**kw):
    base = {"source": "counties_nc.sample_tax", "source_url": "https://example.test/x",
            "listing_type": "tax_lien", "state": "NC", "county": "Wake", "parcel_id": "111",
            "owner_name": "SAMPLE PERSON", "raw": {}}
    base.update(kw)
    return base


def resolved(**kw):
    raw = {"resolved_from_name": {"confidence": "strong", "query_name": "Jordan Testerman"}}
    raw.update(kw.pop("raw", {}))
    return row(raw=raw, defendant=kw.pop("defendant", "Jordan Testerman"), **kw)


def test_no_property_is_not_confirmed():
    r = row(parcel_id=None, listing_type="lien_claim")
    b = N.check(r, ["lien_claim"], None, TODAY)
    assert b["not_confirmed"] == ["lien_claim"] and "why" in b


def test_county_record_naming_the_property_confirms():
    r = row(listing_type="estate_lead", owner_name="TESTERMAN JORDAN HEIRS")
    assert N.check(r, ["estate_lead"], None, TODAY)["confirmed"] == {
        "estate_lead": "source_record_names_property"}


def test_name_resolved_row_without_a_second_identifier():
    b = N.check(resolved(), ["tax_lien"], {"owner": "TESTERMAN JORDAN"}, TODAY)
    assert b["not_confirmed"] == ["tax_lien"] and b["tried"]["dob"] == "no_data"


def test_owner_name_rewritten_from_the_county_layer_is_not_a_second_person():
    r = resolved(owner_name="TESTERMAN CASEY")
    b = N.check(r, ["tax_lien"], {"owner": "TESTERMAN CASEY & JORDAN"}, TODAY)
    assert b["not_confirmed"] == ["tax_lien"]


def test_second_named_person_on_the_owner_line_confirms():
    r = resolved(defendant="Jordan Testerman; Casey Testerman")
    b = N.check(r, ["tax_lien"], {"owner": "TESTERMAN JORDAN & TESTERMAN CASEY"}, TODAY)
    assert b["confirmed"] == {"tax_lien": "parcel_deed"}


def test_one_person_spelled_two_ways_is_not_two():
    r = resolved(defendant="Justine Testerman; Justin Testerman")
    b = N.check(r, ["tax_lien"], {"owner": "TESTERMAN JUSTIN & TESTERMAN JUSTINE"}, TODAY)
    assert b["not_confirmed"] == ["tax_lien"]


def test_published_address_matching_the_parcel_confirms():
    r = resolved(description="Sale of 12 Example Road, notice")
    b = N.check(r, ["tax_lien"], {"address": "12 EXAMPLE RD"}, TODAY)
    assert b["confirmed"] == {"tax_lien": "address"}


def test_divorce_needs_its_own_link_not_the_rows_address():
    r = row(street_address="12 Example Road",
            raw={"divorce": {"case_count": 1, "cases": [{"parties": "Jordan Testerman vs. Lee Other"}]}})
    parcel = {"address": "12 EXAMPLE RD", "owner": "TESTERMAN JORDAN & TESTERMAN CASEY"}
    assert N.check(r, ["divorce"], parcel, TODAY)["not_confirmed"] == ["divorce"]
    parcel["owner"] = "TESTERMAN JORDAN & OTHER LEE"
    assert N.check(r, ["divorce"], parcel, TODAY)["confirmed"] == {"divorce": "parcel_deed"}


def test_block_holds_no_names_or_addresses():
    b = N.check(resolved(), ["tax_lien"], {"owner": "TESTERMAN JORDAN"}, TODAY)
    assert "TESTERMAN" not in str(b).upper()


def test_scorer_drops_only_what_was_refused_on_the_same_parcel():
    r = resolved(listing_type="tax_sale", sale_date="2027-02-01T00:00:00")
    before = _score_group([Listing.model_validate(r)], {}, TODAY)
    assert "tax_sale" in before["signals"]
    r["raw"]["name_check"] = {"parcel_id": "111", "not_confirmed": ["tax_sale"]}
    after = _score_group([Listing.model_validate(r)], {}, TODAY)
    assert "tax_sale" not in after["signals"]
    r["raw"]["name_check"]["parcel_id"] = "999"                    # parcel re-assigned since
    assert "tax_sale" in _score_group([Listing.model_validate(r)], {}, TODAY)["signals"]


def test_the_sources_own_parcel_number_confirms_and_a_different_one_does_not():
    r = resolved(source="counties_nc.sample_tax", raw={"sample_tax": {"parcel": "29299"},
                                                       "gis_attrs_full": {"REID": "29299"}})
    assert N.check(r, ["tax_lien"], None, TODAY)["confirmed"] == {
        "tax_lien": "source_record_names_property"}
    r = resolved(source="counties_nc.sample_tax", raw={"sample_tax": {"parcel": "55555"}})
    assert N.check(r, ["tax_lien"], None, TODAY)["not_confirmed"] == ["tax_lien"]


def test_deed_book_and_page_or_parcel_number_in_the_sources_words_confirm():
    r = resolved(description="Conveyed in Deed Book 976 at Page 60",
                 raw={"county_deed_ref": {"book": "976", "page": "60"}})
    assert N.check(r, ["tax_lien"], None, TODAY)["confirmed"] == {"tax_lien": "parcel_deed"}
    r = resolved(parcel_id="4047-00-56-7111", description="parcel 4047-00-56-7111, $10 due")
    assert N.check(r, ["tax_lien"], None, TODAY)["confirmed"] == {"tax_lien": "parcel_deed"}


def test_parcel_in_the_sources_record_link_or_block_is_not_name_attached():
    link = "https://example.test/query?where=PIN%3D%273546-52-5394%27&f=html"
    r = resolved(source="counties_nc.sample_vacant", parcel_id="3546-52-5394", source_url=link)
    assert not N.name_attached(r)
    assert N.check(r, ["tax_lien"], None, TODAY)["confirmed"] == {
        "tax_lien": "source_record_names_property"}
    r = resolved(source="counties_nc.sample_vacant", parcel_id="999888",
                 raw={"sample_gis": {"PIN": "999888"}})
    assert not N.name_attached(r)
    assert N.name_attached(resolved(source="counties_nc.sample_vacant", parcel_id="999888",
                                    source_url=link))


def test_party_only_source_stays_name_attached():
    r = resolved(source="nc_ecourts_judgments", parcel_id="999888",
                 source_url="https://example.test/?pin=999888")
    assert N.name_attached(r)


def test_resolver_name_rejected_by_the_county_roll_is_not_name_attached():
    conflict = {"decision": "row", "reason": "unbound_record", "loser": "TESTERMAN JORDAN"}
    rn = {"confidence": "exact", "matched_owner": "TESTERMAN JORDAN"}
    r = row(raw={"resolved_from_name": rn, "owner_conflict": conflict})
    assert not N.name_attached(r)
    conflict["loser"] = "SOMEONE ELSE"
    assert N.name_attached(r)


def test_the_source_blocks_own_mailing_confirms_against_the_county_record():
    block = {"mailing": {"addr": "PO BOX 55", "zip": "27000"}}
    r = resolved(raw={"sample_tax": block})
    assert N.check(r, ["tax_lien"], {"owner_mailing": "PO Box 55, Town NC 27000"},
                   TODAY)["confirmed"] == {"tax_lien": "address"}
    assert N.check(r, ["tax_lien"], {"owner_mailing": "PO Box 55, Town NC 28000"},
                   TODAY)["not_confirmed"] == ["tax_lien"]
    r = resolved(raw={"sample_tax": {"owner_mailing": {"addr": "12 Example Rd"}}})
    assert N.check(r, ["tax_lien"], {"owner_mailing": "12 EXAMPLE ROAD"}, TODAY)["confirmed"]
    r["raw"]["owner_mailing"] = "12 Example Rd"           # a copy of the block proves nothing
    assert N.check(r, ["tax_lien"], None, TODAY)["not_confirmed"] == ["tax_lien"]


def test_a_parcel_layer_row_is_not_name_attached():
    r = resolved(source="counties_sc.spartanburg_vacant",
                 raw={"vacant": {"source": "spartanburg_city_registry"}})
    assert not N.name_attached(r)
    assert N.name_attached(resolved(source="counties_sc.spartanburg_vacant"))
