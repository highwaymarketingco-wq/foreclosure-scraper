"""Tests for rod/strict_binding.py, the write-gate the owner required (2026-12-23) after a
real 30-row Columbus NC trial found 4/9 name-matched results (44%) were a different person's
deed (middle name/suffix mismatch) than the board's own owner_name."""
import sys

sys.path.insert(0, "src")
from foreclosure_scraper.rod.strict_binding import (  # noqa: E402
    description_references_parcel, full_identity_match, gate_chain_binding, parse_name_parts,
)


class _Li:
    def __init__(self, owner_name=None, legal_description=None, street_address=None):
        self.owner_name = owner_name
        self.legal_description = legal_description
        self.street_address = street_address


def test_parse_name_parts_board_style_with_parenthetical_suffix():
    assert parse_name_parts("GREEN JOHN (JR)") == {
        "last": "GREEN", "first": "JOHN", "middle": "", "suffix": "JR"}


def test_parse_name_parts_deed_style_with_middle_initial():
    assert parse_name_parts("BUTTS CHARLES MICHAEL") == {
        "last": "BUTTS", "first": "CHARLES", "middle": "MICHAEL", "suffix": ""}


def test_real_trial_mismatches_rejected():
    """The 4 real cases from the 2026-12-22 Columbus trial that must NOT be treated as the
    same person without description corroboration."""
    assert full_identity_match("PARKER CRYSTAL V", "PARKER CRYSTAL H.") is False
    assert full_identity_match("BUTTS CHARLES CHRISTOPHER", "BUTTS CHARLES MICHAEL") is False
    assert full_identity_match("THOMAS LINDA M", "THOMAS LINDA J.") is False
    assert full_identity_match("GREEN JOHN (JR)", "GREEN JOHN A") is False


def test_real_trial_match_accepted():
    """AUSTIN KAREN BURNEY <- AUSTIN KAREN B (same person, middle name expanded) must pass."""
    assert full_identity_match("AUSTIN KAREN BURNEY", "AUSTIN KAREN B") is True


def test_single_letter_middle_initial_is_compatible_both_directions():
    assert full_identity_match("SMITH JOHN H", "SMITH JOHN HAROLD") is True
    assert full_identity_match("SMITH JOHN HAROLD", "SMITH JOHN H.") is True


def test_different_middle_initials_rejected():
    assert full_identity_match("SMITH JOHN H", "SMITH JOHN M") is False


def test_missing_middle_on_either_side_does_not_contradict():
    assert full_identity_match("SMITH JOHN", "SMITH JOHN HAROLD") is True


def test_last_or_first_mismatch_always_rejected_regardless_of_middle():
    assert full_identity_match("SMITH JOHN H", "JONES JOHN H") is False
    assert full_identity_match("SMITH JOHN H", "SMITH JANE H") is False


def test_suffix_mismatch_rejected():
    assert full_identity_match("GREEN JOHN JR", "GREEN JOHN SR") is False


def test_description_reference_requires_two_shared_tokens():
    li = _Li(legal_description="PD:WMS TW 0.57 AC")
    assert description_references_parcel("PD:WMS TW 0.57 AC", li) is True
    assert description_references_parcel("PD:RANSOM TW 1.2 AC", li) is False


def test_description_reference_against_street_address():
    li = _Li(street_address="106 PETERSON RD")
    assert description_references_parcel("106 PETERSON RD RESIDENCE", li) is True


def test_description_reference_false_with_no_candidates():
    li = _Li()
    assert description_references_parcel("PD:WMS TW 0.57 AC", li) is False


def test_gate_accepts_book_page_and_sale_date_regardless_of_name():
    li = _Li(owner_name="PARKER CRYSTAL V")
    ok, reason = gate_chain_binding({"status": "book_page"}, li, {"grantee": "PARKER CRYSTAL H."})
    assert ok is True and reason == "book_page"
    ok, reason = gate_chain_binding({"status": "sale_date"}, li, {"grantee": "PARKER CRYSTAL H."})
    assert ok is True and reason == "sale_date"


