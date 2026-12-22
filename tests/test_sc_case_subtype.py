"""Unit tests for the shared SC Public Index Case Sub-Type mapping (2026-12-22
operator ruling), used identically by scrapers/national/sc_public_index.py and
scrapers/counties_sc/sc_public_index.py so the two can never diverge on what a
given subtype means. End-to-end coverage through each scraper's own parse path
lives in test_sc_public_index_case_type_mislabel_fix.py and
test_sc_public_index_charleston_lanes.py; this file is the mapping in isolation."""
from __future__ import annotations

from foreclosure_scraper.models import ListingType
from foreclosure_scraper.sc_case_subtype import JUDGMENT_LIEN_SOURCE, classify_sc_subtype


def test_no_subtype_or_case_type_gives_no_opinion():
    lane = classify_sc_subtype(None, "")
    assert lane.listing_type is None


def test_foreclosure_420_is_a_foreclosure_filing():
    lane = classify_sc_subtype("Foreclosure 420")
    assert lane.listing_type == ListingType.LIS_PENDENS
    assert lane.foreclosure_stage == "suit filed"
    assert lane.source_override is None


def test_judgment_subtypes_are_lien_evidence_including_abbreviated_judg():
    for subtype in ("Transcript Judgment 540", "Transcript Judg 740",
                     "Magistrate Judg 720", "Foreign Judgment 710",
                     "Conf Judgment 770", "Judgment/Lien"):
        lane = classify_sc_subtype(subtype)
        assert lane.listing_type == ListingType.DISTRESSED, subtype
        assert lane.source_override == JUDGMENT_LIEN_SOURCE, subtype


def test_mechanics_lien_stays_lien_claim_not_the_generic_civil_bucket():
    lane = classify_sc_subtype("Mechanic's Lien 460")
    assert lane.listing_type == ListingType.LIEN_CLAIM
    assert lane.not_a_lead_reason is None
    assert lane.civil_case_subtype is None


def test_condemnation_gets_the_caution_flag():
    lane = classify_sc_subtype("Condemnation 490")
    assert lane.listing_type == ListingType.UNKNOWN
    assert lane.caution_flag is True
    assert lane.not_a_lead_reason


def test_forfeiture_is_unscored_with_its_own_reason():
    lane = classify_sc_subtype("Forfeiture 480")
    assert lane.listing_type == ListingType.UNKNOWN
    assert lane.not_a_lead_reason == "forfeiture case, not a property matter"
    assert lane.caution_flag is False


def test_property_related_civil_subtypes_stay_scored():
    for subtype in ("Partition 440", "Possession 450", "Quiet Title",
                     "Adverse Possession", "Lis Pendens 550", "Real Prop/Other 499"):
        lane = classify_sc_subtype(subtype)
        assert lane.listing_type == ListingType.LIS_PENDENS, subtype
        assert lane.not_a_lead_reason is None, subtype


def test_generic_civil_subtype_is_unknown_with_the_fact_kept():
    for subtype in ("Debt Collection 110", "Auto 210", "Breach Of Contract 120",
                     "Personal Injury 100"):
        lane = classify_sc_subtype(subtype)
        assert lane.listing_type == ListingType.UNKNOWN, subtype
        assert lane.civil_case_subtype == subtype, subtype
        assert lane.not_a_lead_reason == "civil case, not a property matter", subtype
        assert lane.caution_flag is False, subtype
