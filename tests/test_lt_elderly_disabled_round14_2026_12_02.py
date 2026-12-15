"""lt_elderly_disabled round 14 (2026-12-02) -- clears the last 7 cells round 13
(project_lt_elderly_disabled_round13_2026-11-16.md) left genuinely unresolved: Calhoun, Union,
Lee, Allendale, McCormick, Chester, Fairfield SC. All 7 declined with real evidence this round
(0 builds) -- see docs/gap_matrix/declined_registry.json for the full per-county reasoning.
This column is now FULLY EXHAUSTED: 0 open cells remain.

Nothing here touches the network -- every claim below was live-verified once this round (dated
2026-12-02 in the relevant memory file / declined_registry entries) and is pinned here so a
later "obvious" fix -- mapping a guessed exemption field onto one of these three counties'
EXISTING parcel_cache.py entries, or wiring one into enrichment_tax_relief.py's _RELIEF_LAYERS
without a live field to back it -- fails here instead of silently shipping an unverified guess.

Calhoun is the one real code fix this round: its PARCEL_LAYERS entry's URL was dead
(gis.aecomonline.net, confirmed down 4x across 16+ days by an earlier same-day vacant_lot
check) -- not evidence either way for lt_elderly_disabled on its own. Found a live replacement
(the county's own ArcGIS Experience Builder app, linked from its official Assessor page) and
checked ITS full field schema instead of giving up on the dead host: still no exemption field,
but now a real finding rather than an unreachable one.

Union and Chester already had live, real PARCEL_LAYERS entries (added earlier the same day for
vacant_lot) -- this round checked their full field schemas for an elderly/disabled homestead
signal specifically and found none (Union's DESC1_DESC exemption codes are institutional --
EXEMPT-COMMERCIAL/CEMETERY EXEMPT/PARTIAL EXEMPTION -- the same trap as Lancaster's EXN/EXG;
Chester's only field that could even be mis-read as exemption-shaped, FEAT_CODE, is a geometry/
feature-type code -- Parcel/Road/Railroad/Hole/Easement -- not exemption at all).

Lee, Allendale, Fairfield have no dedicated parcel_cache.py layer and never will on current
evidence: their only public-facing property system is qpublic.schneidercorp.com (confirmed via
SC DNR's own live parcel-viewer directory table, not a guess -- AppID 913/900/796
respectively), and every one of those 3 AppIDs returns an active Cloudflare Turnstile challenge
("Just a moment...", challenges.cloudflare.com in the CSP header) on a bare request -- a bot-
detection gate, not a bug to route around. Allendale carries a second, independent wall on top
(DNR's directory flags it login_required=yes, live-reconfirmed via a 403 on the same AppID).
McCormick's DNR-confirmed URL (thinkopengis.mccormick.sc.wthtechnology.com) is the same WTH
Technology "tgis" viewer platform (root 200, /arcgis/rest and /server/rest both 404) already
declined for 6 other SC counties (Dillon/Marlboro/Chesterfield/Marion/Williamsburg/Kershaw), and
its one AGOL-indexed parcel item ("Parcels - SC - McCormick County") is hosted on SCDOT's own
smpesri.scdot.org server, which returns HTTP 499 "Token Required" -- the same token-wall class
already declined for Jasper SC.
"""
from __future__ import annotations

from foreclosure_scraper import parcel_cache as pc
from foreclosure_scraper import enrichment_tax_relief as etr


def test_calhoun_url_is_the_live_replacement_not_the_dead_aecom_host():
    """Guard against a future revert back to the dead gis.aecomonline.net host (e.g. a merge
    that resurrects an older branch's copy of this entry)."""
    cfg = pc.PARCEL_LAYERS["Calhoun"]
    assert cfg["state"] == "SC"
    assert "aecomonline.net" not in cfg["url"]
    assert cfg["url"].startswith(
        "https://services5.arcgis.com/B3Zo1xqTw8CidOoF/arcgis/rest/services/WebParcels/"
    )
    assert set(cfg["map"]) <= set(pc._COLS)


def test_no_sc_county_without_a_live_personal_exemption_field_is_wired_into_relief_layers():
    """Union and Chester have real, live, queryable parcel_cache.py layers (verified this
    round), but neither carries an age-65/disabled/blind homestead field -- Union's exemption-
    shaped field is institutional-use codes, Chester's is a geometry/feature-type code. Lee,
    Allendale and Fairfield have no dedicated layer at all (qPublic-only, Cloudflare-walled).
    None of the 5 belong in enrichment_tax_relief._RELIEF_LAYERS without a live field backing
    them -- this would otherwise be the easiest place for a future session to "complete the
    pattern" (York/Lexington/Spartanburg all have real entries there) off a guess rather than
    a live check."""
    for county in ("Calhoun", "Union", "Lee", "Allendale", "McCormick", "Chester", "Fairfield"):
        assert ("SC", county) not in etr._RELIEF_LAYERS, (
            f"{county} was added to _RELIEF_LAYERS without a live-verified exemption field "
            "-- see declined_registry.json SC/{county}/lt_elderly_disabled before adding this"
        )


def test_union_exemption_candidate_field_is_institutional_not_personal():
    """DESC1_DESC is Union's only field with 'EXEMPT' in any of its values, and parcel_cache.py
    does not map it (there is no personal-exemption field to map) -- pin that it stays unmapped
    on this county's map dict, the same discipline test_parcel_cache_union_vacant_lot_2026_12_02
    already applies to LAND_TYPE/FMV_IMPRV for the sibling vacant_lot column."""
    # Union SC RELOCATED 2026-12-15 (commit a6c0b17b): PARCEL_LAYERS["Union"] was hijacking
    # the NC OneMap default; moved to SC_DUAL_LAYERS["Union"]. That commit updated the sibling
    # test (named in this docstring) but missed this one.
    m = pc.SC_DUAL_LAYERS["Union"]["map"]
    assert "DESC1_DESC" not in m.values()
    assert "DESC1_CODE" not in m.values()
