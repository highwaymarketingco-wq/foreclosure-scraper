"""Stored voter phones against the identity rules (2026-12-30). Invented people."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import recheck_voter_phones as R  # noqa: E402
from foreclosure_scraper import enrichment_voter_phone as V  # noqa: E402
from foreclosure_scraper.models import Listing  # noqa: E402

NUM = "8285550123"


def _li(owner="TESTER ADA", **kw):
    base = dict(source="counties_nc.test", source_url="https://x/y", listing_type="tax_lien", state="NC",
                county="Testcounty", street_address="12 TEST ST", zip_code="28000", owner_name=owner, raw={})
    return Listing.model_validate(base | kw)


def _voter(**kw):
    return {"ncid": "A1", "county": "TESTCOUNTY", "city": " TESTVILLE ", "zip": "28000", "middle": "",
            "suffix": "", "phone": NUM, "name": "TESTER,ADA", "street": ("12", "TEST ST")} | kw


def _idx(*v):
    return {("TESTER", "ADA", "12", "TEST ST"): list(v)}


def test_the_owner_at_the_property_passes_even_after_a_number_change():
    v = _voter()
    assert R.verdict(_li(), NUM, _idx(v), {NUM: [v]}, set()) == ""
    assert R.verdict(_li(), NUM, _idx(_voter(phone="8285550999")), {}, set()) == ""


def test_a_namesake_in_another_county_fails():
    other = _voter(ncid="B1", county="OTHER", zip="27000", city=" ELSE ")
    assert R.verdict(_li(), NUM, _idx(other), {NUM: [other]}, set()) == "namesake_elsewhere"
    home = _voter(phone="8285550999")
    assert R.verdict(_li(), NUM, _idx(home, other), {NUM: [other]}, set()) == "another_voters_number"


def test_a_household_number_passes_and_a_number_nowhere_is_unconfirmed():
    v = _voter(phone="")
    spouse = _voter(ncid="C1", name="TESTER,BOB")
    assert R.verdict(_li(), NUM, _idx(v), {NUM: [spouse]}, set()) == ""
    assert R.verdict(_li(), NUM, {}, {}, set()) == "unconfirmed"
    assert R.verdict(_li(), NUM, _idx(v), {}, {NUM}) == "blocked_number"


def test_an_identity_flag_does_not_block_the_number_for_its_real_owner():
    op = {"phone": "(828) 555-0123", "do_not_dial": True, "do_not_dial_reason": V.VOTER_RULE_REASON + "x"}
    assert V.blocked_numbers({"owner_phone": op}) == set()
    assert V.blocked_numbers({"owner_phone": dict(op, do_not_dial_reason="asked us to stop")}) == {NUM}


def test_a_do_not_call_answer_on_any_row_blocks_the_number():
    scrub = [{"phone": "(828) 555-0123", "dnc_status": "on_registry"}]
    assert V.blocked_numbers({"dnc_scrub": scrub}) == {NUM}
    assert V.blocked_numbers({"dnc_scrub": [dict(scrub[0], dnc_status="clear")]}) == set()


def test_a_scrub_echo_of_an_identity_flag_blocks_only_that_row():
    e = {"phone": "(828) 555-0123", "dnc_status": "do_not_dial", "block_reason": "sc_xref_identity_contradicted"}
    assert V.blocked_numbers({"dnc_scrub": [e]}) == set()
    assert V.blocked_numbers({"dnc_scrub": [dict(e, block_reason="people_search_walled")]}) == {NUM}


def test_a_bare_mailing_line_is_read_in_the_rows_county():
    li = _li(street_address=None, zip_code=None, raw={"owner_mailing": {"mailing": "12 TEST ST"}})
    assert V.choose(li, _idx(_voter()))[0]
    assert V.choose(li, _idx(_voter(county="OTHER")))[0] is None
    city = _li(street_address=None, raw={"owner_mailing": {"mailing": "12 TEST ST ELSEVILLE"}})
    assert V.choose(city, _idx(_voter()))[0] is None
    away = _li(street_address=None, raw={"owner_mailing": {"mailing": "12 TEST ST", "mail_state": "SC"}})
    assert V.choose(away, _idx(_voter()))[0] is None


def test_co_owners_each_match_but_two_of_one_name_do_not():
    ada, bob = _voter(), _voter(ncid="B2", name="TESTER,BOB", phone="8285550999")
    idx = {("TESTER", "ADA", "12", "TEST ST"): [ada], ("TESTER", "BOB", "12", "TEST ST"): [bob]}
    two = _li("TESTER ADA & TESTER BOB")
    assert R.verdict(two, "8285550999", idx, {"8285550999": [bob]}, set()) == ""
    assert V.choose(two, idx)[0]["name"] == "TESTER,ADA"
    same = _idx(_voter(), _voter(ncid="A2", suffix="JR"))
    assert R.verdict(two, NUM, same, {NUM: [_voter()]}, set()) == "two_voters"
    assert R.verdict(_li(), "8285550999", idx, {"8285550999": [bob]}, set()) == ""   # household


def test_an_initial_or_two_middle_names_are_no_conflict():
    for owner, middle in (("TESTER ADA QUINN", "Q"), ("TESTER ADA ANN", "MARY ANN"), ("TESTER ADA Q", "QUINN")):
        assert V.same_person(owner, _voter(middle=middle)), (owner, middle)
    assert not V.same_person("TESTER ADA ROSE", _voter(middle="Q"))
    assert not V.same_person("TESTER ADA ROSE", _voter(middle="MARY ANN"))


def test_the_identity_gate_never_takes_over_a_voter_rule_mark():
    import foreclosure_scraper.enrichment_sc_phone as G
    li = _li("NEWOWNER PAT", raw={"owner_phone": {
        "phone": "(828) 555-0123", "source": "ncsbe_voter", "match": "name+address",
        "matched_name": "TESTER,ADA", "do_not_dial": True, "do_not_dial_reason": "voter_rule_two_voters"}})
    idx = G.VoterIdentityIndex(voter_dir="/nonexistent")
    G.flag_unverified_xref_phones([li], apply=True, index=idx)
    assert li.raw["owner_phone"]["do_not_dial_reason"] == "voter_rule_two_voters"


def test_a_street_ending_stored_as_a_state_is_not_one():
    for end in ("RD", "CT", "DR"):
        raw = {"owner_mailing": {"mailing": f"9 ELSE {end}", "mail_state": end, "out_of_state": True}}
        assert not V.mail_out_of_state(raw), end
    assert V.mail_out_of_state({"owner_mailing": {"mailing": "9 ELSE ST X CT 06000", "mail_state": "CT"}})
