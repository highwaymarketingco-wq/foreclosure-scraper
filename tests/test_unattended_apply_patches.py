"""scripts/unattended_apply_patches.py -- self-locking (2026-12-21).

Previously this script had no board_lock() of its own at all: it was one of the
"54 board-writing scripts [that] never took the lock themselves" board_lock.sh's
own header describes, and depended entirely on being run under
scripts/with_board_lock.sh for both the lock and the token patch_existing_rows()
fences on. Dropping that outer wrapper (scripts/unattended_vm2_loop.sh no longer
wraps it) required giving the script its own board_lock() call first.

Covers:
  1. main() applies patches correctly with no external lock pre-held -- the
     wrapper is no longer required for the fence to be satisfied.
  2. The lock it takes is real, not a no-op: a live EXTERNAL holder of the same
     lock blocks it (BoardLockBusy), proving main() actually calls board_lock().
  3. On a BOARD_DB-routed root it takes the cheap SHARED path (no mutex
     directory created) -- same as every other ordinary patch_existing_rows()
     caller migrated in this change.
"""
from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path

import pytest

from foreclosure_scraper import board_db
from foreclosure_scraper import web_artifact as wa
from foreclosure_scraper.models import Listing, ListingType
from foreclosure_scraper.web_artifact import (
    BoardLockBusy,
    board_lock,
    board_lock_dir,
    load_board,
    write_artifact,
)

REPO = Path(__file__).resolve().parent.parent


def _script():
    spec = importlib.util.spec_from_file_location(
        "unattended_apply_patches", REPO / "scripts" / "unattended_apply_patches.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _lead(i: int, parcel_id: str) -> Listing:
    return Listing(source="counties_sc.greenville_delinquent_tax", source_url=f"u{i}",
                   listing_type=ListingType.FORECLOSURE_SALE, state="SC", county="Greenville",
                   parcel_id=parcel_id, street_address=f"{i} Main St", raw={})


def _seed(docs: Path) -> tuple[str, str]:
    """Returns (parcel_id, dedupe_key) -- patches.json is keyed by dedupe_key()
    (patch_existing_rows()'s own identity contract), not the raw parcel_id."""
    wa._LOAD_STAMPS.clear()
    lead = _lead(0, "G-1001")
    write_artifact([lead], {"notes": "seed"}, docs_dir=docs)
    return lead.parcel_id, lead.dedupe_key()


def test_main_applies_with_no_external_lock_held(tmp_path):
    repo = tmp_path / "repo"
    docs = repo / "docs"
    parcel_id, key = _seed(docs)
    patches_path = tmp_path / "patches.json"
    patches_path.write_text(json.dumps({key: {"market_value": 250000}}))

    mod = _script()
    stats = mod.main(patches_path, "unattended_vm2_test", repo=repo)
    assert stats["applied"] == 1, stats

    wa._LOAD_STAMPS.clear()
    listings = load_board(docs)
    patched = next(li for li in listings if li.parcel_id == parcel_id)
    assert patched.market_value == 250000


def test_main_is_actually_locked_an_external_holder_blocks_it(tmp_path):
    repo = tmp_path / "repo"
    docs = repo / "docs"
    _parcel_id, key = _seed(docs)
    patches_path = tmp_path / "patches.json"
    patches_path.write_text(json.dumps({key: {"market_value": 250000}}))

    mod = _script()
    with board_lock(repo, owner="external_holder", exclusive=True):
        # Simulate a genuinely separate process: within THIS process, board_lock()'s
        # own inherited-lock fast path would otherwise let main()'s nested call
        # through via the env var the `with` above just exported.
        held = os.environ.pop(wa.BOARD_LOCK_ENV)
        try:
            with pytest.raises(BoardLockBusy):
                mod.main(patches_path, "unattended_vm2_test", repo=repo, wait=1)
        finally:
            os.environ[wa.BOARD_LOCK_ENV] = held


def test_main_takes_the_shared_path_on_a_routed_board(tmp_path, monkeypatch):
    monkeypatch.delenv(board_db.ENV, raising=False)
    board_db._BOUND_CACHE.clear()
    board_db._SEEN_SEQ.clear()
    repo = tmp_path / "repo"
    docs = repo / "docs"
    _parcel_id, key = _seed(docs)
    db = tmp_path / "board.db"
    monkeypatch.setenv(board_db.ENV, str(db))
    board_db.import_from_docs(docs, db)
    assert board_db.routes(docs)

    patches_path = tmp_path / "patches.json"
    patches_path.write_text(json.dumps({key: {"market_value": 250000}}))

    mod = _script()
    stats = mod.main(patches_path, "unattended_vm2_test", repo=repo)
    assert stats["applied"] == 1, stats
    assert not board_lock_dir(repo).exists(), (
        "an ordinary routed caller must take the SHARED path, never the real mutex"
    )
