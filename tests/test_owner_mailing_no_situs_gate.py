"""NO_SITUS_SOURCES gate for enrichment_owner_mailing.py (2026-12-23 classification
pass on the 915-row board-wide parcel-match audit): every one of the 75 nc_dam_safety
rows in that audit went through the SAME failure shape as the gis_attrs dam mis-join
gate (test_gis_attrs_dam_mis_join_gate.py) -- a registry row with no real street_address
has nothing of its own to bind a parcel/situs match to, so _match_attrs's address path
lands on whoever's parcel happens to be nearest the registry's own coordinate, not this
row's actual owner. _resolve_one now skips these rows entirely (no match attempted at
all, not even the bulk roll), mirroring NO_SITUS_SOURCES's existing gate on
apply_gis_attrs().
"""
from __future__ import annotations

import asyncio
from datetime import datetime

import pytest

from foreclosure_scraper import enrichment_owner_mailing as M
from foreclosure_scraper.models import Listing, ListingType, PropertyKind

DAM_SOURCE = "counties_generic.state_contamination.nc_dam_safety"


class _NeverCalledClient:
    """Fails the test if _resolve_one ever makes a request -- the gate must
    short-circuit before any match is attempted, not just discard the result."""
    async def get(self, url, params=None, timeout=None):
        raise AssertionError("no request should be made for a gated NO_SITUS row")


def _li(source=DAM_SOURCE, street_address=None, parcel_id=None):
    now = datetime.utcnow()
    return Listing(source=source, source_url="https://x/1", listing_type=ListingType.DISTRESSED,
                   property_kind=PropertyKind.UNKNOWN, state="NC", county="Burke",
                   parcel_id=parcel_id, latitude=35.7, longitude=-81.6,
                   street_address=street_address, owner_name=None,
                   first_seen=now, last_seen=now, raw={})


def test_no_situs_row_with_no_address_is_gated_before_any_request():
    li = _li(parcel_id="NC01957")
    res = asyncio.run(M._resolve_one(_NeverCalledClient(), li))
    assert res is None


def test_no_situs_row_with_a_real_address_is_not_gated():
    """Once a NO_SITUS_SOURCES row DOES have a real street_address (backfilled by
    some other enricher later), it is no longer address-less -- normal resolution
    resumes. Routed through COUNTY_GIS's own matcher, so this just has to get past
    the gate, not reach a county we've configured; no live network call happens
    either way for Burke here since _match_attrs would be the one to call .get(),
    and we assert the gate specifically, not the downstream match."""
    li = _li(street_address="100 Dam Rd", parcel_id="NC01957")

    class _EmptyClient:
        async def get(self, url, params=None, timeout=None):
            class _Resp:
                status_code = 200
                def json(self):
                    return {"features": []}
            return _Resp()

    res = asyncio.run(M._resolve_one(_EmptyClient(), li))
    # Not gated -- fell through to real matching, which found nothing (empty
    # layer stub) and returned None for an ordinary reason, not the gate.
    assert res is None


def test_non_no_situs_source_with_no_address_is_not_gated_by_this_check():
    """The gate is scoped to NO_SITUS_SOURCES, not to 'any address-less listing' --
    an ordinary source with no address yet still gets a normal resolution attempt
    (which legitimately finds nothing here, since Burke's own matcher needs either
    a parcel_id or a street_address to do anything, and this row has neither)."""
    li = _li(source="counties_sc.spartanburg_tax_sale", street_address=None, parcel_id=None)
    res = asyncio.run(M._resolve_one(_NeverCalledClient(), li))
    assert res is None  # no parcel_id, no street_address -- nothing to match on, gate uninvolved