def test_gate_rejects_contradicted_and_unbound_outright():
    li = _Li(owner_name="PARKER CRYSTAL V")
    ok, reason = gate_chain_binding({"status": "contradicted"}, li, {"grantee": "PARKER CRYSTAL V"})
    assert ok is False and reason == "contradicted"
    ok, reason = gate_chain_binding({"status": "unbound"}, li, {"grantee": "PARKER CRYSTAL V"})
    assert ok is False and reason == "unbound"


def test_gate_rejects_real_trial_mismatch_with_no_description():
    li = _Li(owner_name="PARKER CRYSTAL V", street_address="243 ELBOW RD")
    ok, reason = gate_chain_binding(
        {"status": "name_only"}, li,
        {"grantee": "PARKER CRYSTAL H.", "description": "TWNSHP:TATUM TW"})
    assert ok is False and reason == "name_only"


def test_gate_accepts_name_only_when_identity_and_description_both_corroborate():
    li = _Li(owner_name="AUSTIN KAREN BURNEY", legal_description="PD:WEL CRK TW 0.99 AC")
    ok, reason = gate_chain_binding(
        {"status": "name_only"}, li,
        {"grantee": "AUSTIN KAREN B", "description": "PD:WEL CRK TW 0.99 AC"})
    assert ok is True and reason == "strict_name_and_description"


def test_gate_rejects_name_match_without_description_corroboration():
    li = _Li(owner_name="AUSTIN KAREN BURNEY", legal_description="PD:WEL CRK TW 0.99 AC")
    ok, reason = gate_chain_binding(
        {"status": "name_only"}, li,
        {"grantee": "AUSTIN KAREN B", "description": "PD:SOME OTHER TOWNSHIP"})
    assert ok is False and reason == "name_only"


def test_gate_handles_missing_binding_entirely():
    li = _Li(owner_name="SMITH JOHN")
    ok, reason = gate_chain_binding(None, li, None)
    assert ok is False and reason == "name_only"


def test_gate_reads_plural_grantees_list_matching_real_stored_shape():
    """Real nc_chain-produced last_deed dicts (confirmed against live board data 2026-12-23)
    carry 'grantees' as a plural list, never a singular 'grantee' string -- this is the shape
    every NC ROD adapter actually stores, including the real HAWKINS/HORN/WALKER cases the
    board-wide audit surfaced the same day."""
    li = _Li(owner_name="HORN KELLY M", legal_description="LOT 13 PORT LOT 12 BLK 35 CONVERSE HEIGHTS")
    last_deed = {"grantors": ["POPLAR PARTNERS LLC"], "grantees": ["HORN KELLY M"],
                 "description": "LOT 13 PORT LOT 12 BLK 35 CONVERSE HEIGHTS FAIRVIEW AVE"}
    ok, reason = gate_chain_binding({"status": "name_only"}, li, last_deed)
    assert ok is True and reason == "strict_name_and_description"


def test_gate_checks_each_grantee_in_a_multi_party_deed_not_just_the_first():
    """A deed with several grantees (e.g. a conveyance to multiple joint owners) must match
    if ANY of them agrees with the board owner -- joining the list into one string first (the
    bug this test guards against) would garble the name and always fail to match."""
    li = _Li(owner_name="WALKER BEATRICE LYNN", legal_description="DURABLE POWER OF ATTORNEY")
    last_deed = {"grantors": ["WALKER DIANE L"],
                 "grantees": ["WALKER ALAN R", "WALKER ALAN RAY -AKA", "WALKER BEATRICE LYNN"],
                 "description": "DURABLE POWER OF ATTORNEY"}
    ok, reason = gate_chain_binding({"status": "name_only"}, li, last_deed)
    assert ok is True and reason == "strict_name_and_description"


def test_gate_never_matches_against_the_grantor_even_when_names_collide():
    """The grantor is the seller -- matching the board owner against it would be backwards (it
    would treat 'this parcel was sold BY someone of this name' as proof the current owner is
    confirmed). Only grantees should ever be checked."""
    li = _Li(owner_name="SAME NAME PERSON", legal_description="LOT 1 SOME SUB")
    last_deed = {"grantors": ["SAME NAME PERSON"], "grantees": ["DIFFERENT BUYER ENTIRELY"],
                 "description": "LOT 1 SOME SUB"}
    ok, reason = gate_chain_binding({"status": "name_only"}, li, last_deed)
    assert ok is False and reason == "name_only"
