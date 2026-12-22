"""Pure-logic tests for scripts/backfill_lien_stack_boardwide.py's screen_listings(): the
selection (which rows need screening) and stamping (lien_stack_screened + liens patch)
contract, independent of board I/O or enrich_lien_stack()'s own matching rules (those are
covered by tests/test_lien_stack.py). Also covers process_chunk()'s board-lock-contention
retry (2026-12-22 fix, after the real VM3 run crashed on an uncaught BoardLockBusy)."""
from __future__ import annotations

import sys
from contextlib import contextmanager
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import backfill_lien_stack_boardwide as mod  # noqa: E402
from backfill_lien_stack_boardwide import (  # noqa: E402
    _already_screened, _is_eligible, process_chunk, screen_listings,
)
from foreclosure_scraper.models import Listing, ListingType  # noqa: E402
from foreclosure_scraper.web_artifact import (  # noqa: E402
    BoardLockBusy, patch_existing_rows, write_artifact,
)


def _lien_row(name, county="Gaston", amt=25000.0, raw_extra=None):
    raw = {"sc_state_tax_lien": {"kind": "individual", "balance": amt, "owner": name}}
    raw.update(raw_extra or {})
    return Listing(source="counties_sc.sc_state_tax_lien", source_url="u",
                    listing_type=ListingType.TAX_LIEN, state="SC", county=county,
                    defendant=name, judgment_amount=amt, raw=raw)


def _subject(owner, county="Gaston", raw_extra=None, state="SC"):
    return Listing(source="x", source_url="u", listing_type=ListingType.FORECLOSURE_SALE,
                   state=state, county=county, defendant=owner, raw=dict(raw_extra or {}))


def _keys(listings):
    return {id(li): f"k{i}" for i, li in enumerate(listings)}


def test_match_gets_stamped_matched_true_and_liens_patch():
    lien = _lien_row("JOHN ADAM SMITH")
    subj = _subject("JOHN ADAM SMITH")
    listings = [lien, subj]
    keys = _keys(listings)
    patches, stats = screen_listings(listings, keys)

    assert stats["matched"] == 1
    assert stats["stamped"] == 2  # both rows considered, both get the screening stamp
    patch = patches[keys[id(subj)]]
    # 2026-12-22: must be nested under "raw" -- patch_existing_rows() (both the file and
    # board_db implementations) merges a patch's "raw" sub-key into the row's raw dict and
    # sets any OTHER key as a bogus TOP-LEVEL record field instead. A bare
    # {"lien_stack_screened": ...} landed exactly that way on VM3's real board (43,362 rows)
    # before this was caught: never visible to raw.get("lien_stack_screened") on reread.
    assert set(patch) == {"raw"}
    assert patch["raw"]["lien_stack_screened"]["matched"] is True
    assert any(x["source"] == "sc_state_tax_lien" for x in patch["raw"]["liens"])


def test_no_tax_lien_rows_still_stamps_screened_none_found():
    subj = _subject("JANE MARIE DOE")  # 3+ tokens: must clear the 2026-12-22 eligibility gate
    listings = [subj]
    patches, stats = screen_listings(listings, _keys(listings))

    assert stats["matched"] == 0
    assert stats["stamped"] == 1
    key = next(iter(patches))
    assert set(patches[key]) == {"raw"}
    assert patches[key]["raw"]["lien_stack_screened"]["matched"] is False
    assert "liens" not in patches[key]["raw"]  # nothing to carry when there's no real match


def test_already_screened_rows_excluded_from_patches():
    lien = _lien_row("JOHN ADAM SMITH")
    already = _subject("JOHN ADAM SMITH",
                        raw_extra={"lien_stack_screened": {"checked_at": "x", "matched": False,
                                                            "version": 1}})
    listings = [lien, already]
    patches, stats = screen_listings(listings, _keys(listings))

    keys = _keys(listings)
    already_key = keys[id(already)]
    assert already_key not in patches  # left alone, even though enrich_lien_stack still ran


