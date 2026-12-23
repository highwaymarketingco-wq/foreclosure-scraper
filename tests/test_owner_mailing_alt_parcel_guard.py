"""alt_parcel uniqueness guard in enrichment_owner_mailing._match_attrs (docs/HANDOFF.md item 93).

Spartanburg's CAMA_SOURCES comment says GISParcelNumber "is NOT unique (condos share a
polygon)" -- live-confirmed 2026-12-15: 29 of 1,767 real distinct GISParcelNumber values
collide across >1 MAPNUMBER (up to 15-way). enrichment_cama_condition.py's fallback_pin_field
tolerates that (condition/grade/year is a building-level fact), but owner name and mailing
address are per-UNIT facts -- an ambiguous alt_parcel match must never guess, or it silently
puts the WRONG PERSON'S name/address on a lead. These tests drive the real `_match_attrs`
code path (a fake layer behind httpx, not a monkeypatched function) against two real specs:
NC_ONEMAP (parno/altparno, the ALREADY-LIVE use of alt_parcel -- must not regress) and
SC:Spartanburg (once `alt_parcel: GISParcelNumber` is wired up here).
"""
from __future__ import annotations

import asyncio
import re
from datetime import datetime

from foreclosure_scraper import enrichment_owner_mailing as OM
from foreclosure_scraper.models import Listing, ListingType, PropertyKind
from tests._arcgis_fakes import FakeResponse

NOW = datetime(2026, 12, 15, 12, 0, 0)


def _lead(state: str, county: str, parcel_id: str) -> Listing:
    return Listing(source="counties_generic.arcgis_distress.test", source_url="https://example.test/x",
                   listing_type=ListingType.DISTRESSED, property_kind=PropertyKind.SINGLE_FAMILY,
                   state=state, county=county, parcel_id=parcel_id, first_seen=NOW, last_seen=NOW)


def _where_matches(attrs: dict, where: str) -> bool:
    """The clause shapes _match_attrs sends here: `f LIKE '%v%'` and the
    county_field equality `UPPER(f)='V'`, joined by AND."""
    for clause in (c.strip() for c in where.split(" AND ")):
        like = re.fullmatch(r"(\w+) LIKE '%(.*)%'", clause)
        eq = re.fullmatch(r"(\w+)=(\d+)", clause)                       # CardNumber=1
        ueq = re.fullmatch(r"UPPER\((\w+)\)='([^']*)'", clause)         # county_field
        if like:
            if like.group(2).lower() not in str(attrs.get(like.group(1)) or "").lower():
                return False
        elif eq:
            if str(attrs.get(eq.group(1))) != eq.group(2):
                return False
        elif ueq:
            if str(attrs.get(ueq.group(1)) or "").upper() != ueq.group(2):
                return False
        else:
            raise AssertionError(f"clause the fake layer does not model: {clause!r}")
    return True


class LayerHttp:
    """Fake httpx client: ``rows`` behind any URL, recording every WHERE sent."""

    def __init__(self, rows: list[dict]):
        self.rows, self.wheres = rows, []

    async def get(self, url, params=None, timeout=None):
        where = (params or {}).get("where", "")
        self.wheres.append(where)
        hits = [r for r in self.rows if _where_matches(r, where)]
        return FakeResponse({"features": [{"attributes": r} for r in hits]})


# --------------------------------------------------------------------- NC OneMap (live today)

NC_ONEMAP = OM.NC_ONEMAP


def test_altparno_match_is_unaffected_when_unique():
    """The guard must not regress NC OneMap's existing, live parno/altparno use."""
    rows = [
        {"parno": "3222-93-0565.000", "altparno": "R01000-005-026-016",
         "ownname": "SMITH JOHN", "cntyname": "NEW HANOVER"},
        {"parno": "9999-00-0000.000", "altparno": "R01000-999-999-999",
         "ownname": "OTHER OWNER", "cntyname": "NEW HANOVER"},
    ]
    http = LayerHttp(rows)
    li = _lead("NC", "New Hanover", "R01000-005-026-016")
    attrs = asyncio.run(OM._match_attrs(http, li, NC_ONEMAP))
    assert attrs is not None and attrs["parno"] == "3222-93-0565.000"
    assert attrs["ownname"] == "SMITH JOHN"


def test_altparno_match_skipped_when_ambiguous():
    """A synthetic altparno collision (two distinct parno rows) must be skipped, not guessed."""
    rows = [
        {"parno": "AAA-111", "altparno": "SHARED-ALT", "ownname": "OWNER A", "cntyname": "NEW HANOVER"},
        {"parno": "BBB-222", "altparno": "SHARED-ALT", "ownname": "OWNER B", "cntyname": "NEW HANOVER"},
    ]
    http = LayerHttp(rows)
    li = _lead("NC", "New Hanover", "SHARED-ALT")
    attrs = asyncio.run(OM._match_attrs(http, li, NC_ONEMAP))
    assert attrs is None  # no situs in this lead/fixture to fall back to -- correctly empty, not a guess
    # confirm the altparno query actually ran (and returned 2 rows the guard then rejected)
    assert any("altparno" in w for w in http.wheres)


