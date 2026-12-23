"""enrich_property_kind() now stamps raw["property_kind_basis"] with which tier decided the
value: "default_no_evidence" when only the final fallback fired, otherwise the deciding
tier's own counts-dict name (from_description/from_cama_building_type/from_structure/
from_listing_type/from_source). Lets valuation/the dashboard show "priced as a house by
assumption" instead of silently treating a default the same as real evidence."""
from __future__ import annotations

from datetime import datetime

from foreclosure_scraper import enrichment_property_kind as epk
from foreclosure_scraper.models import Listing, ListingType, PropertyKind

ORDINARY_SOURCE = "counties_sc.spartanburg_tax_sale"


def _li(**overrides) -> Listing:
    now = datetime.utcnow()
    base = dict(source=ORDINARY_SOURCE, source_url="https://x/1",
                listing_type=ListingType.DISTRESSED, property_kind=PropertyKind.UNKNOWN,
                state="NC", county="Transylvania", parcel_id=None, latitude=35.1,
                longitude=-82.7, street_address=None, owner_name="Someone",
                living_sqft=None, acreage=None, first_seen=now, last_seen=now, raw={})
    base.update(overrides)
    return Listing(**base)


def test_no_evidence_row_gets_default_no_evidence_basis():
    li = _li()
    epk.enrich_property_kind([li])
    assert li.property_kind == PropertyKind.SINGLE_FAMILY
    assert li.raw["property_kind_basis"] == "default_no_evidence"


def test_non_dwelling_registry_fallback_also_gets_default_no_evidence_basis():
    li = _li(source="counties_generic.state_contamination.nc_dam_safety")
    epk.enrich_property_kind([li])
    assert li.property_kind == PropertyKind.UNKNOWN
    assert li.raw["property_kind_basis"] == "default_no_evidence"


def test_description_tier_gets_from_description_basis():
    li = _li(description="Spacious 3br/2ba condo unit downtown")
    epk.enrich_property_kind([li])
    assert li.property_kind == PropertyKind.CONDO
    assert li.raw["property_kind_basis"] == "from_description"


def test_cama_building_type_tier_gets_from_cama_building_type_basis():
    li = _li(raw={"cama": {"building_type": "TOWNHOUSE"}})
    epk.enrich_property_kind([li])
    assert li.property_kind == PropertyKind.TOWNHOUSE
    assert li.raw["property_kind_basis"] == "from_cama_building_type"


def test_structure_tier_gets_from_structure_basis():
    li = _li(living_sqft=1800)
    epk.enrich_property_kind([li])
    assert li.property_kind == PropertyKind.SINGLE_FAMILY
    assert li.raw["property_kind_basis"] == "from_structure"


def test_listing_type_tier_gets_from_listing_type_basis():
    li = _li(street_address="123 Main St")
    epk.enrich_property_kind([li])
    assert li.property_kind == PropertyKind.SINGLE_FAMILY
    assert li.raw["property_kind_basis"] == "from_listing_type"


def test_source_tier_gets_from_source_basis():
    li = _li(source="national.courtlistener_bankruptcy")
    epk.enrich_property_kind([li])
    assert li.property_kind == PropertyKind.SINGLE_FAMILY
    assert li.raw["property_kind_basis"] == "from_source"
