"""fullmer_rank._owner_count() -- defendant=owner_name duplication bug (DPA audit
2026-12-22). A tax-roll secondary source writing defendant=owner_name (now fixed at
the source for 7 files, see rutherford_tax.py/qpaybill_delinquent_roll.py and the 5
from the prior round) made _owner_count()'s old `" ; ".join([owner_name, defendant])`
insert exactly one ';' between two copies of the SAME name, falsely counting it as 2
owners. Measured on a 5,000-row VM3 sample: 4,744/5,000 (94.9%) rows' rank changed
after the defendant-blanking patch, every change exactly -8 (the some_owners bonus
firing on a phantom second owner). This file fixes the root cause in _owner_count()
itself, not just as a side effect of that patch -- a real defendant/owner_name
duplicate from ANY source should never count as two owners.
"""
from __future__ import annotations

from foreclosure_scraper.fullmer_rank import _owner_count
from foreclosure_scraper.models import Listing, ListingType


def _mk(owner_name=None, defendant=None):
    return Listing(
        source="x", source_url="u1", listing_type=ListingType.TAX_LIEN,
        state="NC", county="Gaston", owner_name=owner_name, defendant=defendant,
    )


def test_the_smith_john_case_defendant_equal_to_owner_name_is_one_owner():
    li = _mk(owner_name="SMITH JOHN", defendant="SMITH JOHN")
    assert _owner_count(li) == 1


def test_defendant_equal_to_owner_name_after_case_and_spacing_normalization():
    li = _mk(owner_name="Smith  John", defendant="SMITH JOHN")
    assert _owner_count(li) == 1


def test_defendant_equal_to_owner_name_after_punctuation_normalization():
    li = _mk(owner_name="Smith, John", defendant="SMITH JOHN")
    assert _owner_count(li) == 1


def test_a_genuinely_different_defendant_still_counts_as_a_second_name():
    # a real middle initial difference -- not the same person's name repeated.
    li = _mk(owner_name="SMITH JOHN", defendant="SMITH JOHN C")
    assert _owner_count(li) == 2


def test_real_and_separator_within_one_field_still_counts_both_owners():
    li = _mk(owner_name="SMITH JOHN AND JANE", defendant="SMITH JOHN AND JANE")
    # defendant is a duplicate of owner_name (dropped), but the real "AND" inside
    # owner_name itself must still count its two co-owners.
    assert _owner_count(li) == 2


def test_only_owner_name_present_counts_as_one():
    assert _owner_count(_mk(owner_name="SMITH JOHN")) == 1


def test_only_defendant_present_counts_as_one():
    assert _owner_count(_mk(defendant="SMITH JOHN")) == 1


def test_neither_field_present_counts_as_zero():
    assert _owner_count(_mk()) == 0


def test_et_al_sentinel_still_wins_over_the_duplicate_fix():
    li = _mk(owner_name="SMITH JOHN ET AL", defendant="SMITH JOHN ET AL")
    assert _owner_count(li) == 4
