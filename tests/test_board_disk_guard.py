"""Disk preflight guard, added 2026-12-16 after a VM hit 100%/244MB free from a single
write running ALONE, zero queue contention -- not a concurrency problem, a peak-footprint
one: the old board, a backup copy (when BOARD_BACKUP_KEEP>0), and the growing new tmp
file all coexist on disk until os.replace() swaps the new file in. These tests cover the
new refuse-cleanly-upfront behavior in _count_guard_and_backup (shared by write_artifact,
append_new_rows, patch_existing_rows) and the two bare direct-writer scripts that have no
backup/count guard at all: flood_zone_batch.py and enrich_zip_codes.py.
"""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from foreclosure_scraper import web_artifact
from foreclosure_scraper.models import Listing

REPO = Path(__file__).resolve().parent.parent


def _rows(n: int) -> list[Listing]:
    return [
        Listing(source="t.x", source_url="http://x", street_address=f"{i} Main St",
                county="Greenville", state="SC")
        for i in range(n)
    ]


def _free_reporting(free: int):
    return lambda path: SimpleNamespace(total=max(free, 0) + (1 << 34), used=0, free=free)


@pytest.fixture
def docs(tmp_path):
    d = tmp_path / "docs"
    d.mkdir(parents=True)
    (d / "listings.json").write_text(json.dumps([{"source": "t", "source_url": "u"}] * 10))
    return d


def _highwater(docs, count: int) -> None:
    (docs / "board_highwater.json").write_text(json.dumps({"count": count}))


def _write(docs, n: int, off_footprint: int = 0):
    return web_artifact.write_artifact(
        _rows(n),
        {"total": n, "off_footprint_removed": off_footprint},
        docs_dir=docs,
    )


def _need(docs, multiplier: int) -> int:
    size = (docs / "listings.json").stat().st_size
    return size * multiplier + (1 << 30)


def test_disk_guard_blocks_when_free_space_too_low(docs, monkeypatch):
    """Backups on (the default): need is 3x the current board -- old file, backup copy,
    growing new tmp file all overlapping -- plus 1GiB headroom."""
    _highwater(docs, 10)
    need = _need(docs, multiplier=3)
    monkeypatch.setattr(web_artifact.shutil, "disk_usage", _free_reporting(need - 1))
    with pytest.raises(RuntimeError, match="DISK GUARD"):
        _write(docs, 10)


def test_disk_guard_allows_when_free_space_sufficient(docs, monkeypatch):
    _highwater(docs, 10)
    need = _need(docs, multiplier=3)
    monkeypatch.setattr(web_artifact.shutil, "disk_usage", _free_reporting(need + 1))
    _write(docs, 10)
    assert (docs / "listings.json").exists()


def test_disk_guard_uses_lower_multiplier_when_backups_disabled(docs, monkeypatch):
    """BOARD_BACKUP_KEEP is read into the module-level _BACKUP_KEEP once at import time
    (see e0f8e964's own lesson about env vars not reaching already-running code) -- so the
    only way to exercise the 0 path in a test is to patch the module attribute directly,
    not os.environ."""
    _highwater(docs, 10)
    monkeypatch.setattr(web_artifact, "_BACKUP_KEEP", 0)
    need_2x = _need(docs, multiplier=2)
    need_3x = _need(docs, multiplier=3)
    assert need_2x < need_3x
    # Enough for the 2x (backups-off) requirement but NOT the 3x (backups-on) one --
    # proves the lower multiplier is actually in effect, not just "disk is plentiful".
    monkeypatch.setattr(web_artifact.shutil, "disk_usage", _free_reporting(need_2x + 1))
    _write(docs, 10)
    assert (docs / "listings.json").exists()


def test_disk_guard_skips_on_first_write_with_no_existing_board(tmp_path, monkeypatch):
    """Nothing to overlap with yet -- the guard must not block a first write even if disk
    genuinely is almost full, same as the count guard skipping on a first run."""
    docs = tmp_path / "docs"
    docs.mkdir(parents=True)
    monkeypatch.setattr(web_artifact.shutil, "disk_usage", _free_reporting(1))
    _write(docs, 5)
    assert (docs / "listings.json").exists()


def test_disk_guard_does_not_block_when_disk_usage_check_fails(docs, monkeypatch):
    """A guard failing to run is not license to fail the whole write -- same philosophy as
    the existing backup-failure handling a few lines below this one in the real function."""
    _highwater(docs, 10)

    def _raise(path):
        raise OSError("disk_usage unavailable")

    monkeypatch.setattr(web_artifact.shutil, "disk_usage", _raise)
    _write(docs, 10)
    assert (docs / "listings.json").exists()


def _load_script(name: str, relpath: str):
    spec = importlib.util.spec_from_file_location(name, REPO / relpath)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


FZB = _load_script("flood_zone_batch_disk_guard_test", "scripts/flood_zone_batch.py")
EZC = _load_script("enrich_zip_codes_disk_guard_test", "scripts/enrich_zip_codes.py")


def test_flood_zone_batch_blocks_on_low_disk_with_existing_board(tmp_path, monkeypatch):
    board = tmp_path / "listings.json"
    board.write_text("[]")
    monkeypatch.setattr(FZB, "BOARD", board)
    need = board.stat().st_size * 2 + (1 << 30)
    monkeypatch.setattr(FZB.shutil, "disk_usage", _free_reporting(need - 1))
    with pytest.raises(RuntimeError, match="DISK GUARD"):
        FZB.stream_save([{"id": 1}])
    assert board.read_text() == "[]"  # untouched -- refused before opening the tmp file


def test_flood_zone_batch_does_not_block_with_no_existing_board(tmp_path, monkeypatch):
    board = tmp_path / "listings.json"  # does not exist yet
    monkeypatch.setattr(FZB, "BOARD", board)
    monkeypatch.setattr(FZB.shutil, "disk_usage", _free_reporting(1))
    monkeypatch.setattr(web_artifact, "reseal_board", lambda *a, **k: None)
    FZB.stream_save([{"id": 1}])
    assert board.exists()


def test_enrich_zip_codes_blocks_on_low_disk_with_existing_board(tmp_path, monkeypatch):
    board = tmp_path / "listings.json"
    board.write_text("[]")
    need = board.stat().st_size * 2 + (1 << 30)
    monkeypatch.setattr(EZC.shutil, "disk_usage", _free_reporting(need - 1))
    with pytest.raises(RuntimeError, match="DISK GUARD"):
        EZC.stream_save([{"id": 1}], board, tmp_path / "listings.json.gz")
    assert board.read_text() == "[]"


def test_enrich_zip_codes_does_not_block_with_no_existing_board(tmp_path, monkeypatch):
    board = tmp_path / "listings.json"  # does not exist yet
    monkeypatch.setattr(EZC.shutil, "disk_usage", _free_reporting(1))
    monkeypatch.setattr(web_artifact, "reseal_board", lambda *a, **k: None)
    EZC.stream_save([{"id": 1}], board, tmp_path / "listings.json.gz")
    assert board.exists()
