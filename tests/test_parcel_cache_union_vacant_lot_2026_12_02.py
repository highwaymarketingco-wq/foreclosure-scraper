"""Union SC's parcel_cache entry (added 2026-11-29; moved from PARCEL_LAYERS into
SC_DUAL_LAYERS 2026-12-14; REMOVED 2026-12-21) pointed resolve_layer_cfg("Union", "SC") at
https://services8.arcgis.com/7YUdLQ8pDBKU1XYI/arcgis/rest/services/Parcels/FeatureServer/4,
which live-verification on 2026-12-21 (chasing gap_matrix's "sourced-not-built" vacant_lot
lead for SC Union, specifically the prior session's own suggested address-based-join next
step) found is NOT Union County SC's parcel layer at all -- it is Union County, NORTH
CAROLINA's: every sampled CURR_CITY is a real NC town (Marshville, Oakboro, Concord,
Cornelius, Indian Trail, Matthews -- all near Charlotte), CURR_STATE="NC" on every sampled
row, and the layer's own spatial reference is wkid 102719 (NC State Plane). The 2026-11-29
session that added this entry never checked CURR_STATE/CURR_CITY before trusting a URL it
reached by guessing a services8.arcgis.com org rather than from the county's own site. This
file used to pin that (wrong) layer's field mapping so an "obvious" fix wouldn't silently
mislabel real parcels (e.g. mapping LAND_TYPE as land_use, or FMV_IMPRV as
improvement_value); those traps were real findings about this layer's SCHEMA, but the
layer itself is the wrong county's, so pinning its shape further would only help someone
build on top of North Carolina data believing it was South Carolina's. Replaced with tests
pinning the current, correct, safe state instead: no Union SC parcel_cache config exists,
so every public lookup path correctly returns nothing rather than guessing.

Nothing here touches the network.
"""
from __future__ import annotations

from foreclosure_scraper import parcel_cache as pc


def test_union_sc_has_no_parcel_cache_entry():
    """The removed entry must not come back under this key without a live CURR_STATE/
    CURR_CITY check first -- see parcel_cache.py's own comment at this spot for the full
    finding and why URL plausibility alone is not enough to trust a county's GIS layer."""
    assert "Union" not in pc.SC_DUAL_LAYERS


def test_resolve_layer_cfg_union_sc_returns_none():
    """resolve_layer_cfg("Union", "SC") must stay None (the pre-2026-11-29 behavior) until a
    layer that is actually Union County SC's own is found and live-verified, not guessed."""
    assert pc.resolve_layer_cfg("Union", "SC") is None


def test_resolve_layer_cfg_union_no_state_still_returns_nc_onemap():
    """Confirms the ORIGINAL 2026-12-14 fix (de6569963, "Union SC parcel layer was silently
    hijacking the NC OneMap default") is unaffected by removing the wrong-county SC entry:
    the bare-name lookup must still resolve to the NC OneMap config, not None and not the
    (now-removed) SC one."""
    cfg = pc.resolve_layer_cfg("Union")
    assert cfg is not None
    assert cfg.get("state") != "SC"