# --------------------------------------------------------------------- Spartanburg (new, this fix)

SPARTANBURG = OM.COUNTY_GIS["SC:Spartanburg"]


def test_spartanburg_has_gisparcelnumber_alt_parcel():
    assert SPARTANBURG["alt_parcel"] == "GISParcelNumber"
    assert SPARTANBURG["parcel"] == "MAPNUMBER"
    assert SPARTANBURG["where_suffix"] == "CardNumber=1"


def test_spartanburg_gisparcelnumber_fallback_matches_when_unique():
    rows = [
        {"MAPNUMBER": "6-19-00-109.00", "GISParcelNumber": "6193-20-2641.17", "CardNumber": 1,
         "OwnerName": "REAL OWNER", "TaxpayerName": "REAL OWNER",
         "StreetAddress": "1 MAIN ST", "City": "SPARTANBURG", "State": "SC", "Zip": "29301"},
        # a CardNumber=0 land-placeholder sharing the same parcel -- where_suffix must
        # still exclude this even on the alt-field query, same as the primary field.
        {"MAPNUMBER": "6-19-00-109.00", "GISParcelNumber": "6193-20-2641.17", "CardNumber": 0,
         "OwnerName": "", "TaxpayerName": ""},
    ]
    http = LayerHttp(rows)
    li = _lead("SC", "Spartanburg", "6193-20-2641.17")
    attrs = asyncio.run(OM._match_attrs(http, li, SPARTANBURG))
    assert attrs is not None and attrs["MAPNUMBER"] == "6-19-00-109.00"
    assert attrs["OwnerName"] == "REAL OWNER"


def test_spartanburg_gisparcelnumber_fallback_skipped_when_ambiguous():
    """The real shape found live: one GISParcelNumber, several distinct MAPNUMBER sub-lots."""
    rows = [
        {"MAPNUMBER": "6-19-00-019.44", "GISParcelNumber": "6193-20-2641.17", "CardNumber": 1,
         "OwnerName": "OWNER ONE", "TaxpayerName": "OWNER ONE"},
        {"MAPNUMBER": "6-19-00-019.40", "GISParcelNumber": "6193-20-2641.17", "CardNumber": 1,
         "OwnerName": "OWNER TWO", "TaxpayerName": "OWNER TWO"},
    ]
    http = LayerHttp(rows)
    li = _lead("SC", "Spartanburg", "6193-20-2641.17")
    attrs = asyncio.run(OM._match_attrs(http, li, SPARTANBURG))
    assert attrs is None  # ambiguous -- must not stamp either owner's name/address
    assert any("GISParcelNumber" in w for w in http.wheres)


def test_spartanburg_gisparcelnumber_substring_hit_is_not_trusted_without_exact_match():
    """2026-12-23 sweep (same root cause as the Burke primary-field bug, 2026-12-22/23):
    the alt-field path's `distinct_primary` check only verified that the rows the LIKE
    query returned agreed WITH EACH OTHER -- it never confirmed that GISParcelNumber
    itself actually EQUALS the candidate rather than merely containing it. A single
    row whose alt field contains the candidate as a substring "agrees" with itself
    trivially (one row, one distinct primary value) and would have been wrongly
    accepted. Must now be rejected the same way the primary field already is."""
    rows = [
        # GISParcelNumber "9999-6193-20-2641.17" CONTAINS the candidate "6193-20-2641.17"
        # as a substring but is not equal to it -- a coincidental LIKE hit, not the real parcel.
        {"MAPNUMBER": "6-19-00-109.00", "GISParcelNumber": "9999-6193-20-2641.17", "CardNumber": 1,
         "OwnerName": "WRONG OWNER", "TaxpayerName": "WRONG OWNER"},
    ]
    http = LayerHttp(rows)
    li = _lead("SC", "Spartanburg", "6193-20-2641.17")
    attrs = asyncio.run(OM._match_attrs(http, li, SPARTANBURG))
    assert attrs is None  # rejected -- no situs in this fixture to fall back to either
    assert any("GISParcelNumber" in w for w in http.wheres)  # confirm the alt-field query did run


def test_spartanburg_primary_mapnumber_match_is_unaffected():
    """A lead whose parcel_id is already the correct MAPNUMBER never even reaches the
    alt-field path, and behaves exactly as before this fix."""
    rows = [
        {"MAPNUMBER": "7-09-01-023.00", "GISParcelNumber": "9999-99-9999.99", "CardNumber": 1,
         "OwnerName": "PRIMARY MATCH", "TaxpayerName": "PRIMARY MATCH"},
    ]
    http = LayerHttp(rows)
    li = _lead("SC", "Spartanburg", "7-09-01-023.00")
    attrs = asyncio.run(OM._match_attrs(http, li, SPARTANBURG))
    assert attrs is not None and attrs["OwnerName"] == "PRIMARY MATCH"
    assert http.wheres == ["MAPNUMBER LIKE '%7-09-01-023.00%' AND CardNumber=1"]
