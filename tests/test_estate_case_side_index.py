"""estate_case_side_index.py — item 4 (DPA audit 2026-12-22): the side index + matcher for
staged nc_ecourts_estates cases. Every name/address here is fictional."""
from __future__ import annotations

from foreclosure_scraper.estate_case_side_index import (
    address_match,
    build_side_index,
    death_bound_from_case,
    match_strength,
    surname_match,
)

ALAMANCE_ROW = {
    "source": "counties_nc.nc_ecourts_estates",
    "county": "Alamance",
    "state": "NC",
    "owner_name": "JOHNSON STEPHANIE",
    "case_number": "26E000980-000",
    "raw": {"nc_ecourts_estates": {
        "case_type": "Decedents' Estate - Full Administration",
        "filed_date": "9/23/2026",
        "filed_date_iso": "2026-09-23",
        "decedent": "JOHNSON STEPHANIE",
        "executor": None,
        "heirs": None,
        "parties": [{"name": "JOHNSON STEPHANIE", "role": "Decedent"}],
    }},
}


def test_build_side_index_reads_the_real_staged_shape():
    out = build_side_index([ALAMANCE_ROW])
    assert out == [{
        "case_number": "26E000980-000",
        "decedent_name": "JOHNSON STEPHANIE",
        "county": "Alamance",
        "state": "NC",
        "case_type": "Decedents' Estate - Full Administration",
        "filing_date": "2026-09-23",
        "executor": None,
        "heirs": [],
        "source": "counties_nc.nc_ecourts_estates",
    }]


def test_build_side_index_skips_a_row_with_no_estate_block():
    assert build_side_index([{"county": "Wake", "owner_name": "X", "raw": {}}]) == []


def _case(**over):
    base = {"case_number": "26E000001-000", "decedent_name": "SMITH JOHN",
            "county": "Wake", "state": "NC", "case_type": "Small Estate",
            "filing_date": "2026-06-01", "executor": None, "heirs": []}
    base.update(over)
    return base


def _board(**over):
    base = {"owner_name": "SMITH JOHN", "county": "Wake", "state": "NC",
            "street_address": None, "raw": {}}
    base.update(over)
    return base


def test_match_strength_none_when_county_disagrees():
    assert match_strength(_case(county="Durham"), _board()) == "none"


def test_match_strength_none_when_name_disagrees():
    assert match_strength(_case(decedent_name="DOE JANE"), _board()) == "none"


def test_match_strength_possible_when_only_name_and_county_agree():
    # the real shape on all 12,597 staged rows today: no executor/heirs/address at all.
    assert match_strength(_case(), _board()) == "possible"


def test_match_strength_strict_via_address_match():
    case = _case(executor="JANE SMITH", heirs=[], )
    case["pr_address"] = "123 MAIN ST RALEIGH NC"
    board = _board(street_address="123 Main St")
    assert address_match(case, board) is True
    assert match_strength(case, board) == "strict"


def test_match_strength_strict_via_mailing_address_match():
    case = _case()
    case["pr_mailing"] = "PO BOX 42 RALEIGH NC"
    board = _board(raw={"owner_mailing": {"mailing": "PO BOX 42 RALEIGH NC", "source": "x"}})
    assert match_strength(case, board) == "strict"


def test_match_strength_strict_via_executor_surname_matching_a_co_owner():
    # an uncommon surname -- see the _COMMON_SURNAMES tests below for why SMITH
    # specifically needs two agreeing given tokens, not one.
    case = _case(executor="FEATHERSTONE JANE")
    board = _board(raw={"gis": {"owner": "FEATHERSTONE JOHN AND JANE"}})
    assert surname_match(case, board) is True
    assert match_strength(case, board) == "strict"


def test_match_strength_strict_via_heir_surname_matching_a_co_owner():
    case = _case(heirs=["FEATHERSTONE ROBERT"])
    board = _board(raw={"gis": {"owner": "FEATHERSTONE ROBERT"}})
    assert match_strength(case, board) == "strict"


def test_surname_match_false_with_no_executor_or_heirs():
    assert surname_match(_case(), _board(raw={"gis": {"owner": "SMITH ANYONE"}})) is False


# ---- surname_match() rebuild, 2026-12-22 (owner directive) ----
# The original bag-of-tokens version (every token of both names dumped into two
# sets and intersected, no position, no minimum count, no entity exclusion)
# produced these three concrete false positives on a hand-read of real VM3 rows.

def test_surname_match_rejects_entity_vs_person_sharing_non_surname_words():
    # 'Thomas-James Construction LLC' ~ 'Thomas James Clark': the old version
    # shared THOMAS and JAMES as bare tokens. An entity forces exact token-set
    # equality, which CONSTRUCTION vs CLARK fails.
    case = _case(executor="Thomas-James Construction LLC")
    board = _board(raw={"gis": {"owner": "Thomas James Clark"}})
    assert surname_match(case, board) is False


def test_surname_match_rejects_estate_trust_sharing_only_the_surname():
    # 'DAVIS REVOCABLE TRUST' ~ 'Betty Ruth Foster Davis': the old version
    # shared DAVIS as a bare token. TRUST makes the case name an entity, so
    # exact token-set equality is required; {DAVIS} != {BETTY,RUTH,FOSTER,DAVIS}.
    case = _case(executor="DAVIS REVOCABLE TRUST")
    board = _board(raw={"gis": {"owner": "Betty Ruth Foster Davis"}})
    assert surname_match(case, board) is False


def test_surname_match_rejects_bare_surname_with_no_given_name_agreement():
    # 'BAKER J D' ~ 'Howard A. Baker, Jr.': the old version shared BAKER as a
    # bare token with no given-name agreement at all -- core_tokens() drops
    # bare initials ('J', 'D', 'A'), so BAKER J D parses with NO given tokens
    # and the rule requires at least one.
    case = _case(executor="BAKER J D")
    board = _board(raw={"gis": {"owner": "Howard A. Baker, Jr."}})
    assert surname_match(case, board) is False


def test_surname_match_common_surname_needs_two_given_tokens_not_one():
    case = _case(executor="SMITH JANE")
    board = _board(raw={"gis": {"owner": "SMITH JOHN AND JANE"}})
    assert surname_match(case, board) is False


def test_surname_match_common_surname_succeeds_with_two_given_tokens():
    case = _case(executor="SMITH JANE MARIE")
    board = _board(raw={"gis": {"owner": "SMITH JANE MARIE"}})
    assert surname_match(case, board) is True


def test_address_match_false_with_no_address_data_at_all():
    # the real, audited shape of all 12,597 staged rows: no address anywhere on the case.
    assert address_match(_case(), _board(street_address="123 Main St")) is False


def test_death_bound_from_case_is_a_filing_bound_never_a_date_of_death():
    assert death_bound_from_case(_case(filing_date="2026-06-01")) == \
        {"kind": "dead_on_or_before", "date": "2026-06-01"}
    assert death_bound_from_case(_case(filing_date=None)) is None
