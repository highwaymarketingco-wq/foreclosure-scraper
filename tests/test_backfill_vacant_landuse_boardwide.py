"""Pure-logic tests for scripts/backfill_vacant_landuse_boardwide.py's candidate scan (which
rows are skipped as already_stamped/no_parcel_id/no_cache) and the dedupe_key() collision-drop
guard, independent of board I/O, parcel_cache, and the real enrich_vacant_landuse() matching
rules -- those are all faked here."""
from __future__ import annotations

import sys
from contextlib import contextmanager
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import backfill_vacant_landuse_boardwide as mod  # noqa: E402


def _row(parcel_id="P1", county="Buncombe", state="NC", source_url="u1", already=False):
    raw = {"vacant_lot": {"land_use": "x"}} if already else {}
    return {"parcel_id": parcel_id, "county": county, "state": state, "address": "",
            "source": "board", "source_url": source_url, "raw": raw, "land_use": None}


def test_dedupe_key_returns_a_stable_string_for_a_well_formed_row():
    key = mod._dedupe_key(_row())
    assert isinstance(key, str) and key


def test_dedupe_key_differs_for_distinct_rows():
    k1 = mod._dedupe_key(_row(parcel_id="P1", source_url="u1"))
    k2 = mod._dedupe_key(_row(parcel_id="P2", source_url="u2"))
    assert k1 != k2


def test_main_dry_run_skips_already_stamped_and_no_parcel_id_rows(monkeypatch, capsys):
    rows = [
        _row(parcel_id="P1", source_url="u1", already=True),  # already stamped: skip
        _row(parcel_id="", source_url="u2"),                  # no parcel_id: skip
        _row(parcel_id="P3", source_url="u3"),                # candidate
    ]
    monkeypatch.setattr(mod, "iter_board_rows", lambda path: iter(rows))
    monkeypatch.setattr(mod, "_has_cache", lambda memo, county, state: True)

    def fake_enrich(listings):
        for li in listings:
            li.raw["vacant_lot"] = {"land_use": "905 - VAC"}
        return {"eligible": len(listings), "stamped": len(listings)}

    monkeypatch.setattr(mod, "enrich_vacant_landuse", fake_enrich)
    monkeypatch.setattr(sys, "argv", ["prog", "--dry-run"])

    assert mod.main() == 0
    out = capsys.readouterr().out
    assert "already_stamped=1" in out
    assert "no_parcel_id=1" in out
    assert "candidates=1" in out
    assert "total patches ready: 1" in out
    assert "DRY RUN -- nothing written." in out


def test_main_skips_rows_from_an_uncached_county(monkeypatch, capsys):
    rows = [_row(parcel_id="P1", county="NoCacheCounty", source_url="u1")]
    monkeypatch.setattr(mod, "iter_board_rows", lambda path: iter(rows))
    monkeypatch.setattr(mod, "_has_cache", lambda memo, county, state: False)
    monkeypatch.setattr(mod, "enrich_vacant_landuse", lambda listings: {})
    monkeypatch.setattr(sys, "argv", ["prog", "--dry-run"])

    assert mod.main() == 0
    out = capsys.readouterr().out
    assert "no_cache=1" in out
    assert "candidates=0" in out


def test_main_drops_patches_for_rows_sharing_a_dedupe_key(monkeypatch, capsys):
    # Two rows with the SAME identity fields (parcel_id + source_url) share one dedupe_key
    # and must both be dropped as collisions, never double-patched under one shared key.
    rows = [
        _row(parcel_id="P1", source_url="SAME", county="Durham", state="NC"),
        _row(parcel_id="P1", source_url="SAME", county="Durham", state="NC"),
    ]
    monkeypatch.setattr(mod, "iter_board_rows", lambda path: iter(rows))
    monkeypatch.setattr(mod, "_has_cache", lambda memo, county, state: True)

    def fake_enrich(listings):
        for li in listings:
            li.raw["vacant_lot"] = {"land_use": "905 - VAC"}
        return {}

    monkeypatch.setattr(mod, "enrich_vacant_landuse", fake_enrich)
    monkeypatch.setattr(sys, "argv", ["prog", "--dry-run"])

    assert mod.main() == 0
    out = capsys.readouterr().out
    assert "collisions dropped (dedupe_key shared with another board row): 2" in out
    assert "total patches ready: 0" in out


def test_main_writes_patches_nested_under_raw(monkeypatch):
    rows = [_row(parcel_id="P5", source_url="u5", county="York", state="SC")]
    monkeypatch.setattr(mod, "iter_board_rows", lambda path: iter(rows))
    monkeypatch.setattr(mod, "_has_cache", lambda memo, county, state: True)

    def fake_enrich(listings):
        for li in listings:
            li.raw["vacant_lot"] = {"land_use": "905 - VAC"}
        return {}

    monkeypatch.setattr(mod, "enrich_vacant_landuse", fake_enrich)
    monkeypatch.setattr(mod, "board_patch_size_state", lambda docs: {"ok": True})

    captured = {}

    @contextmanager
    def fake_lock(*a, **kw):
        yield

    def fake_patch(patches, summary, docs_dir=None):
        captured["patches"] = patches
        return {"applied": len(patches)}

    monkeypatch.setattr(mod, "board_lock", fake_lock)
    monkeypatch.setattr(mod, "patch_existing_rows", fake_patch)
    monkeypatch.setattr(sys, "argv", ["prog"])  # real run, not dry-run

    assert mod.main() == 0
    assert len(captured["patches"]) == 1
    patch = next(iter(captured["patches"].values()))
    # 2026-12-22: must be nested under "raw" -- patch_existing_rows() merges a patch's "raw"
    # sub-key into the row's raw dict; a bare top-level key lands as a bogus record field
    # instead, never visible to raw.get("vacant_lot") on reread.
    assert set(patch) == {"raw"}
    assert patch["raw"]["vacant_lot"]["land_use"] == "905 - VAC"
