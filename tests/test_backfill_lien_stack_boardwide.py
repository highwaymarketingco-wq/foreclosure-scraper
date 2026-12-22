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
    _already_screened, process_chunk, screen_listings,
)
from foreclosure_scraper.models import Listing, ListingType  # noqa: E402
from foreclosure_scraper.web_artifact import BoardLockBusy  # noqa: E402


def _lien_row(name, county="Gaston", amt=25000.0, raw_extra=None):
    raw = {"sc_state_tax_lien": {"kind": "individual", "balance": amt, "owner": name}}
    raw.update(raw_extra or {})
    return Listing(source="counties_sc.sc_state_tax_lien", source_url="u",
                    listing_type=ListingType.TAX_LIEN, state="SC", county=county,
                    defendant=name, judgment_amount=amt, raw=raw)


def _subject(owner, county="Gaston", raw_extra=None):
    return Listing(source="x", source_url="u", listing_type=ListingType.FORECLOSURE_SALE,
                   state="SC", county=county, defendant=owner, raw=dict(raw_extra or {}))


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
    assert patch["lien_stack_screened"]["matched"] is True
    assert any(x["source"] == "sc_state_tax_lien" for x in patch["liens"])


def test_no_tax_lien_rows_still_stamps_screened_none_found():
    subj = _subject("JANE DOE")
    listings = [subj]
    patches, stats = screen_listings(listings, _keys(listings))

    assert stats["matched"] == 0
    assert stats["stamped"] == 1
    key = next(iter(patches))
    assert patches[key]["lien_stack_screened"]["matched"] is False
    assert "liens" not in patches[key]  # nothing to carry when there's no real match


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

    already = _subject("JANE DOE",
                        raw_extra={"lien_stack_screened": {"checked_at": "x", "matched": False,
                                                            "version": 1}})
    listings = [already]
    patches, stats = screen_listings(listings, _keys(listings))

    assert patches == {}
    assert stats == {"loaded": 1, "needing": 0, "matched": 0, "stamped": 0}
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


def _install_single_row_board(monkeypatch, tmp_path, owner="JANE DOE"):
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
