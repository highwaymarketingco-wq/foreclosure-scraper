"""rod/enrich.py's VENDORS dispatch had no test coverage at all before this (2026-12-21,
source-hunt follow-up on gap_matrix's SC Pickens lien_priority gap). Pins the one fix made:
rod/acclaim_names.py's search_by_name() (built for enrichment_generic_rod.py's rod_chain
output, covering Horry and Pickens SC) was never registered in VENDORS -- the same plumbing
gap the Gates NC fix (5702d857f) closed for nc_ccs_name_search.py. Live-verified separately
(not re-checked here, no network): real deeds/mortgages/POAs parse correctly for Pickens and
compute_priority() produces a sensible LienPosition. This file only pins the wiring itself,
offline.
"""
from __future__ import annotations

from foreclosure_scraper.rod import acclaim_names, enrich


def test_pickens_and_horry_sc_are_wired_to_acclaim_names():
    assert enrich.VENDORS.get(("SC", "Pickens")) is acclaim_names
    assert enrich.VENDORS.get(("SC", "Horry")) is acclaim_names


def test_vendors_wiring_matches_acclaim_names_own_county_list():
    """Wired from ACCLAIM_NAME_COUNTIES itself, not a hand-copied list -- a county added
    there later is picked up here automatically, not silently left unwired again."""
    wired = {county for (state, county) in enrich.VENDORS if enrich.VENDORS[(state, county)] is acclaim_names}
    expected = {c.title() for c in acclaim_names.ACCLAIM_NAME_COUNTIES}
    assert wired == expected
