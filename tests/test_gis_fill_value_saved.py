"""The board-wide gis_fill driver saves the value and acreage it finds, and a row whose earlier
screen found a figure that was never saved is due again (2026-12-25)."""
from __future__ import annotations

import importlib.util
from datetime import datetime, timedelta, timezone
from pathlib import Path

from foreclosure_scraper import gis_fill
from foreclosure_scraper.models import Listing

REPO = Path(__file__).resolve().parent.parent
NOW = datetime(2026, 12, 25, tzinfo=timezone.utc)


def _driver():
    spec = importlib.util.spec_from_file_location(
        "backfill_gis_fill_boardwide", REPO / "scripts" / "backfill_gis_fill_boardwide.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def _li(**kw):
    base = dict(state="NC", county="Wake", parcel_id="0123456789", street_address="1 Main St",
                source="t", source_url="u", listing_type="tax_lien", raw={})
    base.update(kw)
    li = Listing.model_construct(**{k: v for k, v in base.items() if k != "raw"})
    li.raw = dict(base["raw"])
    for f in ("assessed_value", "market_value", "acreage", "lot_size_sqft"):
        if not hasattr(li, f) or f not in base:
            setattr(li, f, base.get(f))
    return li


def _stamp(days_ago=1, value="found", acres="found"):
    return {"checked_at": (NOW - timedelta(days=days_ago)).isoformat(), "source": "s", "found": True,
            "deed": "found", "legal": "found", "value": value, "acres": acres}


def test_the_patch_carries_a_value_and_acreage_filled_into_an_empty_row():
    d = _driver()
    li = _li()
    before = d._snapshot(li)
    li.assessed_value, li.market_value, li.acreage = 91000, 120000, 0.5
    li.raw["gis_fill"] = _stamp(0)
    p = d._diff_patch(li, before)
    assert p["assessed_value"] == 91000 and p["market_value"] == 120000 and p["acreage"] == 0.5
    assert p["raw"]["gis_fill"]["value"] == "found"


def test_the_patch_never_replaces_a_figure_the_row_already_had():
    d = _driver()
    li = _li(assessed_value=50000, acreage=1.0)
    before = d._snapshot(li)
    li.assessed_value, li.acreage, li.market_value = 99999, 2.0, 70000
    p = d._diff_patch(li, before)
    assert "assessed_value" not in p and "acreage" not in p and p["market_value"] == 70000


def test_a_row_whose_found_value_was_never_saved_is_due_again_despite_a_recent_screen():
    raw = {"gis_fill": _stamp(1), "county_deed_ref": {"book": "1", "page": "2"},
           "county_legal": {"text": "LOT 1"}}
    li = _li(raw=raw)
    assert gis_fill.fill_was_dropped(li, raw["gis_fill"])
    assert gis_fill.needs(li, NOW)


def test_a_recent_screen_still_rests_a_row_that_has_its_figures_or_whose_layer_had_none():
    full = _li(raw={"gis_fill": _stamp(1)}, assessed_value=1, acreage=1.0)
    assert not gis_fill.fill_was_dropped(full, full.raw["gis_fill"]) and not gis_fill.needs(full, NOW)
    blank = _li(raw={"gis_fill": _stamp(1, value="none", acres="none")})
    assert not gis_fill.fill_was_dropped(blank, blank.raw["gis_fill"]) and not gis_fill.needs(blank, NOW)
