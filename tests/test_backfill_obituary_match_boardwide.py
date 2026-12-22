"""Pure-logic tests for scripts/backfill_obituary_match_boardwide.py's screen_listings(): the
covered-county eligibility gate and the obituary_screened + obituary_match stamping contract,
independent of board I/O or match_rows()'s own name/county/date matching rules (those are
covered by enrichment_obituary_match.py's real behavior, exercised here only through real
ObituaryStore + match_rows() calls, not mocked)."""
from __future__ import annotations

import sys
from contextlib import contextmanager
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import backfill_obituary_match_boardwide as mod  # noqa: E402
from backfill_obituary_match_boardwide import (  # noqa: E402
    _already_screened, _covered_counties, _is_eligible, process_chunk, screen_listings,
)
from foreclosure_scraper.heirs_store import ObituaryStore  # noqa: E402
from foreclosure_scraper.models import Listing, ListingType  # noqa: E402
from foreclosure_scraper.web_artifact import (  # noqa: E402
    BoardLockBusy, patch_existing_rows, write_artifact,
)


def _store_with(*records, tmp_path=None):
    store = ObituaryStore(directory=tmp_path)
    for rec in records:
        store.upsert(rec)
    return store


def _obit(url="ob1", decedent="John Adam Smith", state="SC", county="Gaston"):
    return {"url": url, "decedent": decedent, "state": state, "county": county}


def _subject(owner_name, county="Gaston", state="SC", raw_extra=None):
    return Listing(source="x", source_url="u", listing_type=ListingType.FORECLOSURE_SALE,
                   state=state, county=county, owner_name=owner_name, raw=dict(raw_extra or {}))


def _keys(listings):
    return {id(li): f"k{i}" for i, li in enumerate(listings)}


def test_covered_counties_derived_from_store_records():
    store = _store_with(_obit(county="Gaston"), _obit(url="ob2", county="York"))
    assert _covered_counties(store) == {("SC", "Gaston"), ("SC", "York")}


def test_is_eligible_only_for_covered_county():
    covered = {("SC", "Gaston")}
    assert _is_eligible(_subject("X", county="Gaston"), covered) is True
    assert _is_eligible(_subject("X", county="York"), covered) is False
    assert _is_eligible(_subject("X", state="NC", county="Gaston"), covered) is False


def test_match_gets_stamped_matched_true_with_obituary_match_payload():
    store = _store_with(_obit())
    covered = _covered_counties(store)
    subj = _subject("JOHN ADAM SMITH")
    listings = [subj]
    patches, stats = screen_listings(listings, _keys(listings), store, covered)

    assert stats == {"loaded": 1, "eligible": 1, "needing": 1, "matched": 1, "stamped": 1}
    key = next(iter(patches))
    # 2026-12-22: must be nested under "raw" -- same patch_existing_rows() contract
    # backfill_lien_stack_boardwide.py's own 2026-12-22 fix documents: a bare top-level key
    # is never seen by raw.get() on reread.
    assert set(patches[key]) == {"raw"}
    assert patches[key]["raw"]["obituary_screened"]["matched"] is True
    assert patches[key]["raw"]["obituary_match"]["status"] == "attached"


def test_no_fit_still_stamps_screened_none_found():
    store = _store_with(_obit(decedent="Someone Else Entirely"))
    covered = _covered_counties(store)
    subj = _subject("JOHN ADAM SMITH")
    listings = [subj]
    patches, stats = screen_listings(listings, _keys(listings), store, covered)

    assert stats["matched"] == 0
    assert stats["stamped"] == 1
    key = next(iter(patches))
    assert patches[key]["raw"]["obituary_screened"]["matched"] is False
    assert "obituary_match" not in patches[key]["raw"]  # nothing to carry when there's no fit


def test_ineligible_row_never_stamped_not_even_screened_none_found():
    store = _store_with(_obit(county="Gaston"))
    covered = _covered_counties(store)
    outside = _subject("JOHN ADAM SMITH", county="York")  # store covers Gaston only
    listings = [outside]
    patches, stats = screen_listings(listings, _keys(listings), store, covered)

    assert patches == {}
    assert stats == {"loaded": 1, "eligible": 0, "needing": 0, "matched": 0, "stamped": 0}


def test_already_screened_rows_excluded_from_patches():
    store = _store_with(_obit())
    covered = _covered_counties(store)
    already = _subject("JOHN ADAM SMITH",
                        raw_extra={"obituary_screened": {"checked_at": "x", "matched": False,
                                                          "version": 1}})
    listings = [already]
    patches, stats = screen_listings(listings, _keys(listings), store, covered)

    assert patches == {}
    assert stats == {"loaded": 1, "eligible": 1, "needing": 0, "matched": 0, "stamped": 0}


