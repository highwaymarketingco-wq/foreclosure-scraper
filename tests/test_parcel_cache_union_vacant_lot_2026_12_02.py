"""Union SC's parcel_cache entry (added 2026-11-29; moved from PARCEL_LAYERS into
SC_DUAL_LAYERS 2026-12-14 -- see that dict's own header comment) had NO structural test
coverage at all --
test_parcel_cache_breadth_2026_09_21.py's generic "well formed" check is parametrized over a
fixed, older NEW_COUNTIES tuple that predates Union's entry. This closes that gap (vacant_lot
gap-matrix follow-up, 2026-12-02 -- see parcel_cache.py's own "RE-CHECKED 2026-12-02" comment
on the Union entry for why the gap_matrix cell this was supposed to fix was already stale).

Nothing here touches the network. Union's URL, field names, and the two live-confirmed traps
(LAND_TYPE is a valuation-method code, not land use; FMV_IMPRV/FMV_LAND are uniformly 0 on
every parcel) were verified live against services8.arcgis.com on 2026-11-29 and re-verified
live again on 2026-12-02 (same counts: 118,059 total, 27,696 SQFT=0-or-NULL); these tests pin
the resulting mapping so a later "obvious" fix -- e.g. mapping LAND_TYPE as land_use, or
FMV_IMPRV as improvement_value -- fails here instead of silently mislabeling real parcels.
"""
from __future__ import annotations

from foreclosure_scraper import parcel_cache as pc


def test_union_entry_is_well_formed():
    cfg = pc.SC_DUAL_LAYERS["Union"]
    assert cfg["state"] == "SC"
    assert cfg["url"].startswith("https://") and cfg["url"].endswith("/query")
    assert cfg["id_fields"], "no join key"
    assert set(cfg["map"]) <= set(pc._COLS), "map names a column the cache table does not have"


def test_union_vacant_signal_is_living_sqft_not_improvement_value():
    """The whole reason this county needed a bespoke backfill script instead of
    enrichment_vacant_landuse.py's shared improvement_value fallback: FMV_IMPRV/FMV_LAND are
    uniformly 0 on every one of the 118,059 parcels (a data-population gap, not a real "no
    improvements" signal), so mapping improvement_value to either would flag every parcel as
    vacant. living_sqft -> SQFT is the only field this layer carries that actually varies with
    whether a structure exists."""
    m = pc.SC_DUAL_LAYERS["Union"]["map"]
    assert m.get("living_sqft") == "SQFT"
    assert "improvement_value" not in m


def test_union_land_type_field_is_never_mapped_as_land_use():
    """LAND_TYPE looks like a land-use field by name but is a CAMA valuation-method classifier
    (ACREAGE / CITY LOT - Per Acre / ...) -- every parcel gets some value, so mapping it as
    land_use would be a silent false-positive trap for _is_vacant_land_use(), which only
    screens TEXT land_use values for a VACANT/VAC wordlist match with no way to know this
    field's codes mean something else entirely."""
    assert "land_use" not in pc.SC_DUAL_LAYERS["Union"]["map"]


def test_union_id_fields_do_not_match_the_boards_dashed_tms_shape():
    """Documented, unresolved join gap (not this test's job to fix): this layer's own
    PID/ACCTNO ("01006001") is a short alphanumeric scheme, not the board's dashed TMS
    ("027-00-00-008 000"). Pinning the shape here so a future normalizer change that silently
    "fixes" this id_fields list without actually solving the join is caught, rather than
    quietly re-introducing the zero-match state scripts/backfill_union_vacant_lot.py already
    found and documented."""
    for f in pc.SC_DUAL_LAYERS["Union"]["id_fields"]:
        assert "-" not in f
