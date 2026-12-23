"""The property_kind cascade's final fallback used to default every zero-evidence row to
SINGLE_FAMILY (or UNKNOWN for the non-dwelling registry sources), even when the GIS/assessor
land_use string on the row already says Vacant/Mobile Home Lot/Commercial Vacant etc. Live
board audit (2026-12-22): 232 zero-tier-evidence rows carry a land_use string that exact-matches
LAND_USE_WHITELIST (219 LAND, 6 MOBILE, 7 COMMERCIAL).

The fix: a new tier, _classify_from_land_use(), runs right before the final fallback and
exact-matches li.land_use (lowercased/trimmed/whitespace-collapsed, no fuzzy/regex matching)
against LAND_USE_WHITELIST. A handful of land_use strings seen on the same audit were
deliberately left unmapped (tax-assessment-method / zoning labels, not "no structure"
statements) and still fall through to the ordinary fallback.
"""
from __future__ import annotations

from datetime import datetime

from foreclosure_scraper import enrichment_property_kind as epk
from foreclosure_scraper.models import Listing, ListingType, PropertyKind

ORDINARY_SOURCE = "counties_sc.spartanburg_tax_sale"


def _zero_evidence_li(land_use: str) -> Listing:
    """A row with no tier 1-4 evidence and no numbered street address (so Tier 3 cannot
    classify it from the listing type either) -- the only way it gets a property_kind at
    all is the land_use tier or, failing that, the final fallback."""
    now = datetime.utcnow()
    return Listing(source=ORDINARY_SOURCE, source_url="https://x/1",
                   listing_type=ListingType.DISTRESSED, property_kind=PropertyKind.UNKNOWN,
                   state="NC", county="Transylvania", parcel_id=None,
                   latitude=35.1, longitude=-82.7, street_address=None, owner_name="Someone",
                   living_sqft=None, acreage=None, land_use=land_use,
                   first_seen=now, last_seen=now, raw={})


def test_land_use_tier_classifies_land():
    li = _zero_evidence_li("Vacant Residential")
    epk.enrich_property_kind([li])
    assert li.property_kind == PropertyKind.LAND
    assert li.raw["property_kind_basis"] == "from_land_use"


def test_land_use_tier_classifies_mobile():
    li = _zero_evidence_li("Mobile Home Lot")
    epk.enrich_property_kind([li])
    assert li.property_kind == PropertyKind.MOBILE
    assert li.raw["property_kind_basis"] == "from_land_use"


def test_land_use_tier_classifies_commercial():
    li = _zero_evidence_li("Commercial Vacant")
    epk.enrich_property_kind([li])
    assert li.property_kind == PropertyKind.COMMERCIAL
    assert li.raw["property_kind_basis"] == "from_land_use"


def test_land_use_tier_is_case_and_whitespace_insensitive():
    li = _zero_evidence_li("  vacant   residential  ")
    epk.enrich_property_kind([li])
    assert li.property_kind == PropertyKind.LAND


def test_unmapped_land_use_string_falls_through_to_fallback():
    """'Farm Use Value' reads as a tax-assessment method, not a "no structure"
    statement -- deliberately left out of LAND_USE_WHITELIST, no fuzzy match attempted."""
    li = _zero_evidence_li("Farm Use Value")
    epk.enrich_property_kind([li])
    assert li.property_kind == PropertyKind.SINGLE_FAMILY
    assert li.raw["property_kind_basis"] == "default_no_evidence"


def test_classify_from_land_use_helper():
    assert epk._classify_from_land_use(_zero_evidence_li("Vacant")) == PropertyKind.LAND
    assert epk._classify_from_land_use(_zero_evidence_li("02 - Mobile Home")) == PropertyKind.MOBILE
    assert epk._classify_from_land_use(_zero_evidence_li("General Commercial - Unimproved")) == PropertyKind.COMMERCIAL
    assert epk._classify_from_land_use(_zero_evidence_li("Farm & Garden Supplies")) is None
    assert epk._classify_from_land_use(_zero_evidence_li(None)) is None
