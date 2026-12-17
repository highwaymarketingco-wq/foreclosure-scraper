"""Full-run cumulative-board persistence (board_persist.merge_prior_board).

Pins the invariants that make main.run() ADDITIVE instead of REPLACING the
published board with a fresh-only scrape:

  1. NO COUNT DROP — persisted-but-not-re-scraped leads are kept.
  2. NO RE-GRADE — a matched lead carries its prior raw["vision"] and is not
     re-selected by the vision pass (_needs_vision is False).
  3. FRESH WINS — a matched lead's fresh sale_date/opening_bid/status win;
     only missing enrichment is backfilled from prior.
  4. AGING — prior-only leads are kept but aged via the SAME pulled_sale
     miss counter, and dropped when terminal or past N misses.
  5. NEW leads pass through (enriched normally downstream).
  6. DEDUP collapses fresh<->prior duplicates into one row.

Plus the 2026-10-04 streaming rewrite's OWN invariants (replacing load_board() +
dedupe() with a fresh-indexed stream of _iter_board_records() -- see
board_persist.py's module docstring and web_artifact.BOARD_PRIOR_MERGE_MAX_SOURCE_MB's
comment for the full writeup):

  7. SIZE CEILING — merge_prior_board refuses over its own ceiling, the same
     BOARD_PRIOR_MERGE_ALLOW_LARGE=1 / BOARD_PRIOR_MERGE_MAX_SOURCE_MB override
     pattern every sibling streaming function in web_artifact.py already has.
  8. HOUSE-NUMBER GUARD — a prior row sharing a signature with a fresh row but
     carrying a provably different house number must NOT merge (dedupe()'s own
     safety net, replicated here rather than silently fused).
  9. NEVER VALIDATE A DROPPED ROW — a prior row that is terminal (dropped
     outright) is never run through Listing.model_validate(), even if it would
     fail validation — the whole point of streaming is to not pay that cost for
     rows that never survive into the output.
  10. BOUNDED, NON-FATAL DROP TOLERANCE — a prior row that IS kept (matched or
      aged-and-kept) but fails Listing.model_validate() is counted and dropped,
      not fatal, unless the rate exceeds PRIOR_MERGE_MAX_DROP_RATE, in which case
      merge_prior_board refuses outright (BoardLoadDropError) rather than
      silently publishing a board that quietly lost more than that.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from foreclosure_scraper import board_persist as bp
from foreclosure_scraper import web_artifact as wa
from foreclosure_scraper.board_persist import merge_prior_board, merge_prior_board_streaming
from foreclosure_scraper.enrichment_vision import _needs_vision
from foreclosure_scraper.models import Listing, ListingType

NOW = datetime(2026, 7, 31)


def _li(**kw) -> Listing:
    base = dict(
        source="law_firms.brock_scott",
        source_url="https://example.com/x",
        listing_type=ListingType.FORECLOSURE_SALE,
        first_seen=datetime(2026, 4, 1),
        last_seen=datetime(2026, 5, 1),
    )
    base.update(kw)
    return Listing(**base)


def _write_board(docs_dir: Path, listings: list[Listing]) -> None:
    docs_dir.mkdir(parents=True, exist_ok=True)
    data = [li.model_dump(mode="json") for li in listings]
    (docs_dir / "listings.json").write_text(json.dumps(data))


def _imgs() -> dict:
    return {"images": {"real": ["https://img/1.jpg"]}}


# --------------------------------------------------------------------------
# First run / empty prior board
# --------------------------------------------------------------------------

def test_empty_prior_board_returns_fresh_unchanged(tmp_path):
    fresh = [_li(street_address="1 Main St", zip_code="28801")]
    out, stats = merge_prior_board(fresh, docs_dir=tmp_path, now=NOW)
    assert len(out) == 1
    assert stats["prior_count"] == 0
    assert stats["merged_count"] == 1
    # sentinel must never leak
    assert "_seen_this_run" not in (out[0].raw or {})


# --------------------------------------------------------------------------
# Invariant 1 — no count drop; prior-only leads kept
# --------------------------------------------------------------------------

def test_prior_only_lead_is_kept_no_count_drop(tmp_path):
    prior = [
        _li(street_address="10 Oak St", zip_code="28801", source="sc_public_index_export"),
        _li(street_address="20 Elm St", zip_code="28801"),
    ]
    _write_board(tmp_path, prior)
    # fresh scrape re-finds only ONE of the two prior leads, plus a brand new one
    fresh = [
        _li(street_address="20 Elm St", zip_code="28801"),
        _li(street_address="99 New Rd", zip_code="28803"),
    ]
    out, stats = merge_prior_board(fresh, docs_dir=tmp_path, now=NOW)
    addrs = {li.street_address for li in out}
    # the non-re-scraped manual-lane lead survived
    assert "10 Oak St" in addrs
    assert "99 New Rd" in addrs
    assert "20 Elm St" in addrs
    assert stats["merged_count"] >= stats["prior_count"]  # no drop


# --------------------------------------------------------------------------
# Invariant 2 — matched lead carries prior vision, not re-graded
# Invariant 3 — fresh fields win
# --------------------------------------------------------------------------

def test_matched_lead_carries_vision_and_fresh_fields_win(tmp_path):
    vision = {"condition_tier": "cosmetic", "vision_summary": "prior read"}
    prior = [
        _li(
            street_address="5 Pine St",
            zip_code="28801",
            sale_date=datetime(2026, 6, 1),
            opening_bid=100000.0,
            auction_status="active",
            raw={**_imgs(), "vision": vision, "gis": {"owner": "OLD OWNER"}},
        )
    ]
    _write_board(tmp_path, prior)
    # fresh re-scrape: NEW sale_date + NEW opening_bid, NO vision (fresh Listing)
    fresh = [
        _li(
            street_address="5 Pine St",
            zip_code="28801",
            sale_date=datetime(2026, 8, 15),
            opening_bid=125000.0,
            auction_status="postponed",
            raw=dict(_imgs()),
        )
    ]
    out, stats = merge_prior_board(fresh, docs_dir=tmp_path, now=NOW)
    assert len(out) == 1  # dedup collapsed
    m = out[0]
    # Invariant 3: fresh scrape fields win
    assert m.sale_date == datetime(2026, 8, 15)
    assert m.opening_bid == 125000.0
    assert m.auction_status == "postponed"
    # Invariant 2: prior vision carried onto the fresh Listing
    assert (m.raw or {}).get("vision") == vision
    assert (m.raw or {}).get("gis", {}).get("owner") == "OLD OWNER"
    # ...and the vision pass will SKIP it (already scored + has imagery)
    assert _needs_vision(m) is False
    assert stats["matched"] == 1
    assert stats["carried_vision"] == 1


# --------------------------------------------------------------------------
# Invariant 4 — aging: prior-only lead gets a miss counter; drops past N / terminal
# --------------------------------------------------------------------------

def test_prior_only_lead_is_aged_with_miss_counter(tmp_path):
    prior = [_li(street_address="7 Birch St", zip_code="28801")]
    _write_board(tmp_path, prior)
    fresh = [_li(street_address="99 Somewhere", zip_code="28803")]
    out, _ = merge_prior_board(fresh, docs_dir=tmp_path, now=NOW)
    aged = [li for li in out if li.street_address == "7 Birch St"][0]
    ps = (aged.raw or {}).get("pulled_sale")
    assert ps and ps["consecutive_misses"] == 1
    assert ps["presumed_withdrawn"] is True
    assert aged.auction_status == "presumed_withdrawn"


def test_prior_only_lead_dropped_past_max_misses(tmp_path):
    # prior lead already at the retention edge
    prior = [
        _li(
            street_address="8 Maple St",
            zip_code="28801",
            raw={"pulled_sale": {"consecutive_misses": 4, "first_missed_at": "2026-06-01Z"}},
        )
    ]
    _write_board(tmp_path, prior)
    fresh = [_li(street_address="99 Somewhere", zip_code="28803")]
    out, stats = merge_prior_board(fresh, docs_dir=tmp_path, now=NOW, max_misses=4)
    assert "8 Maple St" not in {li.street_address for li in out}
    assert stats["aged_out_misses"] == 1


def test_prior_only_terminal_sold_confirmed_dropped(tmp_path):
    prior = [
        _li(street_address="9 Cedar St", zip_code="28801", raw={"sold_confirmed": True})
    ]
    _write_board(tmp_path, prior)
    fresh = [_li(street_address="99 Somewhere", zip_code="28803")]
    out, stats = merge_prior_board(fresh, docs_dir=tmp_path, now=NOW)
    assert "9 Cedar St" not in {li.street_address for li in out}
    assert stats["aged_out_terminal"] == 1


def test_prior_only_terminal_sale_past_upset_window_dropped(tmp_path, monkeypatch):
    # NOTE: the module DEFAULT for FULLRUN_PERSIST_TERMINAL_GRACE_DAYS is now 365
    # (Hermes bumped it from 45 to avoid dropping ~47K records) — that is a pending
    # product decision that contradicts the module's own drop-after-the-10-day-
    # upset-window comment. This test pins the drop-at-45 behavior deterministically
    # by forcing the grace window to 45, regardless of whatever the default is.
    import foreclosure_scraper.board_persist as bp

    monkeypatch.setenv("FULLRUN_PERSIST_TERMINAL_GRACE_DAYS", "45")
    monkeypatch.setattr(bp, "TERMINAL_SALE_GRACE_DAYS", 45)

    prior = [
        _li(
            street_address="11 Walnut St",
            zip_code="28801",
            sale_date=NOW - timedelta(days=90),  # 90d > 45d grace => past upset window
        )
    ]
    _write_board(tmp_path, prior)
    fresh = [_li(street_address="99 Somewhere", zip_code="28803")]
    out, stats = merge_prior_board(fresh, docs_dir=tmp_path, now=NOW)
    assert "11 Walnut St" not in {li.street_address for li in out}
    assert stats["aged_out_terminal"] == 1


def test_reappeared_lead_clears_stale_pulled_sale(tmp_path):
    prior = [
        _li(
            street_address="12 Ash St",
            zip_code="28801",
            auction_status="presumed_withdrawn",
            raw={"pulled_sale": {"consecutive_misses": 2, "first_missed_at": "2026-06-01Z"}},
        )
    ]
    _write_board(tmp_path, prior)
    fresh = [_li(street_address="12 Ash St", zip_code="28801")]  # re-scraped again
    out, _ = merge_prior_board(fresh, docs_dir=tmp_path, now=NOW)
    m = [li for li in out if li.street_address == "12 Ash St"][0]
    assert "pulled_sale" not in (m.raw or {})
    assert m.auction_status != "presumed_withdrawn"


# --------------------------------------------------------------------------
# Invariant 5 — new fresh-only lead enriched normally (needs vision)
# --------------------------------------------------------------------------

def test_new_fresh_only_lead_still_needs_vision(tmp_path):
    prior = [_li(street_address="20 Elm St", zip_code="28801", raw={**_imgs(), "vision": {"x": 1}})]
    _write_board(tmp_path, prior)
    fresh = [_li(street_address="30 New Ave", zip_code="28803", raw=dict(_imgs()))]
    out, stats = merge_prior_board(fresh, docs_dir=tmp_path, now=NOW)
    new = [li for li in out if li.street_address == "30 New Ave"][0]
    assert _needs_vision(new) is True  # will be graded
    assert stats["fresh_only"] == 1


# --------------------------------------------------------------------------
# Invariant 6 — dedup collapse, no balloon
# --------------------------------------------------------------------------

def test_dedup_collapses_fresh_and_prior_no_double_count(tmp_path):
    prior = [
        _li(street_address="40 River Rd", zip_code="28801", parcel_id="1234-56-7890", county="Buncombe", state="NC"),
    ]
    _write_board(tmp_path, prior)
    # same property, parcel written differently + fresh source
    fresh = [
        _li(street_address="40 River Rd", zip_code="28801", parcel_id="1234567890", county="Buncombe", state="NC",
            source="counties_nc.buncombe"),
    ]
    out, stats = merge_prior_board(fresh, docs_dir=tmp_path, now=NOW)
    assert len(out) == 1
    assert stats["matched"] == 1


# --------------------------------------------------------------------------
# _needs_vision idempotency gate
# --------------------------------------------------------------------------

def test_needs_vision_gate(monkeypatch):
    scored = _li(street_address="1 A St", zip_code="1", raw={**_imgs(), "vision": {"x": 1}})
    unscored = _li(street_address="2 B St", zip_code="2", raw=dict(_imgs()))
    no_img = _li(street_address="3 C St", zip_code="3", raw={"vision": {"x": 1}})
    monkeypatch.delenv("VISION_REGRADE_SCORED", raising=False)
    assert _needs_vision(scored) is False   # already scored -> skip
    assert _needs_vision(unscored) is True   # has imagery, unscored -> grade
    assert _needs_vision(no_img) is False    # no imagery -> nothing to do
    # escape hatch restores re-grading of already-scored leads
    monkeypatch.setenv("VISION_REGRADE_SCORED", "1")
    assert _needs_vision(scored) is True


# --------------------------------------------------------------------------
# Invariant 7 — merge_prior_board's OWN size ceiling (streaming rewrite, 2026-10-04)
# --------------------------------------------------------------------------

def test_prior_merge_refuses_over_its_own_ceiling(tmp_path, monkeypatch):
    prior = [_li(street_address="1 Oak St", zip_code="28801")]
    _write_board(tmp_path, prior)
    monkeypatch.setenv("BOARD_PRIOR_MERGE_MAX_SOURCE_MB", "0.0001")
    fresh = [_li(street_address="99 New Rd", zip_code="28803")]
    with pytest.raises(wa.BoardLoadTooLarge) as ei:
        merge_prior_board(fresh, docs_dir=tmp_path, now=NOW)
    assert "over the 0 MB ceiling" in str(ei.value)


def test_prior_merge_allow_large_overrides_the_ceiling_for_one_run(tmp_path, monkeypatch):
    prior = [_li(street_address="1 Oak St", zip_code="28801")]
    _write_board(tmp_path, prior)
    monkeypatch.setenv("BOARD_PRIOR_MERGE_MAX_SOURCE_MB", "0.0001")
    monkeypatch.setenv("BOARD_PRIOR_MERGE_ALLOW_LARGE", "1")
    fresh = [_li(street_address="99 New Rd", zip_code="28803")]
    out, stats = merge_prior_board(fresh, docs_dir=tmp_path, now=NOW)
    assert stats["prior_count"] == 1
    assert "1 Oak St" in {li.street_address for li in out}


def test_prior_merge_ceiling_is_independent_of_loads_ceiling(tmp_path, monkeypatch):
    """BOARD_LOAD_MAX_SOURCE_MB must not gate merge_prior_board any more -- that was
    exactly the Oracle VM crash (2026-10-04): load_board()'s own, Mac-calibrated
    ceiling refusing a board the streaming rewrite never even asks it about."""
    prior = [_li(street_address="1 Oak St", zip_code="28801")]
    _write_board(tmp_path, prior)
    monkeypatch.setenv("BOARD_LOAD_MAX_SOURCE_MB", "0.0001")
    fresh = [_li(street_address="99 New Rd", zip_code="28803")]
    out, stats = merge_prior_board(fresh, docs_dir=tmp_path, now=NOW)
    assert stats["prior_count"] == 1


def test_on_batch_is_gated_by_its_own_streaming_ceiling_not_the_full_materialization_one(
        tmp_path, monkeypatch):
    """2026-12-17: the whole point of on_batch is that peak memory stops scaling with board
    size (see BOARD_PRIOR_MERGE_STREAMING_MAX_SOURCE_MB's comment) -- so gating a real on_batch
    call by the SAME ceiling that protects the on_batch=None (full-materialization) shape tests
    the wrong variable and would make on_batch dead code on any board already over
    BOARD_PRIOR_MERGE_MAX_SOURCE_MB (true of the real board since well before this fix). Set
    BOTH ceilings tiny: on_batch=None still correctly refuses (pinned below, so a future change
    that accidentally widens on_batch=None's exemption would be caught here too); on_batch must
    succeed anyway, under ITS OWN (separately set, also tiny here) ceiling."""
    prior = [_li(street_address=f"{i} Pine St", zip_code="28801") for i in range(50)]
    _write_board(tmp_path, prior)
    monkeypatch.setenv("BOARD_PRIOR_MERGE_MAX_SOURCE_MB", "0.0001")
    fresh = [_li(street_address="99 New Rd", zip_code="28803")]

    with pytest.raises(wa.BoardLoadTooLarge):
        merge_prior_board(list(fresh), docs_dir=tmp_path, now=NOW)

    monkeypatch.setenv("BOARD_PRIOR_MERGE_STREAMING_MAX_SOURCE_MB", "0.0001")
    received: list[Listing] = []
    with pytest.raises(wa.BoardLoadTooLarge):
        merge_prior_board(list(fresh), docs_dir=tmp_path, now=NOW,
                           on_batch=received.extend, batch_size=10)

    monkeypatch.setenv("BOARD_PRIOR_MERGE_STREAMING_MAX_SOURCE_MB", "40000")
    received.clear()
    out, stats = merge_prior_board(list(fresh), docs_dir=tmp_path, now=NOW,
                                   on_batch=received.extend, batch_size=10)
    assert stats["prior_count"] == 50
    assert len(received) == 50
    assert [li.street_address for li in out] == ["99 New Rd"]


# --------------------------------------------------------------------------
# Invariant 8 — house-number guard (dedupe()'s own safety net, replicated)
# --------------------------------------------------------------------------

def test_shared_parcel_different_house_number_does_not_merge(tmp_path):
    # Same (bad/shared) parcel id, but the street numbers provably differ --
    # dedupe()'s house_number_guard exists exactly because a shared parcel_id
    # across two different houses is a real, observed data bug, not a hypothetical.
    prior = [
        _li(street_address="306 Fountain Way", zip_code="28801",
            parcel_id="9698372180", county="Buncombe", state="NC")
    ]
    _write_board(tmp_path, prior)
    fresh = [
        _li(street_address="346 Fountain Way", zip_code="28801",
            parcel_id="9698372180", county="Buncombe", state="NC",
            source="counties_nc.buncombe")
    ]
    out, stats = merge_prior_board(fresh, docs_dir=tmp_path, now=NOW)
    addrs = {li.street_address for li in out}
    # Two distinct houses stay two distinct rows -- a merge here would have
    # silently deleted one of two real properties.
    assert "306 Fountain Way" in addrs
    assert "346 Fountain Way" in addrs
    assert stats["matched"] == 0
    assert stats["fresh_only"] == 1
    assert stats["prior_only_kept"] == 1


# --------------------------------------------------------------------------
# Invariant 9 — a dropped (terminal/aged-out) prior row is NEVER validated,
# even if it would fail validation
# --------------------------------------------------------------------------

def test_terminal_row_is_dropped_without_ever_validating_it(tmp_path):
    docs = tmp_path
    docs.mkdir(parents=True, exist_ok=True)
    # Hand-written board row: sold_confirmed (terminal -> dropped outright) AND
    # carrying an invalid listing_type that Listing.model_validate() would reject.
    # If this function validated it before checking terminal status, it would
    # either raise or show up in prior_drop_errors; it must do neither.
    poison_row = {
        "source": "x", "source_url": "https://example.com/poison",
        "listing_type": "not_a_real_listing_type",
        "street_address": "66 Doom St", "zip_code": "28801",
        "raw": {"sold_confirmed": True},
    }
    (docs / "listings.json").write_text(json.dumps([poison_row]))
    fresh = [_li(street_address="99 New Rd", zip_code="28803")]
    out, stats = merge_prior_board(fresh, docs_dir=docs, now=NOW)
    assert stats["aged_out_terminal"] == 1
    assert stats["prior_drop_errors"] == 0
    assert "66 Doom St" not in {li.street_address for li in out}


# --------------------------------------------------------------------------
# Invariant 10 — bounded, non-fatal drop tolerance for a KEPT row that fails
# validation; fatal once the rate exceeds PRIOR_MERGE_MAX_DROP_RATE
# --------------------------------------------------------------------------

def test_one_bad_kept_row_among_many_is_dropped_not_fatal(tmp_path, monkeypatch):
    docs = tmp_path
    docs.mkdir(parents=True, exist_ok=True)
    # 1 bad row in 51 streamed-for-drop-rate rows is ~2%, over the default 0.1%
    # PRIOR_MERGE_MAX_DROP_RATE -- raise the tolerance for THIS test so it can
    # pin the "counted, not fatal, below the limit" behavior on its own; the
    # next test pins what happens ABOVE the limit.
    monkeypatch.setattr(bp, "PRIOR_MERGE_MAX_DROP_RATE", 0.05)
    good = [_li(street_address=f"{i} Good St", zip_code="28801").model_dump(mode="json")
            for i in range(50)]
    bad = {
        "source": "x", "source_url": "https://example.com/bad",
        "listing_type": "not_a_real_listing_type",
        "street_address": "1 Bad St", "zip_code": "28899",
        "raw": {},
    }
    (docs / "listings.json").write_text(json.dumps(good + [bad]))
    fresh = [_li(street_address="99 New Rd", zip_code="28803")]
    out, stats = merge_prior_board(fresh, docs_dir=docs, now=NOW)
    assert stats["prior_drop_errors"] == 1
    assert "1 Bad St" not in {li.street_address for li in out}
    # the 50 good rows still made it through
    assert stats["prior_only_kept"] == 50


def test_drop_rate_over_limit_raises(tmp_path, monkeypatch):
    docs = tmp_path
    docs.mkdir(parents=True, exist_ok=True)
    # PRIOR_MERGE_MAX_DROP_RATE is resolved once at module import (same reason
    # TERMINAL_SALE_GRACE_DAYS is: see test_prior_only_terminal_sale_past_upset_
    # window_dropped's own comment) -- monkeypatch the module ATTRIBUTE, not the
    # env var, same pattern that test already uses.
    monkeypatch.setattr(bp, "PRIOR_MERGE_MAX_DROP_RATE", 0.01)  # 1%
    good = [_li(street_address=f"{i} Good St", zip_code="28801").model_dump(mode="json")
            for i in range(5)]
    bad_rows = [
        {"source": "x", "source_url": f"https://example.com/bad{i}",
         "listing_type": "not_a_real_listing_type",
         "street_address": f"{i} Bad St", "zip_code": "28899", "raw": {}}
        for i in range(3)
    ]
    (docs / "listings.json").write_text(json.dumps(good + bad_rows))
    fresh = [_li(street_address="99 New Rd", zip_code="28803")]
    with pytest.raises(wa.BoardLoadDropError):
        bp.merge_prior_board(fresh, docs_dir=docs, now=NOW)


# --------------------------------------------------------------------------
# Scale sanity — a larger prior-only board (no fresh matches) streams through
# correctly without needing any fresh/prior fuzzy cross product
# --------------------------------------------------------------------------

def test_many_prior_only_rows_all_survive_or_age_consistently(tmp_path):
    prior = [_li(street_address=f"{i} Pine St", zip_code="28801") for i in range(500)]
    _write_board(tmp_path, prior)
    fresh = [_li(street_address="99 New Rd", zip_code="28803")]
    out, stats = merge_prior_board(fresh, docs_dir=tmp_path, now=NOW)
    assert stats["prior_count"] == 500
    assert stats["prior_only_kept"] == 500
    assert stats["matched"] == 0
    assert stats["fresh_only"] == 1
    assert len(out) == 501
    for li in out:
        if li.street_address != "99 New Rd":
            assert (li.raw or {}).get("pulled_sale", {}).get("consecutive_misses") == 1


# --------------------------------------------------------------------------
# merge_prior_board_streaming — the chunked-consumption wrapper (2026-12-16).
# merge_prior_board() itself is completely unchanged by it; these tests pin
# that the wrapper's batches reassemble into EXACTLY what the plain function
# returns, across batch sizes that don't evenly divide the row count (so an
# off-by-one in the last short batch would show up), a batch size of 1, and
# one larger than the whole merged set (a single batch).
# --------------------------------------------------------------------------

@pytest.mark.parametrize("batch_size", [1, 3, 7, 10_000])
def test_streaming_wrapper_batches_reassemble_to_the_same_result(tmp_path, batch_size):
    prior = [_li(street_address=f"{i} Pine St", zip_code="28801") for i in range(17)]
    _write_board(tmp_path, prior)
    fresh = [
        _li(street_address="3 Pine St", zip_code="28801"),  # matches a prior row
        _li(street_address="99 New Rd", zip_code="28803"),  # fresh-only
    ]
    direct_out, direct_stats = merge_prior_board(list(fresh), docs_dir=tmp_path, now=NOW)
    batches, stream_stats = merge_prior_board_streaming(
        list(fresh), docs_dir=tmp_path, now=NOW, batch_size=batch_size
    )
    streamed_out: list[Listing] = []
    seen_batches = 0
    for batch in batches:
        seen_batches += 1
        assert len(batch) <= batch_size
        streamed_out.extend(batch)

    assert stream_stats == direct_stats
    assert len(streamed_out) == len(direct_out)
    # Order and identity (by dedupe_key, the thing that actually matters for a
    # published board) must match exactly, not just the same rows in some order.
    assert [li.dedupe_key() for li in streamed_out] == [li.dedupe_key() for li in direct_out]
    assert [li.street_address for li in streamed_out] == [li.street_address for li in direct_out]
    if direct_out:
        expected_batches = -(-len(direct_out) // batch_size)  # ceil division
        assert seen_batches == expected_batches
    else:
        assert seen_batches == 0


def test_streaming_wrapper_stats_available_before_batches_are_consumed(tmp_path):
    """stats comes back immediately (merge_prior_board() already ran) -- a caller
    that logs stats up front, then streams batches afterward, must see the real
    final stats, not a placeholder that only fills in once the generator drains."""
    prior = [_li(street_address="10 Oak St", zip_code="28801")]
    _write_board(tmp_path, prior)
    fresh = [_li(street_address="99 New Rd", zip_code="28803")]
    batches, stats = merge_prior_board_streaming(fresh, docs_dir=tmp_path, now=NOW, batch_size=50)
    # Read before touching `batches` at all.
    assert stats["prior_count"] == 1
    assert stats["merged_count"] == 2
    assert list(batches) and True  # draining it afterward still works


# --------------------------------------------------------------------------
# merge_prior_board(on_batch=...) -- the real memory-reducing mechanism (2026-12-16):
# rows confirmed safe (never a participant in the post-alias-dedup fold) are handed to
# on_batch as soon as _age() keeps them, instead of accumulating in `kept` for the whole
# call. These tests pin that the rows/stats this produces are identical to the plain
# call's, not just that it runs -- on_batch=None (every existing call site) must stay a
# complete no-op, which the untouched 71 tests above already cover.
# --------------------------------------------------------------------------

def test_on_batch_receives_every_row_and_kept_stays_small(tmp_path):
    """No alias involved at all: risk_keys is empty, so every aged row must flush through
    on_batch and NONE should be left waiting in the function's own returned `kept`."""
    prior = [_li(street_address=f"{i} Pine St", zip_code="28801") for i in range(237)]
    _write_board(tmp_path, prior)
    fresh = [_li(street_address="99 New Rd", zip_code="28803")]
    received: list[Listing] = []
    out, stats = merge_prior_board(
        list(fresh), docs_dir=tmp_path, now=NOW,
        on_batch=received.extend, batch_size=40,
    )
    # the 237 prior-only rows all went through on_batch in batches of at most 40
    assert len(received) == 237
    assert stats["prior_only_kept"] == 237
    # only the fresh-only tail (1 row) is left in the direct return
    assert len(out) == 1
    assert out[0].street_address == "99 New Rd"
    assert stats["merged_count"] == 238


def test_on_batch_batches_are_bounded_and_reassemble_like_the_plain_call(tmp_path):
    prior = [_li(street_address=f"{i} Oak St", zip_code="28801") for i in range(53)]
    _write_board(tmp_path, prior)
    fresh = [
        _li(street_address="3 Oak St", zip_code="28801"),  # matches a prior row
        _li(street_address="1 New Rd", zip_code="28803"),
    ]
    direct_out, direct_stats = merge_prior_board(list(fresh), docs_dir=tmp_path, now=NOW)

    received_batches: list[list[Listing]] = []
    out, stats = merge_prior_board(
        list(fresh), docs_dir=tmp_path, now=NOW,
        on_batch=received_batches.append, batch_size=10,
    )
    for batch in received_batches[:-1]:
        assert len(batch) == 10  # every batch but possibly the last is exactly full
    assert all(len(b) <= 10 for b in received_batches)

    streamed_all = [li for batch in received_batches for li in batch] + out
    assert stats == direct_stats
    assert sorted(li.dedupe_key() for li in streamed_all) == \
        sorted(li.dedupe_key() for li in direct_out)


def test_on_batch_still_folds_an_alias_touched_row_against_an_already_flushed_one(tmp_path):
    """The one genuinely delicate case: a prior row that is ALREADY correctly keyed under a
    PIN (no alias rewrite needed for it) must stay reachable for the post-alias-dedup fold
    even though it is otherwise a completely ordinary, ok-to-flush row -- because risk_keys
    is computed from the alias table's own entries BEFORE the stream starts, not from
    which individual rows turn out to need a rewrite. A tiny batch_size (2) deliberately
    gives an unsafe implementation every chance to flush the PIN row out before the
    short-id row (seen later in the same stream) would need to fold against it."""
    from foreclosure_scraper.models import ListingType

    def akpar(parcel_id, county_id, addr):
        return Listing(
            source="counties_nc.nc_county_pdf_delinquent_tax",
            source_url=f"https://example.invalid/{addr}",
            listing_type=ListingType.TAX_LIEN, state="NC", county="Lincoln",
            parcel_id=parcel_id, street_address=addr, zip_code="28000",
            first_seen=NOW, last_seen=NOW,
            raw={"nc_county_pdf_delinquent_tax": {"county_id": county_id}},
        )

    with_pin = akpar("3600000001", "00119", "1 FIRST LN")
    short_id_only = akpar(None, "00119", "2 SECOND LN")
    short_id_only.raw["parcel_id_nulled"] = {"value": "00119", "reason": "too_short"}
    # Padding rows the alias table has nothing to do with, so the real pair isn't adjacent
    # in the stream and a small batch_size has room to flush the PIN row well before the
    # short-id row (written after it below) is even reached.
    padding = [_li(street_address=f"{i} Filler Rd", zip_code="28801") for i in range(6)]
    _write_board(tmp_path, [with_pin] + padding + [short_id_only])

    received: list[Listing] = []
    out, stats = merge_prior_board(
        [], docs_dir=tmp_path, now=NOW, on_batch=received.extend, batch_size=2,
    )
    merged = received + out
    assert stats["prior_parcel_aliased"] == 1
    assert stats["post_alias_dedup_folds"] == 1
    assert len(merged) == 1 + len(padding), "the aliased pair must fold into ONE row"
    folded = [li for li in merged if li.parcel_id == "3600000001"]
    assert len(folded) == 1


# --------------------------------------------------------------------------
# StagedBatchWriter / iter_staged_rows (2026-12-16, Phase 0 of the full streaming
# restructuring): the disk-staging primitive an on_batch callback can use to persist
# merge_prior_board's chunks without holding a second full-length reference to them --
# written to prove round-trip fidelity and lifecycle correctness BEFORE anything in
# main.py is wired to depend on it.
# --------------------------------------------------------------------------

def test_staged_batches_round_trip_in_order(tmp_path):
    path = tmp_path / "staged.json.gz"
    batches = [
        [_li(street_address="1 Main St", zip_code="28801")],
        [_li(street_address="2 Oak St", zip_code="28802"),
         _li(street_address="3 Elm St", zip_code="28803")],
        [_li(street_address="4 Pine St", zip_code="28804")],
    ]
    w = bp.StagedBatchWriter(path)
    for batch in batches:
        w.append(batch)
    w.close()

    expected_keys = [li.dedupe_key() for batch in batches for li in batch]
    read_back = list(bp.iter_staged_rows(path))
    assert [li.dedupe_key() for li in read_back] == expected_keys
    assert [li.street_address for li in read_back] == [
        "1 Main St", "2 Oak St", "3 Elm St", "4 Pine St",
    ]


def test_staged_batches_handles_empty_batches_mixed_with_real_ones(tmp_path):
    """append([]) must be a true no-op -- no stray comma, no phantom row."""
    path = tmp_path / "staged.json.gz"
    w = bp.StagedBatchWriter(path)
    w.append([])
    w.append([_li(street_address="1 Main St", zip_code="28801")])
    w.append([])
    w.append([_li(street_address="2 Oak St", zip_code="28802")])
    w.append([])
    w.close()
    read_back = list(bp.iter_staged_rows(path))
    assert [li.street_address for li in read_back] == ["1 Main St", "2 Oak St"]


def test_staged_batches_writer_closed_with_zero_batches_is_a_valid_empty_file(tmp_path):
    path = tmp_path / "staged.json.gz"
    w = bp.StagedBatchWriter(path)
    w.close()
    assert path.exists()
    assert list(bp.iter_staged_rows(path)) == []


def test_staged_batches_one_row_per_batch_still_reassembles(tmp_path):
    """batch_size=1 is the on_batch extreme merge_prior_board's own tests already use --
    pin that the writer's inter-batch comma handling is correct at that extreme too, not
    just within a single multi-row batch."""
    path = tmp_path / "staged.json.gz"
    rows = [_li(street_address=f"{i} Filler Rd", zip_code="28801") for i in range(12)]
    w = bp.StagedBatchWriter(path)
    for li in rows:
        w.append([li])
    w.close()
    read_back = list(bp.iter_staged_rows(path))
    assert [li.dedupe_key() for li in read_back] == [li.dedupe_key() for li in rows]


def test_staged_batches_append_after_close_raises(tmp_path):
    path = tmp_path / "staged.json.gz"
    w = bp.StagedBatchWriter(path)
    w.close()
    with pytest.raises(RuntimeError):
        w.append([_li(street_address="1 Main St", zip_code="28801")])


def test_staged_batches_abort_discards_the_file(tmp_path):
    path = tmp_path / "staged.json.gz"
    w = bp.StagedBatchWriter(path)
    w.append([_li(street_address="1 Main St", zip_code="28801")])
    w.abort()
    assert not path.exists()
    # idempotent -- a second abort(), or an abort() after close() elsewhere, must not raise
    w.abort()


def test_staged_batches_close_is_idempotent(tmp_path):
    path = tmp_path / "staged.json.gz"
    w = bp.StagedBatchWriter(path)
    w.append([_li(street_address="1 Main St", zip_code="28801")])
    w.close()
    w.close()  # must not raise, must not touch the already-published file
    assert [li.street_address for li in bp.iter_staged_rows(path)] == ["1 Main St"]


def test_staged_batches_creates_parent_directory(tmp_path):
    path = tmp_path / "nested" / "dir" / "staged.json.gz"
    w = bp.StagedBatchWriter(path)
    w.append([_li(street_address="1 Main St", zip_code="28801")])
    w.close()
    assert path.exists()
    assert [li.street_address for li in bp.iter_staged_rows(path)] == ["1 Main St"]


def test_staged_batches_file_is_strictly_valid_json_not_just_leniently_parseable(tmp_path):
    """board_parts._iter_array (iter_staged_rows' own reader) tolerates a missing comma
    between elements -- it decodes whatever object starts at the next non-skip character
    and does not care whether a separator preceded it. That means the round-trip tests
    above would NOT catch a writer that forgets a comma between batches: this file's
    on-disk bytes must still be real, standard json.loads()-valid JSON (matching
    checkpoint._write_rows_gz's own format), since nothing else reading this file gets
    to rely on our reader's leniency."""
    import gzip as _gzip
    path = tmp_path / "staged.json.gz"
    w = bp.StagedBatchWriter(path)
    w.append([_li(street_address="1 Main St", zip_code="28801")])
    w.append([_li(street_address="2 Oak St", zip_code="28802"),
               _li(street_address="3 Elm St", zip_code="28803")])
    w.close()
    with _gzip.open(path, "rt", encoding="utf-8") as fh:
        text = fh.read()
    parsed = json.loads(text)  # raises if the comma/bracket placement is actually wrong
    assert [row["street_address"] for row in parsed] == ["1 Main St", "2 Oak St", "3 Elm St"]


# --------------------------------------------------------------------------
# End-to-end: on_batch -> StagedBatchWriter -> iter_staged_rows, the exact pattern
# main.py's persist block now uses (2026-12-16, Phase 1 of the streaming fix). Phase 0's
# tests above prove the writer/reader round-trip in isolation; merge_prior_board's own
# on_batch tests prove the callback fires correctly in isolation. This proves the FULL
# chain -- merge straight to disk, read straight back, concatenated with the small
# residual `kept` -- reassembles to exactly what the plain call produces, order and all.
# --------------------------------------------------------------------------

def _merge_via_disk_stage(fresh, tmp_path, **kw):
    """Mirrors main.py's persist block exactly: stage on_batch's chunks to one file,
    then rebuild the full merged list from disk + the small residual `kept`."""
    stage_path = tmp_path / "_stage" / "merge_batches.json.gz"
    w = bp.StagedBatchWriter(stage_path)
    try:
        residual_kept, stats = merge_prior_board(fresh, on_batch=w.append, **kw)
        w.close()
        return list(bp.iter_staged_rows(stage_path)) + residual_kept, stats
    except BaseException:
        w.abort()
        raise


def test_disk_staged_merge_matches_the_plain_call_no_alias_involved(tmp_path):
    prior = [_li(street_address=f"{i} Pine St", zip_code="28801") for i in range(17)]
    _write_board(tmp_path, prior)
    fresh = [
        _li(street_address="3 Pine St", zip_code="28801"),  # matches a prior row
        _li(street_address="99 New Rd", zip_code="28803"),  # fresh-only
    ]
    direct_out, direct_stats = merge_prior_board(list(fresh), docs_dir=tmp_path, now=NOW)
    staged_out, staged_stats = _merge_via_disk_stage(
        list(fresh), tmp_path, docs_dir=tmp_path, now=NOW, batch_size=3,
    )
    assert staged_stats == direct_stats
    assert [li.dedupe_key() for li in staged_out] == [li.dedupe_key() for li in direct_out]
    assert [li.street_address for li in staged_out] == [li.street_address for li in direct_out]


def test_disk_staged_merge_still_folds_an_alias_touched_row_through_a_real_file(tmp_path):
    """The same delicate case as test_on_batch_still_folds_an_alias_touched_row_against_an_
    already_flushed_one, but routed through the actual on-disk writer main.py uses instead of
    a plain Python list -- proving the file-based path preserves the same correctness
    guarantee, not just the in-memory callback mechanism in isolation."""
    from foreclosure_scraper.models import ListingType

    def akpar(parcel_id, county_id, addr):
        return Listing(
            source="counties_nc.nc_county_pdf_delinquent_tax",
            source_url=f"https://example.invalid/{addr}",
            listing_type=ListingType.TAX_LIEN, state="NC", county="Lincoln",
            parcel_id=parcel_id, street_address=addr, zip_code="28000",
            first_seen=NOW, last_seen=NOW,
            raw={"nc_county_pdf_delinquent_tax": {"county_id": county_id}},
        )

    with_pin = akpar("3600000001", "00119", "1 FIRST LN")
    short_id_only = akpar(None, "00119", "2 SECOND LN")
    short_id_only.raw["parcel_id_nulled"] = {"value": "00119", "reason": "too_short"}
    padding = [_li(street_address=f"{i} Filler Rd", zip_code="28801") for i in range(6)]
    _write_board(tmp_path, [with_pin] + padding + [short_id_only])

    merged, stats = _merge_via_disk_stage(
        [], tmp_path, docs_dir=tmp_path, now=NOW, batch_size=2,
    )
    assert stats["prior_parcel_aliased"] == 1
    assert stats["post_alias_dedup_folds"] == 1
    assert len(merged) == 1 + len(padding), "the aliased pair must fold into ONE row"
    folded = [li for li in merged if li.parcel_id == "3600000001"]
    assert len(folded) == 1


def test_disk_staged_merge_cleans_up_on_a_mid_merge_failure(tmp_path):
    """If the real write to disk fails partway through a merge (e.g. ENOSPC), the staged
    file must not be left behind as a half-written, unpublished artifact -- main.py's own
    try/except/abort() pattern (mirrored here) must leave nothing at stage_path, the same
    way StagedBatchWriter's own abort() tests already pin in isolation."""
    prior = [_li(street_address=f"{i} Pine St", zip_code="28801") for i in range(5)]
    _write_board(tmp_path, prior)
    stage_path = tmp_path / "_stage" / "merge_batches.json.gz"
    w = bp.StagedBatchWriter(stage_path)
    calls = []

    def flaky_append(batch):
        calls.append(batch)
        if len(calls) >= 2:  # let the first real batch write, then fail like a disk error
            raise OSError("simulated ENOSPC mid-merge")
        w.append(batch)

    raised = None
    try:
        merge_prior_board([], docs_dir=tmp_path, now=NOW, on_batch=flaky_append, batch_size=1)
    except BaseException as exc:  # mirrors main.py's own except Exception: _writer.abort(); raise
        raised = exc
        w.abort()
    assert isinstance(raised, OSError), f"expected the simulated OSError to propagate, got {raised!r}"
    assert not stage_path.exists()
    assert len(calls) >= 2, "the fake failure must actually have fired mid-merge, not before it"
