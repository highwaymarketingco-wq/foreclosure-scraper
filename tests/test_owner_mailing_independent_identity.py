"""has_independent_identity() and the nc_dam_safety full-exclusion gate (2026-12-23,
operator/parent direction after the Burke/Cleveland full reruns).

The restriction rule is keyed on a PROPERTY of the row's own scraped data (an
owner-name-shaped field, or an address-shaped field whose value is actually
house-numbered) rather than a hardcoded source-name list -- some nc_ust_incidents
rows carry a real house-numbered Address ("903-915 west union street"), others carry
a facility name ("SOUTH MOUNTAINS ST PARK"); a source-name list would have to treat
every row the same way, this must not.
"""
from __future__ import annotations

from datetime import datetime

from foreclosure_scraper import enrichment_owner_mailing as OM
from foreclosure_scraper.models import Listing, ListingType, PropertyKind

NOW = datetime(2026, 12, 23, 12, 0, 0)


def _lead(source="counties_generic.test", raw=None, street_address=None, parcel_id=None) -> Listing:
    return Listing(source=source, source_url="https://example.test/x",
                   listing_type=ListingType.DISTRESSED, property_kind=PropertyKind.SINGLE_FAMILY,
                   state="NC", county="Test", street_address=street_address, parcel_id=parcel_id,
                   first_seen=NOW, last_seen=NOW, raw=raw or {})


# --- has_independent_identity ------------------------------------------------------

def test_tax_roll_owner_and_situs_counts():
    li = _lead(raw={"avalon_wildfire": {"owner": "SMITH JOHN", "situs_raw": "104 MAIN ST"}})
    assert OM.has_independent_identity(li) is True


def test_heir_estate_owner_of_record_counts():
    li = _lead(raw={"heir_estate": {"owner_of_record": "DOE JANE", "mailing": "1 PO BOX RD"}})
    assert OM.has_independent_identity(li) is True


def test_no_owner_or_address_field_at_all_is_false():
    # shaped like national.distressed's own block -- no owner/address key anywhere
    li = _lead(raw={"distressed": {"agent_name": "Jane Realtor", "mls_status": "Active",
                                    "broker_name": "ABC Realty"}})
    assert OM.has_independent_identity(li) is False


def test_a_name_stamped_owner_name_source_cannot_confirm_itself():
    # 2026-12-23 blank-owner_name patch (queue item 2): the parcel-matched name gets
    # written to li.owner_name (a top-level field this function never reads at all)
    # plus a raw.owner_name_source stamp recording where it came from. Neither may
    # ever be read back as "independent" evidence a later GIS match could confirm
    # against -- that would let the fill confirm itself. owner_name_source is already
    # in _PIPELINE_BLOCKS (committed before this patch existed), so this just proves
    # the guard actually holds for the real stamp shape this patch writes.
    li = _lead(raw={"owner_name_source": {"source": "parcel lookup",
                                           "matched_field": "Record_Number",
                                           "date": "2026-12-23"}})
    li.owner_name = "SMITH, JOHN"
    assert OM.has_independent_identity(li) is False


def test_ust_incidents_with_house_numbered_address_counts():
    li = _lead(raw={"state_contamination": {"Address": "903-915 west union street",
                                             "IncidentName": "Old Gas Station"}})
    assert OM.has_independent_identity(li) is True


def test_ust_incidents_with_facility_name_not_a_house_number_does_not_count():
    li = _lead(raw={"state_contamination": {"Address": "SOUTH MOUNTAINS ST PARK",
                                             "IncidentName": "Park Maintenance Shed"}})
    assert OM.has_independent_identity(li) is False


def test_secondary_block_on_the_same_row_is_found_too():
    # a law_firms.kania row whose property ALSO shows up in the tax-delinquency scrape
    li = _lead(source="law_firms.kania",
               raw={"kania": {"court_file": "26-SP-123", "current_bid": 1000},
                    "avalon_wildfire": {"owner": "SMITH JOHN", "situs_raw": "104 MAIN ST"}})
    assert OM.has_independent_identity(li) is True


def test_pipeline_output_blocks_are_not_treated_as_independent_evidence():
    # owner_mailing/skip_trace/outreach/crm are THIS pipeline's own products, not a
    # source's scraped data -- must not "confirm" a match against itself
    li = _lead(raw={"owner_mailing": {"owner": "SMITH JOHN", "situs": "104 MAIN ST"},
                     "skip_trace": {"owner_name": "SMITH JOHN"},
                     "outreach": {"owner": "SMITH JOHN"}})
    assert OM.has_independent_identity(li) is False


def test_empty_or_non_string_values_are_ignored():
    li = _lead(raw={"some_block": {"owner": "", "address": None, "situs_raw": 12345}})
    assert OM.has_independent_identity(li) is False


# --- nc_dam_safety full exclusion ---------------------------------------------------

def test_dam_safety_excluded_even_with_a_plausible_street_address():
    # the exact live shape that slipped through before this fix: a real house-numbered
    # address (backfilled by another enricher) on a dam-registry row
    li = _lead(source="counties_generic.state_contamination.nc_dam_safety",
               street_address="140 VETICUSI DR",
               raw={"state_contamination": {"Owner": "SOME DAM OWNER", "ADDR_LINE1": "PO BOX 1"}})
    assert OM.is_target(li) is False


def test_dam_safety_excluded_with_no_street_address_too():
    li = _lead(source="counties_generic.state_contamination.nc_dam_safety",
               parcel_id="NC01957", street_address=None)
    assert OM.is_target(li) is False


def test_other_no_situs_source_is_unaffected_by_the_dam_exclusion():
    # nc_ust_incidents is also in NO_SITUS_SOURCES but is NOT in the full-exclusion
    # set -- it still gets attempted (and gated by the existing street_address check)
    li = _lead(source="counties_generic.state_contamination.nc_ust_incidents",
               street_address="903-915 west union street")
    assert OM.is_target(li) is True
