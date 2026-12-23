"""The deed-chain backfill saves a refreshed value only when it changed (VM1, 2026-12-21:
93% of its patches wrote back what the row already had)."""
from __future__ import annotations

import contextlib
import importlib.util
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent


def _rows():
    def row(i, chain):
        raw = {"deed_chain": chain} if chain is not None else {}
        return {"state": "NC", "county": "Wake", "parcel_id": f"10{i}", "source": "s",
                "source_url": f"https://x/{i}", "listing_type": "tax_lien", "raw": raw}
    return [row(1, {"n_deeds": 2, "last": "2020-01-01"}),      # same after the pass
            row(2, {"n_deeds": 2, "last": "2020-01-01"}),      # changes
            row(3, None),                                      # gains a value
            row(4, {"n_deeds": 1, "last": "2019-05-05"})]      # loses its value


def _run(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location(
        "deed_chain_v2_changes", REPO / "scripts" / "backfill_deed_chain_v2.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    saved = {}

    def fake_enrich(listings, shared_pts=None):
        for li in listings:
            if li.parcel_id == "101":          # rebuilt, key order differs, same content
                li.raw["deed_chain"] = {"last": "2020-01-01", "n_deeds": 2}
            elif li.parcel_id == "102":
                li.raw["deed_chain"] = {"n_deeds": 3, "last": "2026-11-30"}
            elif li.parcel_id == "103":
                li.raw["deed_chain"] = {"n_deeds": 1, "last": "2024-02-02"}
            elif li.parcel_id == "104":
                li.raw.pop("deed_chain", None)

    def fake_patch(patches, summary, docs_dir=None):
        saved.update(patches)
        return {"applied": len(patches)}

    monkeypatch.setattr(mod, "REPO", tmp_path)
    monkeypatch.setattr(mod, "_RESUME_FILE", tmp_path / "resume.json")
    monkeypatch.setattr(mod, "iter_board_rows", lambda _p: iter(_rows()))
    monkeypatch.setattr(mod, "enrich_deed_chain", fake_enrich)
    monkeypatch.setattr(mod, "patch_existing_rows", fake_patch)
    monkeypatch.setattr(mod, "board_lock", lambda *a, **k: contextlib.nullcontext())
    monkeypatch.setattr(mod, "board_patch_size_state", lambda _d: {"ok": True, "reason": ""})
    monkeypatch.setattr("sys.argv", ["backfill_deed_chain_v2.py", "--skip-rows", "0"])
    assert mod.main() == 0
    return {k.rsplit(":", 1)[-1]: v["raw"]["deed_chain"] for k, v in saved.items()}


def test_unchanged_value_is_not_saved_again(tmp_path, monkeypatch):
    saved = _run(tmp_path, monkeypatch)
    assert "101" not in saved


def test_changed_new_and_cleared_values_are_saved(tmp_path, monkeypatch):
    saved = _run(tmp_path, monkeypatch)
    assert saved == {"102": {"n_deeds": 3, "last": "2026-11-30"},
                     "103": {"n_deeds": 1, "last": "2024-02-02"},
                     "104": None}


def _run_shared(tmp_path, monkeypatch, chains_now):
    """Two board rows hold key parcel 201 and two hold 202; chains_now maps source_url -> the
    chain the enricher gives that row."""
    spec = importlib.util.spec_from_file_location(
        "deed_chain_v2_shared", REPO / "scripts" / "backfill_deed_chain_v2.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    old = {"n_deeds": 1, "last": "2019-05-05"}
    rows = [{"state": "NC", "county": "Wake", "parcel_id": pid, "source": "s", "source_url": u,
             "listing_type": "tax_lien", "raw": {"deed_chain": dict(old)}}
            for pid, u in (("201", "a"), ("201", "b"), ("202", "c"), ("202", "d"))]
    saved = {}

    def fake_enrich(listings, shared_pts=None):
        for li in listings:
            li.raw["deed_chain"] = chains_now[li.source_url]

    def fake_patch(patches, summary, docs_dir=None):
        saved.update(patches)
        return {"applied": 2 * len(patches)}
    monkeypatch.setattr(mod, "REPO", tmp_path)
    monkeypatch.setattr(mod, "_RESUME_FILE", tmp_path / "resume.json")
    monkeypatch.setattr(mod, "iter_board_rows", lambda _p: iter([dict(r, raw=dict(r["raw"])) for r in rows]))
    monkeypatch.setattr(mod, "enrich_deed_chain", fake_enrich)
    monkeypatch.setattr(mod, "patch_existing_rows", fake_patch)
    monkeypatch.setattr(mod, "board_lock", lambda *a, **k: contextlib.nullcontext())
    monkeypatch.setattr(mod, "board_patch_size_state", lambda _d: {"ok": True, "reason": ""})
    monkeypatch.setattr("sys.argv", ["backfill_deed_chain_v2.py", "--skip-rows", "0", "--batch-size", "1"])
    assert mod.main() == 0
    return saved


def test_rows_sharing_a_key_that_disagree_are_not_written_over_each_other(tmp_path, monkeypatch):
    new = {"n_deeds": 3, "last": "2026-11-30"}
    saved = _run_shared(tmp_path, monkeypatch, {"a": new, "b": {"n_deeds": 9, "last": "2001-01-01"},
                                                "c": new, "d": dict(new)})
    # 201: its two rows came out different, so neither is saved (VM1 saved one over the other
    # on every pass). 202: both rows agree on a changed value, saved once.
    assert len(saved) == 1
    (key, patch), = saved.items()
    assert key.endswith("202") and patch["raw"]["deed_chain"] == new


def test_rows_sharing_a_key_that_already_hold_the_value_are_not_saved(tmp_path, monkeypatch):
    old = {"last": "2019-05-05", "n_deeds": 1}
    assert _run_shared(tmp_path, monkeypatch, {u: dict(old) for u in "abcd"}) == {}
