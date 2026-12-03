"""Calhoun SC's PARCEL_LAYERS entry (added 2026-09-15, for owner_mailing) has no dedicated
test coverage -- it predates test_parcel_cache_breadth_2026_09_21.py's NEW_COUNTIES tuple,
which does not include Calhoun. This closes that gap (vacant_lot gap-matrix follow-up,
2026-12-02 -- see parcel_cache.py's own "RE-CONFIRMED STILL DOWN AGAIN 2026-12-02" comment on
the Calhoun entry for the live verification backing this).

Nothing here touches the network. This is NOT a "new signal wired up" test like Union's
sibling file from the same day (test_parcel_cache_union_vacant_lot_2026_12_02.py) -- Calhoun's
vacant_lot gap stays UNBUILT this round: the AECOM-hosted backend (gis.aecomonline.net) has
now been confirmed dead on 4 separate occasions across 16+ days (2026-11-16, 2026-11-29, and
twice more on 2026-12-02), the same curl-exit-28/zero-bytes signature every time, while the
host's own web-adaptor front end (viewer HTML, the /arcgis/ redirect) stays fast and alive.
No field schema was ever reachable, so no land_use or improvement_value field was ever
confirmed to exist, let alone carry real values -- there is nothing to map. These tests pin
the CURRENT (unmapped) state so a later "obvious" fix -- guessing a land_use or
improvement_value field name without a live re-check -- fails here instead of silently
shipping an unverified mapping against a host nobody has successfully queried.

UPDATED SAME DAY (lt_elderly_disabled round 14, later 2026-12-02): the AECOM host above is
still genuinely dead -- that finding is correct and unchanged -- but it turned out to be a
stale endpoint, not the county's only one. Calhoun's real, current parcel layer is now
services5.arcgis.com/B3Zo1xqTw8CidOoF/.../WebParcels/FeatureServer/0 (see parcel_cache.py's
own "FIXED 2026-12-02" note on the Calhoun entry for the live verification). Its full,
live-checked 27-field schema still has no land_use/class or improvement-value-shaped field,
so test_calhoun_has_no_vacant_lot_signal_mapped()'s conclusion is unchanged and still holds
-- only the url assertion below needed updating to the new host.
"""
from __future__ import annotations

from foreclosure_scraper import parcel_cache as pc


def test_calhoun_entry_is_well_formed():
    cfg = pc.PARCEL_LAYERS["Calhoun"]
    assert cfg["state"] == "SC"
    assert cfg["url"].startswith("https://") and cfg["url"].endswith("/query")
    assert cfg["url"].startswith("https://services5.arcgis.com/B3Zo1xqTw8CidOoF/")
    assert cfg["id_fields"], "no join key"
    assert set(cfg["map"]) <= set(pc._COLS), "map names a column the cache table does not have"
    # Calhoun was registered for the owner_mailing gap (512 board rows at 0% mailing,
    # 2026-09-15) -- that part of the entry is unrelated to vacant_lot and still real.
    assert cfg["map"].get("owner_mailing")


def test_calhoun_has_no_vacant_lot_signal_mapped():
    """Neither of the two field shapes enrichment_vacant_landuse.py's gate recognizes --
    a text/numeric `land_use` or a dollar `improvement_value` -- is mapped for Calhoun.
    This is deliberate, not an oversight: the live backend has never answered a single
    schema or data query (confirmed dead 2026-11-16, 2026-11-29, and twice on 2026-12-02),
    so no one has ever actually seen this layer's field list to know what, if anything,
    would belong here. Guards against a future edit mapping a GUESSED field name (e.g.
    "LandUse" or "Improvement_Value" by analogy with other counties) without first getting
    a live response from this specific host."""
    m = pc.PARCEL_LAYERS["Calhoun"]["map"]
    assert "land_use" not in m
    assert "improvement_value" not in m