def test_a_mixed_chunk_only_screens_the_eligible_covered_row():
    store = _store_with(_obit(county="Gaston"))
    covered = _covered_counties(store)
    outside = _subject("JOHN ADAM SMITH", county="York")
    inside = _subject("JOHN ADAM SMITH", county="Gaston")
    listings = [outside, inside]
    patches, stats = screen_listings(listings, _keys(listings), store, covered)

    assert stats["eligible"] == 1
    assert stats["needing"] == 1
    assert stats["stamped"] == 1
    assert len(patches) == 1


def test_already_screened_detection_uses_only_its_own_stamp():
    assert _already_screened({"obituary_screened": {"matched": False}}) is True
    assert _already_screened({}) is False


def test_screen_listings_patch_actually_lands_in_raw_on_a_real_board_db(monkeypatch, tmp_path):
    """Round-trips a real match through the actual BOARD_DB-routed merge the way
    process_chunk() really calls it -- same regression backfill_lien_stack_boardwide.py's own
    2026-12-22 test guards against (a missing "raw" wrapper landing as bogus top-level
    fields)."""
    from foreclosure_scraper import board_db

    monkeypatch.delenv(board_db.ENV, raising=False)
    board_db._BOUND_CACHE.clear()
    board_db._SEEN_SEQ.clear()
    store = _store_with(_obit())
    covered = _covered_counties(store)
    subj = _subject("JOHN ADAM SMITH")
    subj.source_url = "u-subj"
    docs = tmp_path / "docs"
    docs.mkdir()
    write_artifact([subj], {"notes": "seed"}, docs_dir=docs)

    db = tmp_path / "board.db"
    monkeypatch.setenv(board_db.ENV, str(db))
    board_db.import_from_docs(docs, db)

    listings = [subj]
    keys = {id(subj): subj.dedupe_key()}
    patches, _ = screen_listings(listings, keys, store, covered)
    try:
        patch_existing_rows(patches, {"job": "test"}, docs_dir=docs)
        rows = list(board_db.iter_records())
    finally:
        board_db._BOUND_CACHE.clear()
        board_db._SEEN_SEQ.clear()

    row = rows[0]
    assert "obituary_screened" not in row               # never a top-level field
    assert row["raw"]["obituary_screened"]["matched"] is True
    assert row["raw"]["obituary_match"]["status"] == "attached"


def _install_single_row_board(monkeypatch, tmp_path, county="Gaston"):
    rec = {"source": "x", "source_url": "u", "listing_type": "foreclosure_sale",
           "state": "SC", "county": county, "owner_name": "JOHN ADAM SMITH", "raw": {}}
    monkeypatch.setattr(mod, "iter_board_rows", lambda path: iter([rec]))
    monkeypatch.setattr(mod, "_dedupe_key_of_rec", lambda r: "k0")
    return tmp_path


def test_process_chunk_retries_a_busy_board_lock_instead_of_crashing(monkeypatch, tmp_path):
    docs = _install_single_row_board(monkeypatch, tmp_path)
    store = _store_with(_obit())
    covered = _covered_counties(store)
    calls = {"lock": 0, "patch": 0}

    @contextmanager
    def fake_lock(**kw):
        calls["lock"] += 1
        if calls["lock"] < 3:
            raise BoardLockBusy(docs, 999, "some_other_writer")
        yield

    def fake_patch(patches, summary, docs_dir=None):
        calls["patch"] += 1
        return {"applied": len(patches)}

    monkeypatch.setattr(mod, "board_lock", fake_lock)
    monkeypatch.setattr(mod, "patch_existing_rows", fake_patch)

    stats = process_chunk(docs, frozenset({"k0"}), dry_run=False, store=store, covered=covered)

    assert calls["lock"] == 3
    assert calls["patch"] == 1
    assert stats["patched"] == 1


def test_process_chunk_reraises_after_exhausting_lock_retries(monkeypatch, tmp_path):
    docs = _install_single_row_board(monkeypatch, tmp_path)
    store = _store_with(_obit())
    covered = _covered_counties(store)

    @contextmanager
    def always_busy(**kw):
        raise BoardLockBusy(docs, 999, "some_other_writer")
        yield  # pragma: no cover - unreachable, makes this a generator function

    monkeypatch.setattr(mod, "board_lock", always_busy)
    monkeypatch.setattr(mod, "patch_existing_rows", lambda *a, **kw: pytest.fail("never reached"))

    with pytest.raises(BoardLockBusy):
        process_chunk(docs, frozenset({"k0"}), dry_run=False, store=store, covered=covered)