def test_fully_screened_chunk_skips_enrich_lien_stack_entirely(monkeypatch):
    calls = []
    import backfill_lien_stack_boardwide as mod
    monkeypatch.setattr(mod, "enrich_lien_stack", lambda listings: calls.append(1))

    # 3+ tokens: eligible, so this exercises the ALREADY-SCREENED short-circuit specifically,
    # not the separate ineligible-row short-circuit added 2026-12-22.
    already = _subject("JANE MARIE DOE",
                        raw_extra={"lien_stack_screened": {"checked_at": "x", "matched": False,
                                                            "version": 1}})
    listings = [already]
    patches, stats = screen_listings(listings, _keys(listings))

    assert patches == {}
    assert stats == {"loaded": 1, "eligible": 1, "needing": 0, "matched": 0, "stamped": 0}
    assert calls == []  # the whole point: a fully-screened chunk costs nothing on a re-run


def test_liens_from_other_enrichers_does_not_count_as_screened():
    # raw['liens'] populated by enrichment_dew_liens.py / enrichment_irs_lien.py (a DIFFERENT
    # lien type) must NOT be mistaken for "already run through lien_stack" -- that would
    # silently drop a real sc_state_tax_lien match on a row some other enricher touched first.
    raw = {"liens": [{"type": "dew_lien", "amount": 500.0, "source": "dew_liens"}]}
    assert _already_screened(raw) is False


def test_already_screened_detection_uses_only_its_own_stamp():
    assert _already_screened({"lien_stack_screened": {"matched": False}}) is True
    assert _already_screened({}) is False


# ===========================================================================
# eligibility scoping (2026-12-22 owner directive): chunk 1 of the real VM3 run stamped
# 43,362 NC rows the SCDOR index can never match -- a real write (lock + patch export + Mac
# sync) for a check that was never eligible to find anything. screen_listings() must now
# skip an ineligible row entirely: no patch, no stamp, not counted.
# ===========================================================================

def test_is_eligible_requires_sc():
    nc_row = _subject("JOHN ADAM SMITH", state="NC")
    assert _is_eligible(nc_row) is False


def test_is_eligible_requires_three_plus_name_tokens():
    two_token = _subject("JANE DOE")
    assert _is_eligible(two_token) is False


def test_is_eligible_rejects_a_business_name():
    business = _subject("ACME HOLDINGS LLC")
    assert _is_eligible(business) is False


def test_is_eligible_true_for_sc_plus_usable_name():
    real = _subject("JANE MARIE DOE")
    assert _is_eligible(real) is True


def test_is_eligible_falls_back_to_gis_owner_when_defendant_is_weak():
    # Mirrors gap_matrix.py's own candidate order: gis.owner tried before defendant.
    row = _subject("UNKNOWN", raw_extra={"gis": {"owner": "JANE MARIE DOE"}})
    assert _is_eligible(row) is True


def test_an_nc_row_is_never_stamped_not_even_screened_none_found():
    nc_row = _subject("JOHN ADAM SMITH", state="NC")
    listings = [nc_row]
    patches, stats = screen_listings(listings, _keys(listings))

    assert patches == {}
    assert stats == {"loaded": 1, "eligible": 0, "needing": 0, "matched": 0, "stamped": 0}


def test_a_mixed_chunk_only_screens_the_eligible_sc_row():
    nc_row = _subject("JOHN ADAM SMITH", state="NC")
    weak_name = _subject("JANE DOE")
    eligible = _subject("JANE MARIE DOE")
    listings = [nc_row, weak_name, eligible]
    patches, stats = screen_listings(listings, _keys(listings))

    assert stats["eligible"] == 1
    assert stats["needing"] == 1
    assert stats["stamped"] == 1
    assert len(patches) == 1
    key = next(iter(patches))
    assert patches[key]["raw"]["lien_stack_screened"]["matched"] is False


