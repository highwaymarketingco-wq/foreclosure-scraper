"""Pure-logic tests for scripts/backfill_lien_stack_boardwide.py's screen_listings(): the
selection (which rows need screening) and stamping (lien_stack_screened + liens patch)
contract, independent of board I/O or enrich_lien_stack()'s own matching rules (those are
covered by tests/test_lien_stack.py)."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

from backfill_lien_stack_boardwide import _already_screened, screen_listings  # noqa: E402
from foreclosure_scraper.models import Listing, ListingType  # noqa: E402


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
