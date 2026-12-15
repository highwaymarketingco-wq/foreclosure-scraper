"""scripts/sqft_backfill.py's streamed rewrite (2026-12-14).

Nothing here touches the real board or makes a network call: enrich_assessor_card,
board_lock and patch_existing_rows are all replaced with recorders/stubs, and
iter_board_rows_with_detail is patched to skip the lazy-detail sidecar merge (no
test row needs comps/vision data) so a plain temp board works without also writing
an index-aligned sidecar file beside it.
"""
from __future__ import annotations

import gzip
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import sqft_backfill as sb  # noqa: E402

from foreclosure_scraper.models import Listing, ListingType, PropertyKind  # noqa: E402


def _write_board(docs: Path, rows: list[dict]) -> None:
    docs.mkdir(parents=True, exist_ok=True)
    with gzip.open(docs / "listings.json.gz", "wt", encoding="utf-8") as f:
        json.dump(rows, f)


def _row(parcel="P1", county="Rutherford", state="NC", kind="single_family",
         living_sqft=None, living_sqft_estimated=False, latitude=35.1, longitude=-81.9,
         source="rutherford_tax", raw=None) -> dict:
    return {
        "source": source, "source_url": f"https://example.com/{parcel}",
        "listing_type": "tax_lien", "state": state, "county": county,
        "owner_name": "DOE JOHN", "parcel_id": parcel, "street_address": "1 Main St",
        "property_kind": kind, "living_sqft": living_sqft,
        "living_sqft_estimated": living_sqft_estimated,
        "year_built": None, "bedrooms": None, "bathrooms": None,
        "market_value": None, "assessed_value": None,
        "latitude": latitude, "longitude": longitude, "raw": raw if raw is not None else {},
    }


def _listing(**kw) -> Listing:
    row = _row(**kw)
    row["listing_type"] = ListingType.TAX_LIEN
    row["property_kind"] = PropertyKind(row["property_kind"])
    return Listing(**row)


@pytest.fixture(autouse=True)
def _skip_lazy_detail(monkeypatch):
    """No test board here carries an index-aligned detail sidecar; the real
    board always does, so this is a test-only simplification, not a behavior
    change. Delegates straight to the real iter_board_rows."""
    monkeypatch.setattr(sb, "iter_board_rows_with_detail", lambda path, keys=(): sb.iter_board_rows(path))


def _allow_board(monkeypatch, tmp_path):
    docs = tmp_path / "docs"
    written = []

    def fake_lock(*a, **kw):
        import contextlib
        return contextlib.nullcontext()
    monkeypatch.setattr(sb, "board_lock", fake_lock)

    def fake_patch(patches, summary, docs_dir=None):
        written.append((patches, summary, docs_dir))
        return {"applied": len(patches)}
    monkeypatch.setattr(sb, "patch_existing_rows", fake_patch)
    return docs, written


# ---- _eligible (dry-run display only) --------------------------------------

def test_eligible_excludes_land():
    assert sb._eligible(_row(kind="land", living_sqft=None)) is False


def test_eligible_true_for_missing_sqft():
    assert sb._eligible(_row(living_sqft=None)) is True


def test_eligible_true_for_estimated_sqft():
    assert sb._eligible(_row(living_sqft=1200, living_sqft_estimated=True)) is True


def test_eligible_false_for_true_sqft():
    assert sb._eligible(_row(living_sqft=1200, living_sqft_estimated=False)) is False


# ---- _snapshot / _diff_patch -------------------------------------------------

def test_diff_patch_none_when_nothing_changed():
    li = _listing()
    before = sb._snapshot(li)
    assert sb._diff_patch(li, before) is None


def test_diff_patch_captures_top_level_and_raw_changes():
    li = _listing(living_sqft=900, living_sqft_estimated=True)
    before = sb._snapshot(li)
    li.living_sqft = 1500
    li.living_sqft_estimated = False
    li.raw["assessor_card"] = {"source_url": "https://example.com/card"}
    patch = sb._diff_patch(li, before)
    assert patch["living_sqft"] == 1500
    assert patch["living_sqft_estimated"] is False
    assert patch["raw"] == {"assessor_card": {"source_url": "https://example.com/card"}}


def test_diff_patch_ignores_raw_keys_outside_raw_writes():
    li = _listing()
    before = sb._snapshot(li)
    li.raw["unrelated_key"] = "untouched by this script, must not leak into a patch"
    assert sb._diff_patch(li, before) is None


