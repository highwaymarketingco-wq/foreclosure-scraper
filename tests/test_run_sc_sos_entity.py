"""scripts/run_sc_sos_entity.py -- standalone runner for the SC SOS business-entity
enricher (src/foreclosure_scraper/scrapers/national/sc_sos_entity.py's
enrich_sc_sos_entity()).

enrich_sc_sos_entity() itself already has its own test coverage
(tests/test_sc_sos_entity.py) -- these tests cover only this script's own job:
candidate selection off a streamed board (mirrors what enrich_sc_sos_entity()
filters for internally: state == SC, an entity-style owner/defendant name,
raw['sc_sos_entity'] not already present), --max-candidates bounding, the
--dry-run / real-run split, the dedupe_key()-keyed patch + collision guard
(same pattern as backfill_builder_distress.py), and the non-Darwin refusal.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import run_sc_sos_entity as R  # noqa: E402


class _NullCtx:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _sc_entity_row(parcel_id, name="SOME HOLDINGS LLC", sc_sos_entity=None, state="SC",
                   source_url=None):
    return {
        "state": state, "county": "Richland", "parcel_id": parcel_id,
        "street_address": f"{parcel_id} MAIN ST", "zip_code": "29201",
        "case_number": None,
        "source_url": source_url or f"https://example.test/sc/{parcel_id}",
        "owner_name": name, "defendant": None, "source": "sc_counties.some_source",
        "raw": ({"sc_sos_entity": sc_sos_entity} if sc_sos_entity else {}),
    }


def _person_row(parcel_id):
    return _sc_entity_row(parcel_id, name="JOHN Q SMITH")


# --------------------------------------------------------------------------- #
# Candidate selection
# --------------------------------------------------------------------------- #

def test_dry_run_counts_candidates_without_calling_enrich(monkeypatch, capsys):
    rows = [
        _sc_entity_row("p1"),
        _sc_entity_row("p2"),
        _person_row("p3"),                       # not an entity name -> excluded
        _sc_entity_row("p4", sc_sos_entity={"status": "Good Standing"}),  # already checked
        _sc_entity_row("p5", state="NC"),        # wrong state -> excluded
    ]
    monkeypatch.setattr(R, "iter_board_rows", lambda path: iter(rows))
    monkeypatch.setattr(sys, "argv", ["run_sc_sos_entity.py", "--dry-run"])

    def _boom(*a, **kw):
        raise AssertionError("enrich_sc_sos_entity must never be called on a dry run")
    monkeypatch.setattr(R, "enrich_sc_sos_entity", _boom)

    rc = R.main()
    out = capsys.readouterr().out
    assert rc == 0
    assert "SC rows: 4" in out
    assert "SC entity-owned rows never checked by sc_sos_entity: 2" in out
    assert "collected into memory this run" in out and ": 2" in out.splitlines()[3]


def test_max_candidates_bounds_collection_but_not_the_reported_total(monkeypatch, capsys):
    rows = [_sc_entity_row(f"p{i}") for i in range(10)]
    monkeypatch.setattr(R, "iter_board_rows", lambda path: iter(rows))
    monkeypatch.setattr(sys, "argv",
                        ["run_sc_sos_entity.py", "--dry-run", "--max-candidates", "3"])
    rc = R.main()
    out = capsys.readouterr().out
    assert rc == 0
    # total qualifying rows is still reported correctly...
    assert "SC entity-owned rows never checked by sc_sos_entity: 10" in out
    # ...but only max-candidates were actually collected into memory
    assert "collected into memory this run (--max-candidates=3): 3" in out


def test_no_candidates_found_is_a_clean_no_op(monkeypatch, capsys):
    rows = [_person_row("p1"), _sc_entity_row("p2", state="NC")]
    monkeypatch.setattr(R, "iter_board_rows", lambda path: iter(rows))
    monkeypatch.setattr(sys, "argv", ["run_sc_sos_entity.py"])

    def _boom(*a, **kw):
        raise AssertionError("enrich_sc_sos_entity must not be called with zero candidates")
    monkeypatch.setattr(R, "enrich_sc_sos_entity", _boom)

    rc = R.main()
    out = capsys.readouterr().out
    assert rc == 0
    assert "no candidates found" in out


# --------------------------------------------------------------------------- #
# Real run: enrich_sc_sos_entity() call + patch write
# --------------------------------------------------------------------------- #

def test_real_run_patches_only_rows_enrich_actually_changed(monkeypatch, tmp_path):
    rows = [_sc_entity_row("p1"), _sc_entity_row("p2", name="OTHER HOLDINGS LLC")]
    monkeypatch.setattr(R, "iter_board_rows", lambda path: iter(rows))
    monkeypatch.setattr(sys, "argv", ["run_sc_sos_entity.py"])
    monkeypatch.setattr(R, "REPO", tmp_path)

    async def _fake_enrich(listings):
        # Mirror the real function's shape: mutate raw['sc_sos_entity'] on a subset.
        listings[0].raw["sc_sos_entity"] = {"status": "Dissolved", "distress": True}
        return {"targets": 2, "checked": 2, "found": 1, "distress": 1, "errors": 0}
    monkeypatch.setattr(R, "enrich_sc_sos_entity", _fake_enrich)

    captured = {}

    def _fake_patch(patches, summary, docs_dir):
        captured["patches"] = patches
        return {"applied": len(patches)}
    monkeypatch.setattr(R, "patch_existing_rows", _fake_patch)
    monkeypatch.setattr(R, "board_lock", lambda *a, **kw: _NullCtx())

    rc = R.main()
    assert rc == 0
    patches = captured["patches"]
    assert len(patches) == 1
    (key, patch), = patches.items()
    assert "p1" in key
    assert patch["raw"]["sc_sos_entity"]["status"] == "Dissolved"


def test_dedupe_key_collision_drops_both_from_the_patch(monkeypatch, tmp_path):
    # Same parcel_id (and therefore same dedupe_key) from two different sources.
    a = _sc_entity_row("SAME-PARCEL", source_url="https://example.test/a")
    a["source"] = "sc_counties.source_a"
    b = _sc_entity_row("SAME-PARCEL", source_url="https://example.test/b")
    b["source"] = "sc_counties.source_b"
    monkeypatch.setattr(R, "iter_board_rows", lambda path: iter([a, b]))
    monkeypatch.setattr(sys, "argv", ["run_sc_sos_entity.py"])
    monkeypatch.setattr(R, "REPO", tmp_path)

    async def _fake_enrich(listings):
        for li in listings:
            li.raw["sc_sos_entity"] = {"status": "Good Standing", "distress": False}
        return {"targets": 2, "checked": 2, "found": 2, "distress": 0, "errors": 0}
    monkeypatch.setattr(R, "enrich_sc_sos_entity", _fake_enrich)

    def _boom(*a, **kw):
        raise AssertionError("patch_existing_rows must not be called -- both candidates "
                             "share a dedupe_key and must be dropped")
    monkeypatch.setattr(R, "patch_existing_rows", _boom)
    monkeypatch.setattr(R, "board_lock", lambda *a, **kw: _NullCtx())

    rc = R.main()
    assert rc == 0


def test_no_raw_changes_skips_the_write_entirely(monkeypatch, tmp_path):
    rows = [_sc_entity_row("p1")]
    monkeypatch.setattr(R, "iter_board_rows", lambda path: iter(rows))
    monkeypatch.setattr(sys, "argv", ["run_sc_sos_entity.py"])
    monkeypatch.setattr(R, "REPO", tmp_path)

    async def _fake_enrich(listings):
        return {"targets": 1, "checked": 1, "found": 0, "distress": 0, "errors": 0}
    monkeypatch.setattr(R, "enrich_sc_sos_entity", _fake_enrich)

    def _boom(*a, **kw):
        raise AssertionError("patch_existing_rows must not be called when nothing changed")
    monkeypatch.setattr(R, "patch_existing_rows", _boom)

    rc = R.main()
    assert rc == 0


# --------------------------------------------------------------------------- #
# mac_only guard
# --------------------------------------------------------------------------- #

def test_refuses_on_non_darwin_without_force(monkeypatch, capsys):
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(sys, "argv", ["run_sc_sos_entity.py", "--dry-run"])

    def _boom(*a, **kw):
        raise AssertionError("must refuse before touching the board at all")
    monkeypatch.setattr(R, "iter_board_rows", _boom)

    rc = R.main()
    out = capsys.readouterr().out
    assert rc == 1
    assert "mac_only" in out


def test_force_overrides_the_non_darwin_refusal(monkeypatch, capsys):
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(sys, "argv", ["run_sc_sos_entity.py", "--dry-run", "--force"])
    monkeypatch.setattr(R, "iter_board_rows", lambda path: iter([]))

    rc = R.main()
    out = capsys.readouterr().out
    assert rc == 0
    assert "no candidates" not in out  # dry-run path, just an empty scan
    assert "scanned 0 board rows" in out


# --------------------------------------------------------------------------- #
# BoardLoadTooLarge / BoardLockBusy -- cache instead of losing real CAPTCHA-
# solved results (live-hit 2026-12-19: the board measured 8,262 MB, over
# BOARD_PATCH_MAX_SOURCE_MB's 2,300 MB ceiling).
# --------------------------------------------------------------------------- #

def test_board_load_too_large_caches_patches_instead_of_crashing(monkeypatch, tmp_path):
    rows = [_sc_entity_row("p1")]
    monkeypatch.setattr(R, "iter_board_rows", lambda path: iter(rows))
    monkeypatch.setattr(sys, "argv", ["run_sc_sos_entity.py"])
    monkeypatch.setattr(R, "REPO", tmp_path)

    async def _fake_enrich(listings):
        listings[0].raw["sc_sos_entity"] = {"status": "Dissolved", "distress": True}
        return {"targets": 1, "checked": 1, "found": 1, "distress": 1, "errors": 0}
    monkeypatch.setattr(R, "enrich_sc_sos_entity", _fake_enrich)
    monkeypatch.setattr(R, "board_lock", lambda *a, **kw: _NullCtx())

    def _boom(*a, **kw):
        raise R.BoardLoadTooLarge("board source is 8262 MB, over the 2300 MB ceiling")
    monkeypatch.setattr(R, "patch_existing_rows", _boom)

    rc = R.main()
    assert rc == 2
    cache_path = R._pending_cache_path(tmp_path)
    assert cache_path.exists()
    import json
    cached = json.loads(cache_path.read_text())["patches"]
    assert len(cached) == 1
    (patch,), = [cached.values()]
    assert patch["raw"]["sc_sos_entity"]["status"] == "Dissolved"


def test_board_lock_busy_also_caches_patches_instead_of_losing_them(monkeypatch, tmp_path):
    rows = [_sc_entity_row("p1")]
    monkeypatch.setattr(R, "iter_board_rows", lambda path: iter(rows))
    monkeypatch.setattr(sys, "argv", ["run_sc_sos_entity.py"])
    monkeypatch.setattr(R, "REPO", tmp_path)

    async def _fake_enrich(listings):
        listings[0].raw["sc_sos_entity"] = {"status": "Good Standing", "distress": False}
        return {"targets": 1, "checked": 1, "found": 1, "distress": 0, "errors": 0}
    monkeypatch.setattr(R, "enrich_sc_sos_entity", _fake_enrich)

    def _boom_lock(*a, **kw):
        raise R.BoardLockBusy(tmp_path / "docs", 999, "some_other_writer")
    monkeypatch.setattr(R, "board_lock", _boom_lock)

    rc = R.main()
    assert rc == 1
    assert R._pending_cache_path(tmp_path).exists()


def test_cached_patches_from_a_prior_run_are_merged_and_cleared_on_success(monkeypatch, tmp_path):
    """No fresh candidates this run, but a pending cache from an earlier
    BoardLoadTooLarge hit exists -- it must still be retried (not treated as
    'no candidates found'), and cleared once the write succeeds."""
    monkeypatch.setattr(R, "iter_board_rows", lambda path: iter([]))
    monkeypatch.setattr(sys, "argv", ["run_sc_sos_entity.py"])
    monkeypatch.setattr(R, "REPO", tmp_path)
    monkeypatch.setattr(R, "board_lock", lambda *a, **kw: _NullCtx())

    cache_path = R._pending_cache_path(tmp_path)
    R._save_pending_cache(tmp_path, {"parcel:sc:richland:oldp1":
                                      {"raw": {"sc_sos_entity": {"status": "Dissolved"}}}})
    assert cache_path.exists()

    captured = {}

    def _fake_patch(patches, summary, docs_dir):
        captured["patches"] = patches
        return {"applied": len(patches)}
    monkeypatch.setattr(R, "patch_existing_rows", _fake_patch)

    def _boom_enrich(*a, **kw):
        raise AssertionError("enrich_sc_sos_entity must not run -- no fresh candidates this run")
    monkeypatch.setattr(R, "enrich_sc_sos_entity", _boom_enrich)

    rc = R.main()
    assert rc == 0
    assert "parcel:sc:richland:oldp1" in captured["patches"]
    assert not cache_path.exists()  # cleared after a successful write
