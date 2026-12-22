"""A parcel identifier with no digit is not a parcel identifier.

Trusting one as a merge key silently deletes properties. Measured on the live
board 2026-09-09: a PIN regex that matched the letters "pin" inside ordinary
words produced parcel_id 'ehurst' from "Pinehurst" and 'number' from
"PIN number:". Because both `Listing.dedupe_key()` and `dedupe._strong_sigs()`
keyed on the value without checking it, 122 distinct Pinehurst properties
collapsed into ONE row -- plus 'eville' (130), 'number' (247), 1,913 rows in
total -- and nothing in any log said so.

The guard lives at the point of HARM rather than in any one scraper, so it holds
for every source, present and future. A row with a rejected parcel still merges
on its address signatures: genuine duplicates are unaffected, it just can no
longer fuse strangers.
"""
from __future__ import annotations

import pytest

from foreclosure_scraper.dedupe import _strong_sigs, dedupe
from foreclosure_scraper.models import Listing, _normalize_parcel


@pytest.mark.parametrize("bogus", ["ehurst", "eville", "nacle", "ewood", "number",
                                   "ID", "id", "lot", "pin", "tail", "ecrest"])
def test_digitless_values_are_rejected(bogus):
    assert _normalize_parcel(bogus) == ""


@pytest.mark.parametrize("real,expected", [
    ("1234-56-7890", "1234567890"),
    ("9678774126", "9678774126"),
    ("R01700-001-001-000", "r01700001001"),
    ("964581393600000", "9645813936"),      # zero-padded GIS form collapses to the base PIN
    ("44", "44"),                           # short but genuine: parcel:NC:onslow:44 is a real 1-property key
])
def test_real_parcels_still_normalize(real, expected):
    assert _normalize_parcel(real) == expected


@pytest.mark.parametrize("all_zero", ["0", "00", "000", "0000000000", "00000000000"])
def test_all_zero_values_are_rejected(all_zero):
    """A parcel value that is NOTHING BUT the digit '0' is a placeholder sentinel, not
    a real identifier -- same class of defect as the digitless case above, just one
    that happens to contain a digit so it slips past that check. Measured 2026-12-15:
    Spartanburg SC's own pipeline stamps raw parcel_id="0" on every property it has no
    real parcel for; 853 real, distinct properties (842 distinct street addresses)
    were colliding on one key, parcel:SC:spartanburg:0, before this. "00000000000"
    (11 chars) exercises ordering against the zero-pad-strip rule below it: that rule
    must not run first and leave a shortened-but-still-nonempty "0000000000" behind.
    """
    assert _normalize_parcel(all_zero) == ""


def _pinehurst(addr: str, pid: str) -> Listing:
    return Listing(source="liensnc", source_url="http://x", street_address=addr,
                   city="Pinehurst", county="Moore", state="NC", parcel_id=pid)


# The real addresses that shared pid='ehurst' on the board.
_REAL_ADDRESSES = [
    "80 Carolina Vista", "40 Horse Creek Run", "2145 Midland Rd", "11 BEDFORD CIR",
    "1032 Forest Creek", "7 Kilbride Dr", "225 Everette Rd", "15 Pine Vista Dr",
]


def test_bogus_parcel_no_longer_fuses_distinct_properties():
    rows = [_pinehurst(a, "ehurst") for a in _REAL_ADDRESSES]
    assert len(dedupe(rows)) == len(_REAL_ADDRESSES)


def test_bogus_parcel_emits_no_merge_signature():
    assert _strong_sigs(_pinehurst("80 Carolina Vista", "ehurst")) == set()


def test_genuine_duplicates_of_one_property_still_merge():
    rows = [
        Listing(source=f"src{i}", source_url="http://x", street_address="80 Carolina Vista",
                city="Pinehurst", county="Moore", state="NC", parcel_id="20240001")
        for i in range(6)
    ]
    assert len(dedupe(rows)) == 1


# A sample of the real addresses that shared raw parcel_id="0" on the Spartanburg
# SC board (833 more besides these were affected; these are representative, not exhaustive).
_SPARTANBURG_ZERO_ADDRESSES = [
    "433 CRIPPS PINK PLACE", "145 NORTHWILD DR", "906 SAINT ELMOS CT",
    "625 MOSQUE LN", "209 BIRD MOUTAIN RD", "661 IVYWOOD PLACE",
    "144 BROADLEIGH CT", "205 EAST LONGFIELD LN", "202 LITTLE MAN DR",
    "4940 PARRIS BRIDGE RD",
]


def _spartanburg_zero(addr: str) -> Listing:
    return Listing(source="counties_sc.spartanburg", source_url="http://x", street_address=addr,
                   county="Spartanburg", state="SC", parcel_id="0")


def test_zero_parcel_no_longer_fuses_distinct_properties():
    rows = [_spartanburg_zero(a) for a in _SPARTANBURG_ZERO_ADDRESSES]
    assert len(dedupe(rows)) == len(_SPARTANBURG_ZERO_ADDRESSES)


def test_zero_parcel_emits_no_parcel_merge_signature():
    """_strong_sigs() has its own, separate parcel-validity check (dedupe.py's inline
    `len(pn) >= 4` guard, not models._normalize_parcel()) that already excludes a
    1-char value like "0" from its ("p", ...) signature -- true whether or not the
    models.py fix above exists. This pins that pre-existing, independent protection
    rather than claiming credit for it. The row still correctly emits an address-based
    ("s", ...) signature, which is wanted: two rows sharing this exact street address
    SHOULD still be able to merge on it."""
    sigs = _strong_sigs(_spartanburg_zero("433 CRIPPS PINK PLACE"))
    assert not any(sig[0] == "p" for sig in sigs)
    assert sigs == {("s", "433 cripps pink pl", "spartanburg", "SC")}


def test_zero_parcel_falls_through_to_address_dedupe_key():
    li = _spartanburg_zero("625 MOSQUE LN")
    assert li.dedupe_key() == "addr:625 mosque ln|SC:spartanburg"


def test_county_spelling_variants_of_one_property_still_merge():
    """The board carries McDowell/Mcdowell and 'Wake'/'Wake County' variants for the same
    parcel. Those SHOULD collapse -- the guard must not block them."""
    def pair(c1, c2):
        return [Listing(source="counties_nc.rutherford_tax", source_url="http://x",
                        street_address="135 GRACE ST", city="Marion", county=c1, state="NC",
                        parcel_id="1201147"),
                Listing(source="counties_generic.liensnc", source_url="http://x",
                        street_address="135 GRACE ST", city="Marion", county=c2, state="NC",
                        parcel_id="1201147")]
    assert len(dedupe(pair("McDowell", "Mcdowell"))) == 1
    assert len(dedupe(pair("McDowell", "McDowell County"))) == 1


def test_a_city_written_as_the_county_no_longer_merges_on_the_parcel_number():
    """'Rutherford' / 'Rutherfordton' used to collapse through the STATE-wide parcel signature.
    That signature fused strangers across counties (731 of 731 Columbus parcels replayed on
    2026-12-22) and is now county-scoped; a city name is not the county, so this pair stays two
    rows. A prefix scan of the 2026-12-22 board finds no such pair."""
    rows = [
        Listing(source="counties_nc.rutherford_tax", source_url="http://x",
                street_address="135 GRACE ST", city="Rutherfordton",
                county="Rutherford", state="NC", parcel_id="1201147"),
        Listing(source="counties_generic.liensnc", source_url="http://x",
                street_address="135 GRACE ST", city="Rutherfordton",
                county="Rutherfordton", state="NC", parcel_id="1201147"),
    ]
    assert len(dedupe(rows)) == 2
