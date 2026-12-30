"""R22: a voter's number is attached only on name plus the right street (2026-12-30). Invented people."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import voter_phone_pass as P  # noqa: E402
from foreclosure_scraper.models import Listing  # noqa: E402


def _li(owner="TESTER ADA Q", **kw):
    base = dict(source="counties_nc.test", source_url="https://x/y", listing_type="tax_lien", state="NC",
                county="Testcounty", street_address="12 TEST ST", zip_code="28000", owner_name=owner, raw={})
    return Listing.model_validate(base | kw)


def _voter(**kw):
    base = {"ncid": "A1", "county": "TESTCOUNTY", "city": " TESTVILLE ", "zip": "28000", "middle": "Q",
            "suffix": "", "phone": "8285550123", "name": "TESTER,ADA"}
    return base | kw


def _idx(*voters):
    return {("TESTER", "ADA", "12", "TEST ST"): list(voters)}


def test_name_and_street_in_the_same_county_match():
    v, kind, why = P.choose(_li(), _idx(_voter()))
    assert (kind, why) == ("property", "") and P.phone_block(v, kind)["match"] == "name+address"


def test_the_same_street_in_another_county_or_town_is_not_the_owner():
    assert P.choose(_li(), _idx(_voter(county="OTHER")))[0] is None
    assert P.choose(_li(), _idx(_voter(zip="28999")))[0] is None


def test_another_initial_two_people_or_no_phone_attach_nothing():
    assert P.choose(_li(), _idx(_voter(middle="Z")))[0] is None
    assert P.choose(_li(), _idx(_voter(), _voter(ncid="A2", phone="")))[2] == "more than one voter of that name"
    assert P.choose(_li(), _idx(_voter(phone="")))[2] == "voter lists no phone"


def test_a_mailing_address_needs_the_same_zip_or_city():
    li = _li(street_address=None, raw={"owner_mailing": {"mailing": "12 TEST ST TESTVILLE NC 28000"}})
    assert P.choose(li, _idx(_voter(county="OTHER")))[1] == "mailing"
    assert P.choose(li, _idx(_voter(county="OTHER", zip="28999")))[0] is None


def test_companies_and_estates_are_not_searched():
    assert P.why_not_searched(_li("TESTER HOLDINGS LLC")) == "owner is not a person"
    assert P.why_not_searched(_li("TESTER ADA HEIRS")) == "owner deceased or estate"
    assert P.why_not_searched(_li()) == ""


def test_a_different_full_middle_name_is_someone_else():
    idx = _idx(_voter(middle="QUINN"))
    assert P.choose(_li("TESTER ADA ROSE"), idx)[0] is None
    assert P.choose(_li("TESTER ADA QUINN"), idx)[0] is not None
    assert P.choose(_li("TESTER ADA & TESTER BOB"), idx)[0] is not None


def test_a_younger_generation_is_not_an_owner_without_the_suffix():
    assert P.choose(_li(), _idx(_voter(suffix="JR")))[0] is None
    assert P.choose(_li("TESTER ADA Q JR"), _idx(_voter(suffix="JR")))[0] is not None


def test_tax_mail_out_of_state_stops_the_property_match():
    for mail in ({"mailing": "9 ELSE ST OTHERTOWN VA 24000"}, {"mailing": "9 ELSE ST", "state": "GA"}):
        assert P.choose(_li(raw={"owner_mailing": mail}), _idx(_voter()))[0] is None
    assert P.choose(_li(raw={"owner_mailing": {"mailing": "9 ELSE ST OTHERTOWN NC 27000"}}), _idx(_voter()))[0]


def test_the_search_mark_is_never_published():
    from foreclosure_scraper.publish_internal import scrub_raw
    assert "phone_search" not in scrub_raw({"phone_search": {"result": "no free match"}}, internal=True)[0]


def test_a_father_and_son_stay_ambiguous():
    idx = _idx(_voter(), _voter(ncid="A2", suffix="JR"))
    assert P.choose(_li(), idx)[2] == "more than one voter of that name"
