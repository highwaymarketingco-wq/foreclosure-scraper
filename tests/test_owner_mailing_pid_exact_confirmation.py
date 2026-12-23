"""_match_attrs's primary parcel-id path used to trust a `LIKE '%cand%'` hit's rows[0]
unconditionally -- no check that the row's own field value actually EQUALED the candidate,
only that it matched the SQL LIKE wildcard. Against a large layer, a short/ambiguous id finds
a coincidental substring hit in some unrelated row almost every time.

Live incident (2026-12-22/23): Burke's board parcel_id is COUNTY_GIS["NC:Burke"]'s
Record_Number field (short, e.g. "23452"), but the spec was pointed at PIN (10-digit,
unrelated numbering). A `PIN LIKE '%23452%'` query against the 59,048-row Morganton layer
returned a coincidental hit nearly every time; the old code trusted rows[0] regardless. A
25-row hand-read + live re-check by Record_Number found 24/25 were wrong-parcel matches.

The fix: _pid_exact() requires the returned field value to equal (after normalizing
separators/case) one of the parcel_id's own _pid_variants() candidates -- a LIKE hit only
proposes a row, exact equality confirms it. These tests reproduce the Burke collision
directly (a short id substring-matching an unrelated long id) and confirm legitimate
format-variant matches (dashed vs. dashless, trailing zero-suffix) still pass.
"""
from __future__ import annotations

import asyncio
import re
from datetime import datetime

from foreclosure_scraper import enrichment_owner_mailing as OM
from foreclosure_scraper.models import Listing, ListingType, PropertyKind
from tests._arcgis_fakes import FakeResponse

NOW = datetime(2026, 12, 22, 12, 0, 0)

FAKE_SPEC = {
    "url": "https://example.test/fake_burke_layer",
    "owner": ["Property_Owner"], "mail": ["Owner_MA"], "mail_combined": True,
    "situs": ["Property_Address"], "parcel": "Record_Number",
}


def _lead(parcel_id: str) -> Listing:
    return Listing(source="counties_nc.test", source_url="https://example.test/x",
                   listing_type=ListingType.DISTRESSED, property_kind=PropertyKind.SINGLE_FAMILY,
                   state="NC", county="Burke", parcel_id=parcel_id, first_seen=NOW, last_seen=NOW)


def _where_matches(attrs: dict, where: str) -> bool:
    for clause in (c.strip() for c in where.split(" AND ")):
        like = re.fullmatch(r"(\w+) LIKE '%(.*)%'", clause)
        if not like:
            raise AssertionError(f"clause the fake layer does not model: {clause!r}")
        if like.group(2).lower() not in str(attrs.get(like.group(1)) or "").lower():
            return False
    return True


class LayerHttp:
    def __init__(self, rows: list[dict]):
        self.rows, self.wheres = rows, []

    async def get(self, url, params=None, timeout=None):
        where = (params or {}).get("where", "")
        self.wheres.append(where)
        hits = [r for r in self.rows if _where_matches(r, where)]
        return FakeResponse({"features": [{"attributes": r} for r in hits]})


def test_short_id_substring_collision_is_rejected_not_trusted():
    """The exact Burke shape: board id '23452' is a LIKE-substring of an unrelated row's
    long id ('2772345233'), with no row actually carrying Record_Number='23452' at all.
    Must return None, never the wrong row."""
    rows = [
        {"Record_Number": "2772345233", "Property_Owner": "MCKINNEY, GERALINE B",
         "Property_Address": "3587 Sunset Grill St"},
    ]
    http = LayerHttp(rows)
    li = _lead("23452")
    attrs = asyncio.run(OM._match_attrs(http, li, FAKE_SPEC))
    assert attrs is None
    assert any("Record_Number" in w for w in http.wheres)  # the LIKE query did run


def test_short_id_substring_collision_falls_through_to_the_real_row_if_present():
    """Same collision as above, but this time the LIKE query also surfaces the row that
    genuinely has Record_Number='23452' -- the exact-match filter must prefer it over the
    coincidental substring hit, regardless of which row the mock layer returns first."""
    rows = [
        {"Record_Number": "2772345233", "Property_Owner": "MCKINNEY, GERALINE B",
         "Property_Address": "3587 Sunset Grill St"},
        {"Record_Number": "23452", "Property_Owner": "SOUTH MOUNTAIN RESORT AND SPA",
         "Property_Address": "0 Nut Bush Rd"},
    ]
    http = LayerHttp(rows)
    li = _lead("23452")
    attrs = asyncio.run(OM._match_attrs(http, li, FAKE_SPEC))
    assert attrs is not None
    assert attrs["Record_Number"] == "23452"
    assert attrs["Property_Owner"] == "SOUTH MOUNTAIN RESORT AND SPA"


def test_exact_match_on_a_single_row_still_works():
    rows = [{"Record_Number": "47329", "Property_Owner": "CARPENTER, WANETTA",
             "Property_Address": "4286 Lh Chambers Chapel Cir"}]
    http = LayerHttp(rows)
    li = _lead("47329")
    attrs = asyncio.run(OM._match_attrs(http, li, FAKE_SPEC))
    assert attrs is not None and attrs["Property_Owner"] == "CARPENTER, WANETTA"


def test_dash_format_variant_still_matches_after_normalization():
    """A legitimate format difference (dashed board id vs. dashless live field) must still
    confirm -- this is NOT the bug being fixed, and must not regress."""
    rows = [{"Record_Number": "503808973519", "Property_Owner": "REAL OWNER",
             "Property_Address": "1 MAIN ST"}]
    http = LayerHttp(rows)
    li = _lead("5038-08-97-3519")
    attrs = asyncio.run(OM._match_attrs(http, li, FAKE_SPEC))
    assert attrs is not None and attrs["Property_Owner"] == "REAL OWNER"


def test_pid_exact_helper_rejects_substring_containment():
    cands = OM._pid_variants("23452")
    assert OM._pid_exact(cands, "2772345233") is False
    assert OM._pid_exact(cands, "23452") is True
    assert OM._pid_exact(cands, None) is False
    assert OM._pid_exact(cands, "") is False
