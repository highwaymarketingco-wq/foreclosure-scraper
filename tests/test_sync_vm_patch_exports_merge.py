"""scripts/sync_vm_patch_exports.py --merge: replaying many VM export files in one board write
must land exactly the rows that replaying them one file at a time would."""
from __future__ import annotations

import importlib.util
import shutil
from pathlib import Path

import pytest

from foreclosure_scraper import board_db
from foreclosure_scraper import web_artifact as wa
from foreclosure_scraper.models import Listing, ListingType


def _load_sync():
    path = Path(__file__).resolve().parents[1] / "scripts" / "sync_vm_patch_exports.py"
    spec = importlib.util.spec_from_file_location("sync_vm_patch_exports_merge", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


sync = _load_sync()


def _lead(i: int, **kw) -> Listing:
    base = dict(source="src", source_url=f"https://example.test/u{i}",
                listing_type=ListingType.FORECLOSURE_SALE, state="SC", county="Greenville",
                street_address=f"{i + 1} Main St", zip_code="29601",
                raw={"grade": {"overall": "B"}, "comps": [{"addr": f"{i + 1} Elm St"}]})
    base.update(kw)
    return Listing(**base)


def _key(i: int) -> str:
    return _lead(i).dedupe_key()


def _rows(docs: Path) -> list[dict]:
    return list(wa._iter_board_records(docs, files_only=True))


@pytest.fixture
def two_boards(tmp_path, monkeypatch):
    monkeypatch.delenv(board_db.ENV, raising=False)
    monkeypatch.delenv("PATCH_EXPORT_DIR", raising=False)
    board_db._BOUND_CACHE.clear()
    wa._LOAD_STAMPS.clear()
    one = tmp_path / "one" / "docs"
    one.mkdir(parents=True)
    wa.write_artifact([_lead(i) for i in range(5)], {"notes": "seed"}, docs_dir=one)
    merged = tmp_path / "merged" / "docs"
    shutil.copytree(one, merged)
    return one, merged


def _replay_both(two_boards, files):
    one, merged = two_boards
    items = [(f"{n}_x.json", {"patches": p, "host": "vm3"}) for n, p in enumerate(files)]
    for name, payload in items:
        sync.apply_export(payload, one, name)
    batches = sync.merge_payloads(items)
    for name, payload in batches:
        sync.apply_export(payload, merged, name)
    return batches


def test_merged_replay_lands_the_same_rows_as_one_file_at_a_time(two_boards):
    files = [
        {_key(1): {"living_sqft": 1200, "raw": {"comps": [{"addr": "a"}], "comps_tight": 1}}},
        {_key(1): {"living_sqft": 1300, "raw": {"comps_tight": 2}},
         _key(2): {"raw": {"comps": []}}},
        {_key(3): {"raw": None, "year_built": 1999},
         "addr:nowhere|00000": {"living_sqft": 1}},
        {_key(1): {"raw": {"grade": {"overall": "A"}}}},
    ]
    batches = _replay_both(two_boards, files)
    assert len(batches) == 1
    one, merged = two_boards
    assert _rows(merged) == _rows(one)
    row1 = next(r for r in _rows(merged) if r["source_url"].endswith("/u1"))
    assert row1["living_sqft"] == 1300
    assert row1["raw"]["comps_tight"] == 2 and row1["raw"]["comps"] == [{"addr": "a"}]
    assert row1["raw"]["grade"] == {"overall": "A"}


def test_a_file_that_rekeys_rows_is_replayed_alone_in_order(two_boards):
    files = [
        {_key(1): {"living_sqft": 900}},
        {_key(2): {"parcel_id": "G-0002"}},           # re-keys row 2
        {_key(2): {"living_sqft": 5000}},             # old key: no longer matches, either way
        {_key(3): {"living_sqft": 700}},
    ]
    batches = _replay_both(two_boards, files)
    assert [n.split("_")[0] for n, _ in batches][:2] == ["0", "1"]
    assert len(batches) == 3
    one, merged = two_boards
    assert _rows(merged) == _rows(one)
    row2 = next(r for r in _rows(merged) if r["source_url"].endswith("/u2"))
    assert row2["parcel_id"] == "G-0002" and row2.get("living_sqft") != 5000


def test_merge_never_mutates_the_pulled_payloads():
    a = {_key(1): {"raw": {"x": 1}}}
    b = {_key(1): {"raw": {"y": 2}}}
    items = [("0.json", {"patches": a}), ("1.json", {"patches": b})]
    [(_, merged)] = sync.merge_payloads(items)
    assert merged["patches"][_key(1)]["raw"] == {"x": 1, "y": 2}
    assert a == {_key(1): {"raw": {"x": 1}}} and b == {_key(1): {"raw": {"y": 2}}}


def test_a_stop_file_pauses_the_run_before_any_vm_contact(tmp_path, monkeypatch, capsys):
    """var/vm_patch_sync.stop: the cron run exits 0 without listing, pulling or replaying."""
    import sys
    stop = tmp_path / "var" / "vm_patch_sync.stop"
    stop.parent.mkdir(parents=True)
    stop.write_text("record-id step")
    monkeypatch.setattr(sync, "STOP_FILE", stop)

    def boom(*a, **k):
        raise AssertionError("the VM was contacted while paused")

    monkeypatch.setattr(sync, "list_vm_exports", boom)
    monkeypatch.setattr(sys, "argv", ["sync_vm_patch_exports.py", "--vm-host", "opc@x"])
    assert sync.main() == 0
    assert "paused" in capsys.readouterr().out
    stop.unlink()
    with pytest.raises(AssertionError, match="contacted"):
        sync.main()                      # without the file the run goes on to the VM
