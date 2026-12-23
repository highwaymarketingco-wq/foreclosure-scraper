"""The mailing is the situs written differently: longer, spaced differently, or cut off.

Also: the scorer's heir-roll mailing fallback, and dropping a stale stored flag. All names and
addresses here are invented.
"""
from datetime import date

import pytest

from foreclosure_scraper.absentee_rule import absentee_decision as d
from foreclosure_scraper.distress_score import score_board
from foreclosure_scraper.models import Listing

SAME = [
    ("410 CHAPEL ST", "410 chapel st ext Quillon NC 27320", None, None),
    ("287 OTTER CROSSING", "287 OTTER CROSSING ROAD QUILLON SC 29072", None, None),
    ("2004 AMBER ST", "2004 AMBER ST ST MATTHEWS SC 29135", None, None),
    ("630 VALE-ORMOND RD", "630 VALE ORMOND RD QUILLON NC 27012", None, None),
    ("406 MAPLETREE DR", "406 MAPLE TREE DR QUILLON NC 28144", None, None),
    ("948 TOLLIVER LP", "948 TOLLIVER LOOP QUILLON SC 29569", None, None),
    ("153 HARGROVE CR", "153 HARGROVE CIR QUILLON SC 29135", None, None),
    ("209 BALLARD RD", "209-A BALLARD RD QUILLON SC 29654", None, None),
    ("1360 TOLLIVER AV", "1358-1360 TOLLIVER AVE QUILLON SC 29732", None, None),
    ("477 PEMBERLY MIL", "477 PEMBERLY MILL RD QUILLON SC 29678", None, None),
    ("255 COOPER EST", "255 COOPER ESTATES, QUILLON SC, 29349", "Quillon", "29349"),
    ("353 MISTY HOLLO", "C/O PAT DOE 353 MISTY HOLLOW LN QUILLON SC 29693", None, None),
    ("217 ROCK CRUSHE2582210", "217 ROCK CRUSHER RD QUILLON SC 29691", None, None),
    ("609 HAMPTON ST3023304", "609 S HAMPTON ST QUILLON SC 29693", None, None),
    ("502 ALDERLY ST", "502 N ALDERLY STREET #15928", "Quillon", "28054"),
    ("233 OTTERVIEW LOOP LP", "233 OTTERVIEW LOOP", None, None),
    ("7125 MAPLE RUN CR", "7125 MAPLE RUN CR 28215 QUILLON NC 28215", "Quillon", "28215"),
    ("778 CAMP ST", "778 CAMP ST, QUILLON SC, 29303", "Elsewhere Gardens", "33418"),
]
DIFFERENT = [
    ("477 PEMBERLY MIL", "479 PEMBERLY MILL RD QUILLON SC 29678", None, None),     # house number
    ("477 PEMBERLY MIL", "477 PEMBROOK MILL RD QUILLON SC 29678", None, None),     # street
    ("410 CHAPEL ST", "410 CHAPEL HILL RD QUILLON NC 27320", None, None),
    ("12 OAK", "12 OAKMONT DR QUILLON NC 28150", None, None),                      # too short to be a cut-off
    ("3 MAPLE ST", "1122-3 MAPLE ST QUILLON NC 28073", None, None),
    ("477 PEMBERLY MIL", "477 PEMBERLY MILL RD ATLANTA GA 30301", "Quillon", "29678"),
]


@pytest.mark.parametrize("situs,mailing,city,zip_code", SAME)
def test_the_situs_written_differently_is_not_absentee(situs, mailing, city, zip_code):
    assert d(situs, mailing, city, zip_code, "SC" if " SC" in mailing else "NC") is False


@pytest.mark.parametrize("situs,mailing,city,zip_code", DIFFERENT)
def test_another_house_is_not_made_owner_occupied(situs, mailing, city, zip_code):
    assert d(situs, mailing, city, zip_code) is not False


def _score(owner_mailing, heir=None, street="12 ALDER RD", owner="DOE JANE (HEIRS)"):
    raw = {"owner_mailing": owner_mailing}
    if heir:
        raw["heir_estate"] = heir
    li = Listing(source="counties_nc.nc_heir_estate_parcels", source_url="https://example.test/1",
                 state="NC", county="Burke", listing_type="distressed", street_address=street,
                 city="Quillon", zip_code="28150", owner_name=owner, parcel_id="1234-56-7890", raw=raw)
    score_board([li], today=date(2026, 12, 23))
    return li.raw["distress_stack"]


HEIR = {"owner_of_record": "DOE JANE (HEIRS)", "mailing": "900 BIRCH AVE ATLANTA GA 30301"}
CITY_ONLY = {"mailing": "ATLANTA GA 30301"}


def test_heir_roll_mailing_is_used_when_owner_mailing_has_no_street_line():
    ds = _score(CITY_ONLY, HEIR)
    assert (ds["contactable"], ds["absentee"], ds["out_of_state"]) == (True, True, True)


def test_heir_roll_mailing_of_another_owner_is_not_used():
    ds = _score(CITY_ONLY, {**HEIR, "owner_of_record": "ROE RICHARD (HEIRS)"})
    assert (ds["contactable"], ds["absentee"]) == (False, False)


def test_heir_roll_mailing_at_the_property_is_contactable_not_absentee():
    ds = _score(CITY_ONLY, {**HEIR, "mailing": "12 ALDER RD QUILLON NC 28150"})
    assert (ds["contactable"], ds["absentee"]) == (True, False)


def test_a_stale_stored_flag_is_dropped_when_the_mailing_is_the_situs():
    ds = _score({"mailing": "12 ALDER RD EXT QUILLON NC 28150", "absentee": True})
    assert ds["absentee"] is False and "absentee_unknown" not in ds


def test_a_stored_flag_for_another_address_stands():
    assert _score({"mailing": "900 BIRCH AVE ATLANTA GA 30301", "absentee": True})["absentee"] is True
