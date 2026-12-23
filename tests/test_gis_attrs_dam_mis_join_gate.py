"""Dam mis-join gate (2026-12-22 DPA audit): nc_dam_safety never gets a situs at scrape
time (state_contamination.py sets no situs field for it, unlike nc_ust_incidents/
nc_land_use_restrictions/nc_inactive_hazardous, which all configure one) -- its location
comes only from the dam's own LATITUDE/LONGITUDE. apply_gis_attrs()'s point-in-polygon
query then returns whatever real parcel sits at that coordinate (the dam's own point is the
embankment, not the registered owner's residence), and stamped that parcel's owner/sqft/
acreage/year_built/value onto the dam row. Live-confirmed: 198 of 7,629 nc_dam_safety rows
show zero name-token overlap between the registry's own raw.Owner and the board's
owner_name; 88 of those also carry structure data.

The fix: NO_SITUS_SOURCES (derived from state_contamination.REGISTRIES, not hand-maintained)
gates apply_gis_attrs() so a listing from one of these sources, with no real street_address
either, never gets owner_name/living_sqft/acreage/year_built/market_value/assessed_value (nor
the street_address backfill itself -- see the comment on no_situs_gate in
enrichment_gis_attrs.py for why that one is gated too) from a point-only match. The matched
feature's own parcel id is still kept, but only under raw['point_parcel_candidate'], never as
li.parcel_id (apply_gis_attrs never writes li.parcel_id in the first place -- that is a
different module's job).
"""
from __future__ import annotations

from datetime import datetime

from foreclosure_scraper import enrichment_gis_attrs as g
from foreclosure_scraper.models import Listing, ListingType, PropertyKind

DAM_SOURCE = "counties_generic.state_contamination.nc_dam_safety"

#: A plausible point-join match for a parcel that is NOT the dam's own -- a stranger's
#: owner/structure/value sitting at the dam's embankment coordinate.
_NEIGHBOR_ATTRS = {
    "OwnerAll": "John Q Stranger",
    "Heated_Sqf": 1800,
    "ACREAGE": 2.5,
    "YearBuilt": 1995,
    "TotalMarket": 250000,
    "Total_Assessed_Value": 200000,
    "PIN": "1234-56-7890",
    "ADDRESS": "456 Neighbor Ln",
}


def _li(source=DAM_SOURCE, street_address=None, owner_name=None, raw=None):
    now = datetime.utcnow()
    return Listing(source=source, source_url="https://x/1", listing_type=ListingType.DISTRESSED,
                   property_kind=PropertyKind.UNKNOWN, state="NC", county="Transylvania",
                   parcel_id=None, latitude=35.1, longitude=-82.7,
                   street_address=street_address, owner_name=owner_name,
                   first_seen=now, last_seen=now, raw=raw if raw is not None else {})


def test_nc_dam_safety_is_the_only_no_situs_registry_source():
    """NO_SITUS_SOURCES is derived from REGISTRIES, not hand-maintained -- pin this down so a
    future registry that configures situs (or fails to) is caught by this test, not silently
    mis-gated."""
    assert g.NO_SITUS_SOURCES == {DAM_SOURCE}


def test_dam_row_with_no_address_is_gated_from_the_point_join():
    li = _li(owner_name="Transylvania County Dam Authority")  # the registry's OWN owner
    flags = g.apply_gis_attrs(li, dict(_NEIGHBOR_ATTRS))

    # None of the gated fields moved...
    assert li.owner_name == "Transylvania County Dam Authority"
    assert li.living_sqft is None
    assert li.acreage is None
    assert li.year_built is None
    assert li.market_value is None
    assert li.assessed_value is None
    assert li.street_address is None
    assert flags == {k: 0 for k in flags}

    # ...but the point-matched parcel id is still kept, off to the side.
    assert li.raw["point_parcel_candidate"] == "1234-56-7890"


def test_dam_row_with_a_real_address_is_not_gated():
    """Once a dam row DOES have a real street_address (e.g. backfilled by some other
    enricher later), the point join is no longer the row's only evidence -- normal
    missing-only behavior resumes."""
    li = _li(street_address="100 Dam Rd", owner_name="Transylvania County Dam Authority")
    flags = g.apply_gis_attrs(li, dict(_NEIGHBOR_ATTRS))

    assert li.living_sqft == 1800
    assert li.acreage == 2.5
    assert li.year_built == 1995
    assert li.market_value == 250000
    assert flags["living_sqft"] == 1
    assert flags["acreage"] == 1
    assert flags["year_built"] == 1
    assert flags["market_value"] == 1
    # owner_name is a REFRESH, not a blank-fill (owner_freshness-gated) -- not asserted here.
    assert "point_parcel_candidate" not in (li.raw or {})


def test_non_dam_source_with_no_address_is_not_gated():
    """The gate is scoped to NO_SITUS_SOURCES, not to 'any address-less listing' -- an
    ordinary tax-sale lead with no address yet still gets the normal missing-only fill this
    module existed to provide."""
    li = _li(source="counties_sc.spartanburg_tax_sale", street_address=None, owner_name=None)
    flags = g.apply_gis_attrs(li, dict(_NEIGHBOR_ATTRS))

    assert li.owner_name == "John Q Stranger"
    assert li.living_sqft == 1800
    assert li.acreage == 2.5
    assert li.year_built == 1995
    assert li.market_value == 250000
    assert li.assessed_value == 200000
    assert li.street_address == "456 Neighbor Ln"
    assert flags["owner_name"] == 1
    assert flags["living_sqft"] == 1
    assert flags["street_address"] == 1
    assert "point_parcel_candidate" not in (li.raw or {})


def test_dam_row_gate_leaves_land_use_untouched_by_this_change():
    """land_use was not in the DPA audit's named field list (owner_name/living_sqft/acreage/
    year_built/market_value/assessed_value) -- confirm this change did not accidentally widen
    to it."""
    li = _li()
    attrs = dict(_NEIGHBOR_ATTRS)
    attrs["LandUse"] = "Residential"
    flags = g.apply_gis_attrs(li, attrs)
    assert li.land_use == "Residential"
    assert flags["land_use"] == 1
