"""Two owner-mailing bugs found live on Columbus NC parcel 98753 (2026-12-22).

NC OneMap carries a "NEAR <num> <street>" record for a nearby, approximate situs
(blank mailadd, garbage mcity "EVERGREEN NC" + mzip "1") alongside the real exact
"<num> <street>" record for the same house number. _match_attrs's loose check
(house number + street word present) accepted whichever came first in query
order, so the approximate record with a blank mailing address sometimes won over
the exact, complete one. And nothing rejected a mailing string built from only a
garbage city/state/zip with no street line at all ("EVERGREEN NC NC 1").
"""
from __future__ import annotations

import asyncio

from foreclosure_scraper import enrichment_owner_mailing as OM
from foreclosure_scraper.models import Listing, ListingType, PropertyKind
from datetime import datetime
from tests._arcgis_fakes import FakeResponse

NOW = datetime(2026, 12, 22, 12, 0, 0)


def _lead(parcel_id: str | None = None) -> Listing:
    return Listing(source="counties_nc.nc_columbus_tax", source_url="https://example.test/x",
                   listing_type=ListingType.DISTRESSED, property_kind=PropertyKind.SINGLE_FAMILY,
                   state="NC", county="Columbus", parcel_id=parcel_id,
                   street_address="224 BATTEN BURNEY LN", first_seen=NOW, last_seen=NOW)


class SitusScanHttp:
    """Fake httpx client answering only the situs UPPER(siteadd) LIKE scan _match_attrs sends."""

    def __init__(self, rows: list[dict]):
        self.rows = rows

    async def get(self, url, params=None, timeout=None):
        where = (params or {}).get("where", "")
        if "siteadd" not in where.lower():
            return FakeResponse({"features": []})
        key = where.split("LIKE '%")[1].split("%'")[0].lower()
        hits = [r for r in self.rows if key in (r.get("siteadd") or "").lower()]
        return FakeResponse({"features": [{"attributes": r} for r in hits]})


def test_exact_situs_match_preferred_over_near_approximate():
    """The real bug shape: a 'NEAR 224 ...' row comes first, an exact '224 ...' row second."""
    rows = [
        {"ownname": "GREEN DAVID JASON", "mailadd": " ", "munit": "", "mcity": "EVERGREEN NC",
         "mstate": "NC", "mzip": "1", "siteadd": "NEAR 224 BATTEN BURNEY LN",
         "parno": "0294.00-63-2432.000", "altparno": "77529", "cntyname": "Columbus"},
        {"ownname": "BURNEY BEATRICE B", "mailadd": "318 INMAN LAKE RD ", "munit": "",
         "mcity": "WHITEVILLE  NC", "mstate": "NC", "mzip": "28472",
         "siteadd": "224 BATTEN BURNEY LN", "parno": "0294.00-63-2713.000",
         "altparno": "26305", "cntyname": "Columbus"},
    ]
    http = SitusScanHttp(rows)
    li = _lead(parcel_id="98753")
    attrs = asyncio.run(OM._match_attrs(http, li, OM.NC_ONEMAP))
    assert attrs is not None
    assert attrs["ownname"] == "BURNEY BEATRICE B"
    result = OM._build_result(li, OM.NC_ONEMAP, attrs)
    assert result["mailing"] == "318 INMAN LAKE RD WHITEVILLE NC NC 28472"


def test_near_approximate_still_used_when_no_exact_match_exists():
    rows = [
        {"ownname": "GREEN DAVID JASON", "mailadd": "90 SOME ST ", "munit": "", "mcity": "EVERGREEN",
         "mstate": "NC", "mzip": "28401", "siteadd": "NEAR 224 BATTEN BURNEY LN",
         "parno": "0294.00-63-2432.000", "altparno": "77529", "cntyname": "Columbus"},
    ]
    http = SitusScanHttp(rows)
    li = _lead(parcel_id="98753")
    attrs = asyncio.run(OM._match_attrs(http, li, OM.NC_ONEMAP))
    assert attrs is not None and attrs["ownname"] == "GREEN DAVID JASON"


def test_blank_mailadd_with_garbage_city_state_zip_is_rejected_as_mailing():
    """mailadd=' ', mcity='EVERGREEN NC', mzip='1' joins to a string with no street
    number or PO Box -- _build_result must drop it, not publish it as a mailing address."""
    attrs = {"ownname": "GREEN DAVID JASON", "mailadd": " ", "munit": "", "mcity": "EVERGREEN NC",
             "mstate": "NC", "mzip": "1", "siteadd": "NEAR 224 BATTEN BURNEY LN",
             "parno": "0294.00-63-2432.000"}
    li = _lead(parcel_id="98753")
    result = OM._build_result(li, OM.NC_ONEMAP, attrs)
    assert result["mailing"] is None


def test_valid_street_and_po_box_mailing_pass_through():
    assert OM._valid_mailing_street("318 INMAN LAKE RD WHITEVILLE NC 28472")
    assert OM._valid_mailing_street("PO BOX 489 LAKE CITY SC 29560")
    assert OM._valid_mailing_street("P.O. BOX 12 TOWN SC 29000")
    assert not OM._valid_mailing_street("EVERGREEN NC NC 1")
    assert not OM._valid_mailing_street("")
    assert not OM._valid_mailing_street("   ")
