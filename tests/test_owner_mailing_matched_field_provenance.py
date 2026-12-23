"""_build_result's "parcel_id" key always reports spec["parcel"]'s own value, regardless
of whether the match actually resolved via the primary field, an alt_parcel field, or a
situs fallback (by design: it is a provenance field meant to be stable per spec, not a
promise that it equals li.parcel_id). That design choice makes a stored owner_mailing row
look like a "wrong parcel" to anything auditing board state after the fact whenever the
alt-field or situs path was the one that actually matched -- exactly what produced the
~29,485 apparent Spartanburg/NC-OneMap "mismatches" in the 2026-12-23 board-wide audit,
all of which were live-confirmed (37/40 sampled) to be genuinely correct alt-field matches.

These tests prove the fix: _match_attrs now stamps which field resolved the match (and the
value matched on) via _stamp_match(), and _build_result surfaces it as "matched_field" /
"matched_field_value" -- so a future audit can tell a genuine alt-field/situs match from a
real wrong-parcel hit without re-deriving it from reading this module's code.
"""
from __future__ import annotations

import asyncio
import re
from datetime import datetime

from foreclosure_scraper import enrichment_owner_mailing as OM
from foreclosure_scraper.models import Listing, ListingType, PropertyKind
from tests._arcgis_fakes import FakeResponse

NOW = datetime(2026, 12, 23, 12, 0, 0)


def _lead(state: str, county: str, parcel_id: str) -> Listing:
    return Listing(source="counties_generic.arcgis_distress.test", source_url="https://example.test/x",
                   listing_type=ListingType.DISTRESSED, property_kind=PropertyKind.SINGLE_FAMILY,
                   state=state, county=county, parcel_id=parcel_id, first_seen=NOW, last_seen=NOW)


def _where_matches(attrs: dict, where: str) -> bool:
    for clause in (c.strip() for c in where.split(" AND ")):
        like = re.fullmatch(r"(\w+) LIKE '%(.*)%'", clause)
        ulike = re.fullmatch(r"UPPER\((\w+)\) LIKE '%(.*)%'", clause)
        eq = re.fullmatch(r"(\w+)=(\d+)", clause)
        ueq = re.fullmatch(r"UPPER\((\w+)\)='([^']*)'", clause)
        if like:
            if like.group(2).lower() not in str(attrs.get(like.group(1)) or "").lower():
                return False
        elif ulike:
            if ulike.group(2).upper() not in str(attrs.get(ulike.group(1)) or "").upper():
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
    def __init__(self, rows: list[dict]):
        self.rows, self.wheres = rows, []

    async def get(self, url, params=None, timeout=None):
        where = (params or {}).get("where", "")
        self.wheres.append(where)
        hits = [r for r in self.rows if _where_matches(r, where)]
        return FakeResponse({"features": [{"attributes": r} for r in hits]})


SPARTANBURG = OM.COUNTY_GIS["SC:Spartanburg"]
NC_ONEMAP = OM.NC_ONEMAP


def test_primary_field_match_records_its_own_field_and_value():
    rows = [{"MAPNUMBER": "5-27-00-033.00", "GISParcelNumber": "6182-40-9659.57", "CardNumber": 1,
             "OwnerName": "NEUSE RAYMOND EDWIN &", "TaxpayerName": "NEUSE DEBORAH H",
             "PropertyLocation": "1268 NAZARETH CHURCH RD SPARTANBURG"}]
    http = LayerHttp(rows)
    li = _lead("SC", "Spartanburg", "5-27-00-033.00")
    attrs = asyncio.run(OM._match_attrs(http, li, SPARTANBURG))
    assert attrs is not None
    res = OM._build_result(li, SPARTANBURG, attrs)
    assert res["parcel_id"] == "5-27-00-033.00"
    assert res["matched_field"] == "MAPNUMBER"
    assert res["matched_field_value"] == "5-27-00-033.00"


def test_alt_field_match_records_the_alt_field_not_the_primary_one():
    """The exact Spartanburg shape from the audit: li.parcel_id is the GISParcelNumber
    form, the match resolves via the alt field, parcel_id in the result is still
    MAPNUMBER's value (unchanged, by design) -- but matched_field/matched_field_value now
    say GISParcelNumber matched, which is what makes this NOT look like a wrong parcel."""
    rows = [{"MAPNUMBER": "5-27-00-033.00", "GISParcelNumber": "6182-40-9659.57", "CardNumber": 1,
             "OwnerName": "NEUSE RAYMOND EDWIN &", "TaxpayerName": "NEUSE DEBORAH H",
             "PropertyLocation": "1268 NAZARETH CHURCH RD SPARTANBURG"}]
    http = LayerHttp(rows)
    li = _lead("SC", "Spartanburg", "6182-40-9659.57")
    attrs = asyncio.run(OM._match_attrs(http, li, SPARTANBURG))
    assert attrs is not None
    res = OM._build_result(li, SPARTANBURG, attrs)
    assert res["parcel_id"] == "5-27-00-033.00"  # unchanged: still the primary field's value
    assert res["matched_field"] == "GISParcelNumber"
    assert res["matched_field_value"] == "6182-40-9659.57"  # equals li.parcel_id: proves it's not a wrong-parcel hit


def test_situs_fallback_match_records_situs_as_the_matched_field():
    li = Listing(source="counties_generic.arcgis_distress.test", source_url="https://example.test/x",
                 listing_type=ListingType.DISTRESSED, property_kind=PropertyKind.SINGLE_FAMILY,
                 state="SC", county="Spartanburg", street_address="123 Main St",
                 first_seen=NOW, last_seen=NOW)  # no parcel_id -- forces the situs path
    rows = [{"MAPNUMBER": "1-01-00-001.00", "StreetName": "MAIN ST",
             "PropertyLocation": "123 MAIN ST SPARTANBURG", "OwnerName": "DOE JANE", "CardNumber": 1}]
    http = LayerHttp(rows)
    attrs = asyncio.run(OM._match_attrs(http, li, SPARTANBURG))
    assert attrs is not None
    res = OM._build_result(li, SPARTANBURG, attrs)
    assert res["matched_field"] == "situs"
    assert res["matched_field_value"] == "123 MAIN ST SPARTANBURG"


def test_altparno_match_records_altparno_not_parno():
    rows = [{"parno": "3222-93-0565.000", "altparno": "R01000-005-026-016",
             "ownname": "SMITH JOHN", "cntyname": "NEW HANOVER"}]
    http = LayerHttp(rows)
    li = _lead("NC", "New Hanover", "R01000-005-026-016")
    attrs = asyncio.run(OM._match_attrs(http, li, NC_ONEMAP))
    assert attrs is not None
    res = OM._build_result(li, NC_ONEMAP, attrs)
    assert res["parcel_id"] == "3222-93-0565.000"
    assert res["matched_field"] == "altparno"
    assert res["matched_field_value"] == "R01000-005-026-016"
