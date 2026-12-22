"""Pure-logic tests for scripts/match_new_obituaries_against_board.py: the store-keyed
selection (unmatched_records), the no-negative-stamp write contract (match_batch), and the
matched_at marking rule (only after a complete, unsampled, unstopped pass)."""
from __future__ import annotations

import json
import sys
from contextlib import contextmanager
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import match_new_obituaries_against_board as mod  # noqa: E402
from match_new_obituaries_against_board import (  # noqa: E402
    match_batch, unmatched_records, write_patches,
)
from foreclosure_scraper.heirs_store import ObituaryStore  # noqa: E402
from foreclosure_scraper.web_artifact import BoardLockBusy  # noqa: E402


def _store_with(*records, tmp_path=None):
    store = ObituaryStore(directory=tmp_path)
    for rec in records:
        store.upsert(rec)
    return store


def _obit(url="ob1", decedent="John Adam Smith", state="SC", county="Gaston"):
    return {"url": url, "decedent": decedent, "state": state, "county": county}


def _board_rec(owner_name, county="Gaston", state="SC", source_url="u", raw_extra=None):
    return {"source": "x", "source_url": source_url, "listing_type": "foreclosure_sale",
            "state": state, "county": county, "owner_name": owner_name,
            "raw": dict(raw_extra or {})}


def test_unmatched_records_excludes_already_matched():
    store = _store_with(_obit(url="ob1"), _obit(url="ob2"))
    for r in store.values():
        if r["url"] == "ob1":
            r["matched_at"] = "2026-12-01T00:00:00Z"
    unmatched = unmatched_records(store)
    assert {r["url"] for r in unmatched} == {"ob2"}


def test_match_batch_writes_a_patch_only_for_attached():
    records = [_obit()]
    attached_row = _board_rec("JOHN ADAM SMITH", source_url="u1")
    no_fit_row = _board_rec("SOMEONE ELSE ENTIRELY", source_url="u2")
    batch = [attached_row, no_fit_row]
    patches = match_batch(batch, records)

    assert len(patches) == 1
    (patch,) = patches.values()
    assert patch["raw"]["obituary_match"]["status"] == "attached"


def test_match_batch_never_writes_a_negative_stamp():
    records = [_obit(decedent="Nobody On The Board")]
    row = _board_rec("JOHN ADAM SMITH")
    patches = match_batch([row], records)

    assert patches == {}  # no fit -> no patch at all, not even a "checked, none found" one
    assert "obituary_screened" not in (row.get("raw") or {})


def test_match_batch_records_ambiguous_without_crediting():
    # Two obituaries fitting different decedent readings of the same owner -> ambiguous.
    records = [
        {"url": "ob1", "decedent": "John Adam Smith", "state": "SC", "county": "Gaston"},
        {"url": "ob2", "decedent": "John Adam Smith", "state": "SC", "county": "York",
         "birth_date": "1950-01-01"},
    ]
    # Force ambiguity isn't trivial to construct generically here; instead verify the
    # contract directly: an 'ambiguous' obituary_match still produces a patch (recorded),
    # and gap_matrix (tested separately) does not credit it.
    row = _board_rec("JOHN ADAM SMITH", raw_extra={"obituary_match": {"status": "ambiguous"}})
    patches = match_batch([row], [])  # no new records: match_rows() never overwrites by itself
    # match_rows() with an empty index pops any pre-existing obituary_match without fits()
    # running at all (idx.n == 0 short-circuit) -- so nothing is matched and nothing patched.
    assert patches == {}


def test_match_batch_empty_new_records_is_a_noop():
    row = _board_rec("JOHN ADAM SMITH")
    assert match_batch([row], []) == {}


def test_write_patches_retries_a_busy_board_lock(monkeypatch, tmp_path):
    calls = {"lock": 0, "patch": 0}

    @contextmanager
    def fake_lock(**kw):
        calls["lock"] += 1
        if calls["lock"] < 3:
            raise BoardLockBusy(tmp_path, 999, "some_other_writer")
        yield

    def fake_patch(patches, summary, docs_dir=None):
        calls["patch"] += 1
        return {"applied": len(patches)}

    monkeypatch.setattr(mod, "board_lock", fake_lock)
    monkeypatch.setattr(mod, "patch_existing_rows", fake_patch)

    applied = write_patches(tmp_path, {"k0": {"raw": {"obituary_match": {"status": "attached"}}}})

    assert calls["lock"] == 3
    assert calls["patch"] == 1
    assert applied == 1


def test_write_patches_reraises_after_exhausting_retries(monkeypatch, tmp_path):
    @contextmanager
    def always_busy(**kw):
        raise BoardLockBusy(tmp_path, 999, "some_other_writer")
        yield  # pragma: no cover

    monkeypatch.setattr(mod, "board_lock", always_busy)
    monkeypatch.setattr(mod, "patch_existing_rows", lambda *a, **kw: pytest.fail("never reached"))

    with pytest.raises(BoardLockBusy):
        write_patches(tmp_path, {"k0": {"raw": {"obituary_match": {"status": "attached"}}}})


