"""rod/enrich.py's VENDORS dispatch had no test coverage at all before this (2026-12-21,
source-hunt follow-up on gap_matrix's SC lien_priority gaps). Pins two fixes made the same
session, both the same plumbing gap the Gates NC fix (5702d857f) closed for
nc_ccs_name_search.py -- a working search_by_name() reader (built for
enrichment_generic_rod.py's rod_chain output) that was never registered in VENDORS:
rod/acclaim_names.py (Horry, Pickens SC) and rod/sc_lookup.py (Spartanburg SC). Live-verified
separately (not re-checked here, no network): real deeds/mortgages/POAs parse correctly for
both and compute_priority() produces a sensible LienPosition. This file only pins the wiring
itself, offline.
"""
from __future__ import annotations

from foreclosure_scraper.rod import acclaim_names, enrich, sc_lookup


def test_pickens_and_horry_sc_are_wired_to_acclaim_names():
    assert enrich.VENDORS.get(("SC", "Pickens")) is acclaim_names
    assert enrich.VENDORS.get(("SC", "Horry")) is acclaim_names


def test_spartanburg_sc_is_wired_to_sc_lookup():
    assert enrich.VENDORS.get(("SC", "Spartanburg")) is sc_lookup


def test_vendors_wiring_matches_each_modules_own_county_list():
    """Wired from each module's own county constant, not a hand-copied list -- a county
    added there later is picked up here automatically, not silently left unwired again."""
    for module, counties in (
        (acclaim_names, acclaim_names.ACCLAIM_NAME_COUNTIES),
        (sc_lookup, sc_lookup.SC_LOOKUP_COUNTIES),
    ):
        wired = {county for (state, county) in enrich.VENDORS if enrich.VENDORS[(state, county)] is module}
        expected = {c.title() for c in counties}
        assert wired == expected
