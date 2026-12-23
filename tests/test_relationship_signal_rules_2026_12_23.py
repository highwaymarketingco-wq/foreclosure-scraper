"""Relationship-signal rules of 2026-12-23 (hand-read tallies: shared note
relationship_signal_hand_read_tallies_2026-12-22.md). Each rule has its own switch in
distress_score so it can be dry-run alone."""
from datetime import date

from foreclosure_scraper import distress_score as dsm
from foreclosure_scraper.distress_score import _score_group
from foreclosure_scraper.models import Listing, ListingType

TODAY = date(2026, 12, 23)


def _row(tag=None, *, parcel="000-00-00-001", address=None, owner="DOE JOHN Q", **raw):
    if tag:
        raw["relationship_signal"] = tag
    return Listing(source="test", source_url="http://x", listing_type=ListingType.DISTRESSED, state="NC",
                   county="Onslow", parcel_id=parcel, street_address=address, owner_name=owner, raw=raw)


def test_a_probate_signal_on_a_row_with_no_parcel_and_no_address_does_not_score():
    tag = {"kind": "probate", "keyword": "ESTATE OF"}
    ds = _score_group([_row(tag, parcel=None)], {}, TODAY)
    assert "probate_deed" not in ds["signals"] and dsm.RELATIONSHIP_HELD_NO_PROPERTY in ds["held_signals"]
    assert "probate_deed" in _score_group([_row(tag)], {}, TODAY)["signals"]                      # a parcel
    assert "probate_deed" in _score_group([_row(tag, parcel=None, address="1 Main St")], {}, TODAY)["signals"]


def test_the_heir_roll_tag_scores_only_with_heir_roll_data_on_the_row():
    tag = {"kind": "probate", "keyword": "heir_estate_owner_of_record"}
    ds = _score_group([_row(tag, owner="CITY OF JACKSONVILLE")], {}, TODAY)
    assert "probate_deed" not in ds["signals"] and dsm.PROBATE_HELD_NO_ROLL_DATA in ds["held_signals"]
    assert "probate_deed" in _score_group([_row(tag, owner="DOE JOHN Q HEIRS")], {}, TODAY)["signals"]
    assert "probate_deed" in _score_group(
        [_row(tag, heir_estate={"owner_of_record": "DOE JOHN Q HEIRS"})], {}, TODAY)["signals"]
