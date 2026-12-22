"""The assessor-card bedrooms lane: plain-HTTP counties only, no repeat lookups, fill never overwrite."""
from __future__ import annotations

import asyncio
import importlib.util
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("acb", REPO / "scripts" / "backfill_assessor_card_beds.py")
acb = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(acb)
NOW = datetime(2026, 12, 22, 4, 0, 0, tzinfo=timezone.utc)


def row(i=1, **kw):
    base = {"source": "s", "source_url": f"https://x/{i}", "listing_type": "tax_lien", "state": "NC",
            "county": "Alamance", "parcel_id": f"88444516{i:02d}", "property_kind": "single_family", "raw": {}}
    base.update(kw)
    return base


def test_only_plain_http_bedroom_readers_are_listed():
    assert set(acb.READERS) == {("NC", "Alamance"), ("NC", "Cleveland"), ("NC", "Gaston"), ("NC", "Lincoln"),
                                ("NC", "Rutherford"), ("SC", "Florence")}
    for name in acb.READERS.values():       # none of them drives a browser or solves a challenge
        src = (REPO / "src" / "foreclosure_scraper" / "assessor_cards" / f"{name}.py").read_text()
        assert "solve_cloudflare" not in src and "qpublic_render" not in src
    assert acb.main(["--counties", "Buncombe", "--sample", "1"]) == 2
    import os
    assert os.environ.get("FORECLOSURE_NO_CF_SOLVE") == "1"


@pytest.mark.parametrize("kw, want", [
    ({}, True),
    ({"county": "Buncombe"}, False),                       # a browser-rendered county
    ({"parcel_id": None}, False),
    ({"property_kind": "land"}, False),
    ({"bedrooms": 3, "bathrooms": 2}, False),
    ({"bedrooms": 3}, True),                               # still lacks bathrooms
    ({"raw": {"vacant_lot": {"x": 1}}}, False),
])
def test_is_target(kw, want):
    assert acb.is_target(row(**kw), NOW) is want


def test_a_looked_up_row_is_not_looked_up_again_until_its_recheck():
    def stamped(days, found):
        return row(raw={acb.CHECK_KEY: {"checked_at": (NOW - timedelta(days=days)).isoformat(), "found": found}})
    assert not acb.is_target(stamped(10, False), NOW)      # missed 10 days ago: wait
    assert acb.is_target(stamped(31, False), NOW)          # missed a month ago: try again
    assert not acb.is_target(stamped(31, True), NOW)       # card read, had no count: 180 days
    assert acb.is_target(stamped(181, True), NOW)


def test_select_leaves_out_rows_whose_save_would_be_refused_and_takes_counties_in_turn():
    rows = [row(i) for i in range(1, 6)] + [row(9, county="Gaston", parcel_id="301")]
    # two rows with no parcel: same weak url key, never targets, but they make that key shared
    rows += [row(7, county="Gaston", parcel_id="302", source_url="https://x/shared"),
             {**row(8, county="Gaston", parcel_id=None), "source_url": "https://x/shared"}]
    targets, why = acb.select(iter(rows), NOW, max_rows=3)
    counties = [li.county for li in targets.values()]
    assert len(targets) == 3 and "Gaston" in counties and "Alamance" in counties
    assert why["targets"] == 7 and why["left for a later run"] == 4


def test_patch_fills_only_what_is_missing_and_always_stamps():
    li = acb.Listing.model_validate(row(bedrooms=4))
    res = SimpleNamespace(bedrooms=3, bathrooms=2.5, year_built=1988, living_sqft=1500, source_url="https://card/1")
    p = acb.patch_for(li, res, NOW)
    assert "bedrooms" not in p and p["bathrooms"] == 2.5 and p["year_built"] == 1988 and p["living_sqft"] == 1500
    assert p["raw"][acb.CHECK_KEY] == {"checked_at": "2026-12-22T04:00:00+00:00", "found": True,
                                       "beds_baths": True, "source_url": "https://card/1"}
    miss = acb.patch_for(li, None, NOW)
    assert set(miss) == {"raw"} and miss["raw"][acb.CHECK_KEY]["found"] is False
    no_count = acb.patch_for(acb.Listing.model_validate(row()), SimpleNamespace(
        bedrooms=None, bathrooms=None, year_built=None, living_sqft=None, source_url="u"), NOW)
    assert set(no_count) == {"raw"} and no_count["raw"][acb.CHECK_KEY] == {
        "checked_at": "2026-12-22T04:00:00+00:00", "found": True, "beds_baths": False, "source_url": "u"}


def test_look_up_saves_in_batches_and_counts_hits():
    targets = {f"k{i}": acb.Listing.model_validate(row(i)) for i in range(5)}

    async def fetch(li):
        if li.parcel_id.endswith("03"):
            raise RuntimeError("site down")
        if li.parcel_id.endswith("04"):
            return None
        return SimpleNamespace(bedrooms=3, bathrooms=2, year_built=None, living_sqft=None, source_url="u")
    saved = []
    stats = asyncio.run(acb.look_up(targets, 0, {("NC", "Alamance"): fetch}, lambda p: saved.append(dict(p)), 2))
    assert [len(b) for b in saved] == [2, 2, 1]
    assert stats["looked up"] == 5 and stats["card found"] == 3 and stats["lookup errors"] == 1
    assert stats["bedrooms and bathrooms now present"] == 3
    assert all(acb.CHECK_KEY in p["raw"] for b in saved for p in b.values())   # misses are stamped too
