"""The same owner in a different word order is not a new owner, and the Mecklenburg GIS
catch-up does nothing once every row has been queried (VM1, 2026-12-21: 22,298 rows were
re-saved every seven minutes, the owner flipping between two word orders)."""
from __future__ import annotations

import importlib.util
from datetime import datetime
from pathlib import Path

from foreclosure_scraper import owner_freshness as of
from foreclosure_scraper.models import Listing, ListingType, PropertyKind

REPO = Path(__file__).resolve().parent.parent


def _li(owner, raw=None):
    now = datetime.utcnow()
    return Listing(source="s", source_url="https://x/1", listing_type=ListingType.TAX_LIEN,
                   property_kind=PropertyKind.UNKNOWN, state="NC", county="Mecklenburg",
                   parcel_id="05521512", owner_name=owner, first_seen=now, last_seen=now,
                   raw=raw or {})


def test_word_order_is_not_a_different_owner():
    li = _li("INC WILSON GLEN HOMEOWNERS ASSOC")          # no stamp: as stale as it gets
    assert of.is_owner_refreshable(li)
    assert not of.should_refresh_owner_name(li, "WILSON GLEN HOMEOWNERS ASSOC INC")
    assert not of.should_refresh_owner_name(li, "Wilson Glen Homeowners Assoc, Inc.")


def test_a_really_different_owner_still_refreshes():
    li = _li("INC WILSON GLEN HOMEOWNERS ASSOC")
    assert of.should_refresh_owner_name(li, "CAROLINA LAND HOLDINGS LLC")
    assert of.should_refresh_owner_name(li, "WILSON GLEN HOMEOWNERS")     # a word dropped


def _meck():
    spec = importlib.util.spec_from_file_location(
        "meck_gis_no_redo", REPO / "scripts" / "backfill_mecklenburg_gis_attrs.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_the_owner_freshness_stamp_is_saved_with_the_owner():
    assert "owner_name_as_of" in _meck()._RAW_WATCH_KEYS


def test_capped_run_with_every_row_queried_loads_nothing(tmp_path, monkeypatch, capsys):
    mod = _meck()
    rows = [{"state": "NC", "county": "Mecklenburg", "parcel_id": f"0{i}", "source": "s",
             "source_url": f"https://x/{i}", "listing_type": "tax_lien", "owner_name": "A B",
             "first_seen": "2026-12-01T00:00:00", "last_seen": "2026-12-01T00:00:00",
             "raw": {"gis": {"queried": True}}} for i in range(5)]

    async def boom(_listings):
        raise AssertionError("the enricher ran although no never-queried row was left")

    monkeypatch.setattr(mod, "REPO", tmp_path)
    monkeypatch.setattr(mod, "iter_board_rows", lambda _p: iter(rows))
    monkeypatch.setattr(mod, "enrich_gis_attrs", boom)
    monkeypatch.setattr(mod, "board_patch_size_state", lambda _d: {"ok": True, "reason": ""})
    monkeypatch.setattr("sys.argv", ["backfill_mecklenburg_gis_attrs.py", "--max-rows", "3000"])
    assert mod.main() == 0
    assert "no never-queried row left" in capsys.readouterr().out
    assert (tmp_path / "logs" / "backfill_mecklenburg_gis_attrs.idle").exists()

    monkeypatch.setattr(mod, "iter_board_rows", lambda _p: (_ for _ in ()).throw(
        AssertionError("a resting lane read the board")))
    assert mod.main() == 0
    assert "resting" in capsys.readouterr().out


def test_pass_that_saves_nothing_rests(tmp_path, monkeypatch, capsys):
    """Never-queried rows whose lookup finds no match stay unstamped; without a rest the
    lane looks the same rows up again on every pass."""
    mod = _meck()
    rows = [{"state": "NC", "county": "Mecklenburg", "parcel_id": f"0{i}", "source": "s",
             "source_url": f"https://x/{i}", "listing_type": "tax_lien",
             "first_seen": "2026-12-01T00:00:00", "last_seen": "2026-12-01T00:00:00",
             "raw": {}} for i in range(4)]
    calls = []

    async def no_match(listings):
        calls.append(len(listings))
        return {"queried": len(listings), "matched": 0}

    monkeypatch.setattr(mod, "REPO", tmp_path)
    monkeypatch.setattr(mod, "iter_board_rows", lambda _p: iter(rows))
    monkeypatch.setattr(mod, "enrich_gis_attrs", no_match)
    monkeypatch.setattr(mod, "board_patch_size_state", lambda _d: {"ok": True, "reason": ""})
    monkeypatch.setattr("sys.argv", ["backfill_mecklenburg_gis_attrs.py", "--max-rows", "3000"])
    assert mod.main() == 0
    assert mod.main() == 0
    assert calls == [4]                       # the second run rested: no lookups
    assert "resting" in capsys.readouterr().out