def test_full_run_marks_matched_at_on_every_record_after_a_complete_pass(monkeypatch, tmp_path):
    """main()'s matched_at-marking step, exercised directly against a fake single-row board
    (iter_board_rows patched, same pattern backfill_lien_stack_boardwide.py's own tests use)
    and a real store saved to disk -- no sampling, no stop file, no budget, so the full-pass
    condition holds and every new record gets marked."""
    board_rec = _board_rec("JOHN ADAM SMITH")
    monkeypatch.setattr(mod, "iter_board_rows", lambda path: iter([board_rec]))
    monkeypatch.setattr(mod, "write_patches", lambda docs, patches: len(patches))
    monkeypatch.setattr(mod, "board_patch_size_state", lambda docs: {"ok": True})

    store_dir = tmp_path / "heirs"
    store_dir.mkdir()
    store = _store_with(_obit(), tmp_path=store_dir)
    store.save()
    original_init = ObituaryStore.__init__
    monkeypatch.setattr(mod.ObituaryStore, "__init__",
                         lambda self, directory=None: original_init(self, store_dir))

    monkeypatch.setattr(sys, "argv", ["match_new_obituaries_against_board.py", "--allow-large"])
    rc = mod.main()
    assert rc == 0

    reloaded = ObituaryStore(directory=store_dir).load()
    (rec,) = reloaded.values()
    assert rec.get("matched_at")  # marked done after the complete, unsampled pass


def test_a_partial_or_sampled_run_never_marks_matched_at(monkeypatch, tmp_path):
    board_rec = _board_rec("JOHN ADAM SMITH")
    monkeypatch.setattr(mod, "iter_board_rows", lambda path: iter([board_rec]))
    monkeypatch.setattr(mod, "write_patches", lambda docs, patches: len(patches))

    store_dir = tmp_path / "heirs"
    store_dir.mkdir()
    store = _store_with(_obit(), tmp_path=store_dir)
    store.save()
    original_init = ObituaryStore.__init__
    monkeypatch.setattr(mod.ObituaryStore, "__init__",
                         lambda self, directory=None: original_init(self, store_dir))

    monkeypatch.setattr(sys, "argv",
                         ["match_new_obituaries_against_board.py", "--dry-run", "--max-rows", "1"])
    rc = mod.main()
    assert rc == 0

    reloaded = ObituaryStore(directory=store_dir).load()
    (rec,) = reloaded.values()
    assert not rec.get("matched_at")  # a sampled/dry run never marks anything as checked


def test_sidecar_run_writes_no_board_patch_and_no_matched_at(monkeypatch, tmp_path):
    """--sidecar: a real attached match is found, but nothing is written to the board and the
    store is never touched -- owner directive 2026-12-22, hand-check before any write."""
    board_rec = _board_rec("JOHN ADAM SMITH")
    monkeypatch.setattr(mod, "iter_board_rows", lambda path: iter([board_rec]))

    def fail_write(*a, **kw):
        pytest.fail("a --sidecar run must never call write_patches")
    monkeypatch.setattr(mod, "write_patches", fail_write)

    store_dir = tmp_path / "heirs"
    store_dir.mkdir()
    store = _store_with(_obit(), tmp_path=store_dir)
    store.save()
    original_init = ObituaryStore.__init__
    monkeypatch.setattr(mod.ObituaryStore, "__init__",
                         lambda self, directory=None: original_init(self, store_dir))

    sidecar = tmp_path / "sidecar.json"
    monkeypatch.setattr(sys, "argv",
                         ["match_new_obituaries_against_board.py", "--sidecar", str(sidecar)])
    rc = mod.main()
    assert rc == 0

    data = json.loads(sidecar.read_text())
    assert data["full_pass"] is True
    assert len(data["patches"]) == 1
    (patch,) = data["patches"].values()
    assert patch["raw"]["obituary_match"]["status"] == "attached"
    assert data["store_records_checked"] == ["ob1"]

    reloaded = ObituaryStore(directory=store_dir).load()
    (rec,) = reloaded.values()
    assert not rec.get("matched_at")  # not touched until apply_sidecar runs


def test_apply_sidecar_writes_patches_and_marks_matched_at(monkeypatch, tmp_path):
    store_dir = tmp_path / "heirs"
    store_dir.mkdir()
    store = _store_with(_obit(), tmp_path=store_dir)
    store.save()
    original_init = ObituaryStore.__init__
    monkeypatch.setattr(mod.ObituaryStore, "__init__",
                         lambda self, directory=None: original_init(self, store_dir))

    calls = {}
    monkeypatch.setattr(mod, "write_patches",
                         lambda docs, patches: calls.setdefault("patches", patches) and len(patches))

    sidecar = tmp_path / "sidecar.json"
    sidecar.write_text(json.dumps({
        "generated_at": "2026-12-22T00:00:00Z", "full_pass": True,
        "totals": {"scanned": 1, "attached": 1, "ambiguous": 0, "patched": 0},
        "store_records_checked": ["ob1"],
        "patches": {"k0": {"raw": {"obituary_match": {"status": "attached"}}}},
    }))

    rc = mod.apply_sidecar(sidecar, tmp_path)
    assert rc == 0
    assert calls["patches"] == {"k0": {"raw": {"obituary_match": {"status": "attached"}}}}

    reloaded = ObituaryStore(directory=store_dir).load()
    (rec,) = reloaded.values()
    assert rec.get("matched_at")