# ---- main(): the real eligibility gate pre-filters, not the loose _eligible ---

def test_apply_only_promotes_rows_the_real_gate_accepts(tmp_path, monkeypatch, capsys):
    docs, written = _allow_board(monkeypatch, tmp_path)
    rows = [
        _row(parcel="P1", county="Rutherford", living_sqft=None),             # eligible: covered county, missing sqft
        _row(parcel="P2", county="Rutherford", living_sqft=1200,
             living_sqft_estimated=False),                                    # NOT eligible: already true sqft
        _row(parcel="P3", county="NotCovered", living_sqft=None),             # NOT eligible: no adapter
        _row(parcel="P4", county="Rutherford", kind="land", living_sqft=None),  # NOT eligible: no structure
    ]
    _write_board(docs, rows)
    monkeypatch.setattr(sb, "_adapters", lambda: {("NC", "Rutherford"): object()})
    monkeypatch.setattr(sb, "_eligible_grades", lambda: {""})

    captured = {}

    def fake_enrich(targets, shared_points=None):
        captured["targets"] = list(targets)
        captured["shared_points"] = shared_points
        return {"filled_sqft": 0}
    monkeypatch.setattr(sb, "enrich_assessor_card", fake_enrich)

    monkeypatch.setattr(sys, "argv", ["sqft_backfill.py", "--max", "50"])
    monkeypatch.setattr(sb, "REPO", tmp_path)
    monkeypatch.setattr(sb, "DOCS", "docs")
    rc = sb.main()

    assert rc == 0
    assert [li.parcel_id for li in captured["targets"]] == ["P1"]
    assert not written  # enrich_assessor_card did nothing, so nothing changed to patch


def test_shared_points_is_computed_from_the_whole_board_not_the_eligible_subset(
        tmp_path, monkeypatch):
    """The whole point of the shared_points override: a point 8+ rows share
    board-wide, where only 1 of them is also sqft-eligible, must still be
    detected -- which recomputing from just the eligible subset could not do."""
    docs, written = _allow_board(monkeypatch, tmp_path)
    shared_point = (35.5, -82.5)
    rows = [_row(parcel=f"P{i}", county="Rutherford", living_sqft=1200,
                 living_sqft_estimated=False, latitude=shared_point[0],
                 longitude=shared_point[1])
            for i in range(8)]  # 8 rows at the SAME point, none sqft-eligible
    rows.append(_row(parcel="P_target", county="Rutherford", living_sqft=None,
                      latitude=shared_point[0], longitude=shared_point[1]))
    _write_board(docs, rows)
    monkeypatch.setattr(sb, "_adapters", lambda: {("NC", "Rutherford"): object()})
    monkeypatch.setattr(sb, "_eligible_grades", lambda: {""})

    captured = {}

    def fake_enrich(targets, shared_points=None):
        captured["shared_points"] = shared_points
        return {}
    monkeypatch.setattr(sb, "enrich_assessor_card", fake_enrich)

    monkeypatch.setattr(sys, "argv", ["sqft_backfill.py"])
    monkeypatch.setattr(sb, "REPO", tmp_path)
    monkeypatch.setattr(sb, "DOCS", "docs")
    sb.main()

    assert shared_point in captured["shared_points"]


def test_nothing_eligible_does_not_touch_the_board(tmp_path, monkeypatch):
    docs, written = _allow_board(monkeypatch, tmp_path)
    _write_board(docs, [_row(parcel="P1", county="NotCovered", living_sqft=None)])
    monkeypatch.setattr(sb, "_adapters", lambda: {("NC", "Rutherford"): object()})
    monkeypatch.setattr(sb, "_eligible_grades", lambda: {""})

    def boom(*a, **kw):
        raise AssertionError("enrich_assessor_card must not run with nothing eligible")
    monkeypatch.setattr(sb, "enrich_assessor_card", boom)

    monkeypatch.setattr(sys, "argv", ["sqft_backfill.py"])
    monkeypatch.setattr(sb, "REPO", tmp_path)
    monkeypatch.setattr(sb, "DOCS", "docs")
    rc = sb.main()

    assert rc == 0
    assert not written