def test_screen_listings_patch_actually_lands_in_raw_on_a_real_board_db(monkeypatch, tmp_path):
    """2026-12-22 regression: screen_listings()'s own output dict shape passed every unit test
    above even while bona fide BROKEN, because those tests only inspect screen_listings()'s
    return value, never feed it through a real patch_existing_rows(). This round-trips a real
    match through the actual BOARD_DB-routed merge (board_db.patch_existing_rows(), the one
    VM3 runs) the way process_chunk() really calls it, and would have caught the missing
    "raw" wrapper that landed lien_stack_screened/liens as bogus top-level fields on 43,362
    real VM3 rows before this was caught."""
    from foreclosure_scraper import board_db

    monkeypatch.delenv(board_db.ENV, raising=False)
    board_db._BOUND_CACHE.clear()
    board_db._SEEN_SEQ.clear()
    # Distinct source_url: neither row has a parcel_id/street_address/case_number, so without
    # this both would fall back to the SAME "url:..." dedupe_key() and collapse into one row.
    lien = _lien_row("JOHN ADAM SMITH")
    lien.source_url = "u-lien"
    subj = _subject("JOHN ADAM SMITH")
    subj.source_url = "u-subj"
    docs = tmp_path / "docs"
    docs.mkdir()
    write_artifact([lien, subj], {"notes": "seed"}, docs_dir=docs)

    db = tmp_path / "board.db"
    monkeypatch.setenv(board_db.ENV, str(db))
    board_db.import_from_docs(docs, db)

    listings = [lien, subj]
    keys = {id(lien): lien.dedupe_key(), id(subj): subj.dedupe_key()}
    patches, _ = screen_listings(listings, keys)
    try:
        patch_existing_rows(patches, {"job": "test"}, docs_dir=docs)
        rows = {r["source"]: r for r in board_db.iter_records()}  # lien vs subj: same defendant
    finally:
        board_db._BOUND_CACHE.clear()
        board_db._SEEN_SEQ.clear()

    subj_row = rows["x"]
    assert "lien_stack_screened" not in subj_row            # never a top-level field
    assert subj_row["raw"]["lien_stack_screened"]["matched"] is True
    assert any(x["source"] == "sc_state_tax_lien" for x in subj_row["raw"]["liens"])


def _install_single_row_board(monkeypatch, tmp_path, owner="JANE MARIE DOE"):
    """process_chunk() streams via iter_board_rows() + _dedupe_key_of_rec(); fake both so no
    real listings.json.gz is needed, with one row that always needs screening."""
    rec = {"source": "x", "source_url": "u", "listing_type": "foreclosure_sale",
           "state": "SC", "county": "Gaston", "defendant": owner, "raw": {}}
    monkeypatch.setattr(mod, "iter_board_rows", lambda path: iter([rec]))
    monkeypatch.setattr(mod, "_dedupe_key_of_rec", lambda r: "k0")
    monkeypatch.setattr(mod, "enrich_lien_stack", lambda listings: None)
    return tmp_path


def test_process_chunk_retries_a_busy_board_lock_instead_of_crashing(monkeypatch, tmp_path):
    docs = _install_single_row_board(monkeypatch, tmp_path)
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

    stats = process_chunk(docs, frozenset({"k0"}), dry_run=False)

    assert calls["lock"] == 3        # 2 busy attempts, then the 3rd acquires it
    assert calls["patch"] == 1       # patch_existing_rows only ever ran on the successful attempt
    assert stats["patched"] == 1


def test_process_chunk_reraises_after_exhausting_lock_retries(monkeypatch, tmp_path):
    docs = _install_single_row_board(monkeypatch, tmp_path)

    @contextmanager
    def always_busy(**kw):
        raise BoardLockBusy(docs, 999, "some_other_writer")
        yield  # pragma: no cover - unreachable, makes this a generator function

    monkeypatch.setattr(mod, "board_lock", always_busy)
    monkeypatch.setattr(mod, "patch_existing_rows", lambda *a, **kw: pytest.fail("never reached"))

    with pytest.raises(BoardLockBusy):
        process_chunk(docs, frozenset({"k0"}), dry_run=False)
