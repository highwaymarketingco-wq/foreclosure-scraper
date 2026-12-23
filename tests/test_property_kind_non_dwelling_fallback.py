"""The property_kind cascade's "Absolute final fallback: SFR" (enrich_property_kind(),
bottom of the per-listing loop) used to default EVERY row with zero tier evidence to
SINGLE_FAMILY, including state/county registry entries that are not a residence at all
(nc_dam_safety/nc_ust_incidents/sc_ust_registry: a dam, a tank incident, a contamination
site). Live board audit (2026-12-22): 382 nc_ust_incidents/sc_ust_registry rows were
single_family with zero tier evidence, purely from this unconditional fallback.

The fix: NON_DWELLING_REGISTRY_SOURCES (a list separate from _classify_from_source()'s own
allowlist -- reusing that one would be vacuous, see the comment on it) names sources for
which the fallback defaults to UNKNOWN instead, since nothing about belonging to one of
these registries implies a dwelling exists at that point.
"""
from __future__ import annotations

from datetime import datetime

from foreclosure_scraper import enrichment_property_kind as epk
from foreclosure_scraper.models import Listing, ListingType, PropertyKind

DAM_SOURCE = "counties_generic.state_contamination.nc_dam_safety"
UST_SOURCE = "counties_generic.state_contamination.nc_ust_incidents"
SC_UST_SOURCE = "counties_sc.sc_ust_registry"
ORDINARY_SOURCE = "counties_sc.spartanburg_tax_sale"


def _zero_evidence_li(source: str) -> Listing:
    """A row with no tier 1-4 evidence: no description keywords, no CAMA building_type, no
    structure data, no numbered street address, not a TAX_SALE -- the only way it gets a
    property_kind at all is the final fallback."""
    now = datetime.utcnow()
    return Listing(source=source, source_url="https://x/1", listing_type=ListingType.DISTRESSED,
                   property_kind=PropertyKind.UNKNOWN, state="NC", county="Transylvania",
                   parcel_id=None, latitude=35.1, longitude=-82.7,
                   street_address=None, owner_name="Someone", living_sqft=None, acreage=None,
                   first_seen=now, last_seen=now, raw={})


def test_non_dwelling_registry_source_with_no_evidence_falls_to_unknown():
    for source in (DAM_SOURCE, UST_SOURCE, SC_UST_SOURCE):
        li = _zero_evidence_li(source)
        epk.enrich_property_kind([li])
        assert li.property_kind == PropertyKind.UNKNOWN, source


def test_ordinary_source_with_no_evidence_is_unchanged_still_falls_to_sfr():
    """Every other source's fallback behavior is untouched by this change."""
    li = _zero_evidence_li(ORDINARY_SOURCE)
    epk.enrich_property_kind([li])
    assert li.property_kind == PropertyKind.SINGLE_FAMILY


def test_implies_dwelling_helper():
    assert epk._implies_dwelling(ORDINARY_SOURCE) is True
    assert epk._implies_dwelling(DAM_SOURCE) is False
    assert epk._implies_dwelling(UST_SOURCE) is False
    assert epk._implies_dwelling(SC_UST_SOURCE) is False
    assert epk._implies_dwelling(None) is True