def test_apply_builds_a_patch_only_for_what_enrich_assessor_card_actually_changed(
        tmp_path, monkeypatch):
    docs, written = _allow_board(monkeypatch, tmp_path)
    _write_board(docs, [_row(parcel="P1", county="Rutherford",
                              living_sqft=900, living_sqft_estimated=True)])
    monkeypatch.setattr(sb, "_adapters", lambda: {("NC", "Rutherford"): object()})
    monkeypatch.setattr(sb, "_eligible_grades", lambda: {""})

    def fake_enrich(targets, shared_points=None):
        li = targets[0]
        li.living_sqft = 1800
        li.living_sqft_estimated = False
        li.raw["assessor_card"] = {"source_url": "https://example.com/card"}
        return {"filled_sqft": 1}
    monkeypatch.setattr(sb, "enrich_assessor_card", fake_enrich)
    # vcalc.compute/vgrade.grade run for real on the touched lead inside main();
    # stub both so this test exercises only this script's own patch-building.
    monkeypatch.setattr(sb.vcalc, "compute", lambda li: object())
    monkeypatch.setattr(sb.vgrade, "grade", lambda li, c: object())
    monkeypatch.setattr(sb.vcalc, "to_dict", lambda c: {"arv": 123})
    monkeypatch.setattr(sb.vgrade, "to_dict", lambda g: {"overall": "B"})

    monkeypatch.setattr(sys, "argv", ["sqft_backfill.py"])
    monkeypatch.setattr(sb, "REPO", tmp_path)
    monkeypatch.setattr(sb, "DOCS", "docs")
    rc = sb.main()

    assert rc == 0
    assert len(written) == 1
    patches, summary, docs_dir = written[0]
    assert len(patches) == 1
    (patch,) = patches.values()
    assert patch["living_sqft"] == 1800
    assert patch["living_sqft_estimated"] is False
    assert patch["raw"]["assessor_card"] == {"source_url": "https://example.com/card"}
    assert patch["raw"]["calc"] == {"arv": 123}
    assert patch["raw"]["grade"] == {"overall": "B"}
    assert "true-sqft 0 -> 1" in summary["notes"]


def test_a_key_collision_in_the_eligible_subset_skips_both_rows(tmp_path, monkeypatch):
    """Same safety net as every other streamed fix today: two rows that collide
    on dedupe_key() are both left unpatched rather than guessing which is which."""
    docs, written = _allow_board(monkeypatch, tmp_path)
    row_a = _row(parcel="P1", county="Rutherford", living_sqft=None,
                 source="dup_source")
    row_b = dict(row_a)
    row_b["street_address"] = "1 Main St"  # identical identity fields -> same dedupe_key
    _write_board(docs, [row_a, row_b])
    monkeypatch.setattr(sb, "_adapters", lambda: {("NC", "Rutherford"): object()})
    monkeypatch.setattr(sb, "_eligible_grades", lambda: {""})

    def fake_enrich(targets, shared_points=None):
        for li in targets:
            li.living_sqft = 1500
            li.living_sqft_estimated = False
        return {}
    monkeypatch.setattr(sb, "enrich_assessor_card", fake_enrich)

    monkeypatch.setattr(sys, "argv", ["sqft_backfill.py"])
    monkeypatch.setattr(sb, "REPO", tmp_path)
    monkeypatch.setattr(sb, "DOCS", "docs")
    rc = sb.main()

    assert rc == 0
    assert not written  # both targets shared a key -> neither patched


def test_board_lock_wraps_only_enrich_regrade_and_the_patch_call(tmp_path, monkeypatch):
    """The two streaming passes that decide the eligible subset need no exclusive
    board access -- only enrich_assessor_card + the re-grade + the patch call do."""
    docs = tmp_path / "docs"
    rows = [_row(parcel="P1", county="Rutherford", living_sqft=None)]
    _write_board(docs, rows)
    monkeypatch.setattr(sb, "_adapters", lambda: {("NC", "Rutherford"): object()})
    monkeypatch.setattr(sb, "_eligible_grades", lambda: {""})

    calls = []

    class _Lock:
        def __enter__(self):
            calls.append("enter")
            return self
        def __exit__(self, *a):
            calls.append("exit")
            return False
    monkeypatch.setattr(sb, "board_lock", lambda *a, **kw: _Lock())
    monkeypatch.setattr(sb, "patch_existing_rows", lambda *a, **kw: {"applied": 0})
    monkeypatch.setattr(sb, "enrich_assessor_card", lambda targets, shared_points=None: calls.append("enrich") or {})

    monkeypatch.setattr(sys, "argv", ["sqft_backfill.py"])
    monkeypatch.setattr(sb, "REPO", tmp_path)
    monkeypatch.setattr(sb, "DOCS", "docs")
    sb.main()

    assert calls == ["enter", "enrich", "exit"]
