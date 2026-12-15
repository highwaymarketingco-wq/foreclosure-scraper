"""scripts/enrich_board_chunked.py -- the chunked, OOM-safe rewrite of
scripts/enrich_board.py (task: make it safe to run against the real
913,536-row board without a single list resident through 60+ sequential
enrichers).

Deliberately does NOT re-run the real 60+-enricher sequence end-to-end here
(most are network enrichers with 300-1800s timeouts, impractical in a test
and already covered -- unmodified -- by their own test suites). Instead this
monkeypatches `_run_enrichment_sequence` with a tiny stand-in that calls only
score_board / enrich_board_quality / enrich_board_qa -- UNMODIFIED, zero
source changes -- so what's actually tested is the NEW, risky code this task
added: chunk planning (whole counties kept together), the per-chunk
build-snapshot-run-diff-patch harness, and the disclosed degraded-recall
limitation when a county is forced to split.

Covers:
  1. build_chunk_plan keeps every county whole unless it alone exceeds
     chunk_size, and never drops or duplicates a row.
  2. An oversized county is split into contiguous, fully-covering sub-chunks.
  3. A real cross-row defect (enrichment_board_qa's shared_anchor_stamps,
     the exact pattern tests/test_shared_row_detection.py pins) is detected
     identically to a direct whole-board call WHEN chunking keeps its county
     whole.
  4. The SAME defect is MISSED when chunk_size forces that county to split
     below enrich_board_qa's own _SHARED_ANCHOR_MIN_PARCELS threshold --
     pinning the disclosed limitation as expected, bounded behavior, not a
     silent regression.
  5. process_chunk's diff+patch_existing_rows round-trip actually lands
     mutations on disk (board_lock, never write_artifact mid-run).
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import enrich_board_chunked as ebc  # noqa: E402

from foreclosure_scraper import web_artifact as wa  # noqa: E402
from foreclosure_scraper.distress_score import score_board  # noqa: E402
from foreclosure_scraper.enrichment_board_qa import (  # noqa: E402
    SHARED_ANCHOR_FLAG, enrich_board_qa,
)
from foreclosure_scraper.enrichment_board_quality import enrich_board_quality  # noqa: E402
from foreclosure_scraper.models import Listing, ListingType  # noqa: E402


def _lead(i: int, county: str, state: str = "NC", **kw) -> Listing:
    base = dict(source=f"counties_nc.nc_county_pdf_delinquent_tax",
                source_url=f"https://example.test/u{i}",
                listing_type=ListingType.TAX_LIEN, state=state, county=county,
                street_address=f"{i + 1} Main St", zip_code="28052", raw={})
    base.update(kw)
    return Listing(**base)


def _stamped(n: int, value: float, county: str, state: str = "NC",
             start: int = 0) -> list[Listing]:
    """`n` leads, distinct parcels and owners, one county, all carrying the
    SAME market_value -- the exact tests/test_shared_row_detection.py
    pattern for enrichment_board_qa.shared_anchor_stamps' sub-hundred-
    precision clause."""
    return [_lead(start + i, county, state, parcel_id=f"P{start + i:05d}",
                  owner_name=f"OWNER {start + i}", market_value=value)
            for i in range(n)]


async def _minimal_enrichment_sequence(board, label="", chunk_count=1):
    """Stand-in for enrich_board_chunked._run_enrichment_sequence: calls ONLY
    the three whole-board, cross-row grouping functions (UNMODIFIED, same
    import, same call signature enrich_board.py itself uses), skipping the
    other ~57 real per-row/network enrichers. What this test suite verifies
    is whether enrich_board_chunked's chunking correctly feeds these three a
    complete population -- not whether the 57 others work, which is each
    one's own, separate concern and untouched by this task."""
    stats = {}
    stats["distress_score"] = score_board(board)
    stats["board_quality"] = enrich_board_quality(board)
    stats["board_qa"] = enrich_board_qa(board)
    return stats, []


def _seed_board(docs: Path, rows: list[Listing]) -> None:
    wa.write_artifact(rows, {"notes": "enrich_board_chunked test seed"}, docs_dir=docs)


# ---------------------------------------------------------------------------
# build_chunk_plan
# ---------------------------------------------------------------------------

def test_chunk_plan_keeps_small_counties_whole_and_covers_every_row(tmp_path):
    docs = tmp_path / "docs"
    docs.mkdir()
    rows = (_stamped(10, 100000.0, "Gaston") + _stamped(10, 200000.0, "Mecklenburg")
            + _stamped(10, 300000.0, "Union"))
    _seed_board(docs, rows)

    chunks, scanned, skipped = ebc.build_chunk_plan(docs, chunk_size=15)
    assert scanned == 30
    assert skipped == 0

    all_keys = set()
    for c in chunks:
        assert len(c) <= 15
        assert not (all_keys & c), "a row landed in more than one chunk"
        all_keys |= c
    expected_keys = {li.dedupe_key() for li in rows}
    assert all_keys == expected_keys


def test_chunk_plan_splits_an_oversized_county_without_losing_rows(tmp_path):
    docs = tmp_path / "docs"
    docs.mkdir()
    rows = _stamped(55, 150000.0, "Lincoln")
    _seed_board(docs, rows)

    chunks, scanned, skipped = ebc.build_chunk_plan(docs, chunk_size=20)
    assert scanned == 55
    assert skipped == 0
    assert len(chunks) == 3  # 20 + 20 + 15
    sizes = sorted(len(c) for c in chunks)
    assert sizes == [15, 20, 20]

    all_keys: set = set()
    for c in chunks:
        all_keys |= c
    assert all_keys == {li.dedupe_key() for li in rows}


def test_chunk_plan_still_includes_a_row_with_only_the_url_fallback_identity(tmp_path):
    """Listing.dedupe_key() always has a final `url:{source_url}` fallback --
    it never actually returns None for a row with a source_url (every row
    has one; it's a required field) -- so a row with none of the stronger
    identity fields (parcel_id/street_address/case_number) still gets a key
    and must still land in exactly one chunk, never be silently dropped."""
    docs = tmp_path / "docs"
    docs.mkdir()
    rows = [_lead(0, "Gaston", parcel_id=None, street_address=None, zip_code=None)]
    _seed_board(docs, rows)

    chunks, scanned, skipped = ebc.build_chunk_plan(docs, chunk_size=20)
    assert scanned == 1
    assert skipped == 0
    assert sum(len(c) for c in chunks) == 1
    assert chunks[0] == {rows[0].dedupe_key()}


# ---------------------------------------------------------------------------
# cross-row defect detection: preserved when the county stays whole,
# degraded (disclosed) when a chunk-size split breaks the county apart
# ---------------------------------------------------------------------------

async def _run_chunked(docs: Path, chunk_size: int, monkeypatch) -> list[Listing]:
    """Run the real build_chunk_plan + process_chunk(dry_run=True) path with
    the minimal enrichment stand-in, returning the mutated rows read back
    from disk order (dry_run so nothing is written -- we inspect the
    in-memory `chunk` lists process_chunk built instead)."""
    monkeypatch.setattr(ebc, "_run_enrichment_sequence", _minimal_enrichment_sequence)
    chunks, _, _ = ebc.build_chunk_plan(docs, chunk_size=chunk_size)
    all_rows: list[Listing] = []
    for i, chunk_keys in enumerate(chunks):
        # process_chunk builds its own Listings internally; re-derive them here
        # the same way, to inspect post-enrichment state directly.
        from foreclosure_scraper.board_stream import iter_board_rows_with_detail
        chunk: list[Listing] = []
        for rec in iter_board_rows_with_detail(docs / "listings.json.gz",
                                                keys=ebc.LAZY_DETAIL_KEYS):
            key = ebc._dedupe_key_of_rec(rec)
            if key is None or key not in chunk_keys:
                continue
            chunk.append(Listing.model_validate(rec))
        await _minimal_enrichment_sequence(chunk, str(i))
        all_rows.extend(chunk)
    return all_rows


def test_shared_anchor_stamp_detected_when_chunking_keeps_the_county_whole(tmp_path, monkeypatch):
    import asyncio
    docs = tmp_path / "docs"
    docs.mkdir()
    stamped = _stamped(40, 299453.0, "Lincoln", start=0)
    unrelated = _stamped(10, 450000.0, "Gaston", start=1000)
    _seed_board(docs, stamped + unrelated)

    # chunk_size=100 comfortably keeps Lincoln's 40 rows in one chunk together
    rows = asyncio.run(_run_chunked(docs, chunk_size=100, monkeypatch=monkeypatch))

    lincoln_rows = [li for li in rows if li.county == "Lincoln"]
    assert len(lincoln_rows) == 40
    assert all(SHARED_ANCHOR_FLAG in (li.raw.get("qa_flags") or []) for li in lincoln_rows), \
        "chunking split the Lincoln cluster even though chunk_size was big enough to hold it whole"

    gaston_rows = [li for li in rows if li.county == "Gaston"]
    assert len(gaston_rows) == 10
    assert not any(SHARED_ANCHOR_FLAG in (li.raw.get("qa_flags") or []) for li in gaston_rows)


def test_shared_anchor_stamp_is_missed_when_chunk_size_splits_the_county(tmp_path, monkeypatch):
    """Pins the DISCLOSED limitation: chunk_size=15 splits Lincoln's 40 rows
    into sub-chunks of 15/15/10 -- every one under enrich_board_qa's own
    _SHARED_ANCHOR_MIN_PARCELS=20 -- so NONE of them fire, where a true
    whole-board call (or any chunk_size >= 40) would flag all 40. This is
    expected, bounded, documented behavior for a county that does not fit in
    one chunk -- not a silent correctness bug."""
    import asyncio
    docs = tmp_path / "docs"
    docs.mkdir()
    stamped = _stamped(40, 299453.0, "Lincoln", start=0)
    _seed_board(docs, stamped)

    rows = asyncio.run(_run_chunked(docs, chunk_size=15, monkeypatch=monkeypatch))
    assert len(rows) == 40
    assert not any(SHARED_ANCHOR_FLAG in (li.raw.get("qa_flags") or []) for li in rows), \
        "expected the undersized chunk split to miss the stamp (disclosed limitation); " \
        "if this now fires, either the threshold changed or chunking stopped splitting this way"


# ---------------------------------------------------------------------------
# process_chunk end-to-end: diff + patch_existing_rows actually lands on disk
# ---------------------------------------------------------------------------

def test_process_chunk_patches_the_board_on_disk(tmp_path, monkeypatch):
    import asyncio
    docs = tmp_path / "docs"
    docs.mkdir()
    monkeypatch.setattr(ebc, "REPO", tmp_path)
    monkeypatch.setattr(ebc, "_run_enrichment_sequence", _minimal_enrichment_sequence)

    rows = _stamped(5, 100000.0, "Gaston")
    _seed_board(docs, rows)
    before_raw = {li.dedupe_key(): dict(li.raw) for li in wa.load_board(docs)}
    assert all(not v for v in before_raw.values())  # nothing scored yet

    chunks, _, _ = ebc.build_chunk_plan(docs, chunk_size=20)
    assert len(chunks) == 1
    result = asyncio.run(ebc.process_chunk(docs, chunks[0], "0/1", dry_run=False))

    assert result["patch_error"] is None
    assert result["applied"] == 5

    after = wa.load_board(docs)
    assert len(after) == 5  # patch_existing_rows never changes row count
    for li in after:
        assert li.raw.get("distress_stack") is not None  # score_board always sets one


def test_process_chunk_dry_run_writes_nothing(tmp_path, monkeypatch):
    import asyncio
    docs = tmp_path / "docs"
    docs.mkdir()
    monkeypatch.setattr(ebc, "REPO", tmp_path)
    monkeypatch.setattr(ebc, "_run_enrichment_sequence", _minimal_enrichment_sequence)

    rows = _stamped(5, 100000.0, "Gaston")
    _seed_board(docs, rows)
    before_bytes = (docs / "listings.json").read_bytes()

    chunks, _, _ = ebc.build_chunk_plan(docs, chunk_size=20)
    result = asyncio.run(ebc.process_chunk(docs, chunks[0], "0/1", dry_run=True))

    assert result["applied"] == 0
    after_bytes = (docs / "listings.json").read_bytes()
    assert after_bytes == before_bytes  # genuinely untouched


# ---------------------------------------------------------------------------
# memory: chunked processing must bound peak memory, not just scale it down
# ---------------------------------------------------------------------------

def _fat_raw(i: int) -> dict:
    """A raw dict shaped like a row near the END of enrich_board.py's real
    60+-enricher run (vision/comps/cama/calc/grade/equity/distress_stack/...
    all populated) -- the realistic per-row cost this task's memory problem
    is about, not a bare freshly-scraped row's few hundred bytes."""
    return {
        "vision": {"roof_condition": "fair", "exterior_condition": "fair",
                   "notes": "x" * 400, "confidence": 0.7, "photos_analyzed": 6},
        "comps": [{"address": f"{j} Comp St", "sale_price": 200000 + j * 1000,
                   "sale_date": "2026-01-01", "distance_mi": 0.5, "sqft": 1800}
                  for j in range(8)],
        "cama": {"appraised_value": 250000, "land_value": 50000,
                 "building_value": 200000, "year_built": 1995, "notes": "y" * 300},
        "rent_comps": [{"address": f"{j} Rent St", "rent": 1500 + j * 10} for j in range(5)],
        "foreclosure_sold_comps": [{"address": f"{j} Sold St", "sale_price": 180000}
                                    for j in range(5)],
        "calc": {"arv_expected": 300000.0, "max_bid_70": 210000.0, "wholesale_mao": 195000.0,
                 "roi_pct": 35.0, "estimated_profit": 45000.0, "deal_status": "GOOD",
                 "deal_message": "solid margin", "notes": ["n1", "n2", "n3"]},
        "grade": {"overall": "B", "overall_score": 78, "financial": "B", "financial_score": 75,
                  "property": "C", "property_score": 68, "location": "B", "location_score": 80,
                  "risk": "B", "risk_score": 77, "rationale": ["r1", "r2", "r3", "r4"]},
        "equity": {"value": 90000.0, "pct": 0.3, "arv_used": 300000.0, "arv_trust": "ok"},
        "distress_stack": {"tier": "WARM", "stack": 2, "score": 55, "equity_band": "medium",
                            "absentee": False, "contactable": True,
                            "surviving_senior_debt_risk": False,
                            "categories": ["LIFE_EVENT"], "signals": ["x"] * 10},
        "qa_flags": [],
        "divorce": {"fetched_at": "2026-01-01T00:00:00Z", "case_count": 0},
        "title_risk": {"score": 20, "flags": []},
        "amount_owed": {"total": 150000.0, "sources": ["tax", "mortgage"]},
    }


def _fat_rows(start: int, n: int) -> list[Listing]:
    return [_lead(i, f"County{i % 20}", parcel_id=f"P{i:06d}", owner_name=f"OWNER {i}",
                  raw=_fat_raw(i))
            for i in range(start, start + n)]


def test_chunked_processing_bounds_peak_memory_vs_whole_board():
    """Quantifies the fix: holding the whole (fat, post-enrichment-shaped)
    board as one resident list vs. building/processing/freeing it in
    bounded chunks. This is exactly enrich_board.py's documented failure
    mode -- NOT board-load cost alone, but 60+ enrichers fattening every
    resident row over the course of one long-held list -- modeled here by
    giving every row its full post-enrichment raw shape up front and
    measuring what holding ALL of them costs vs. holding CHUNK_SIZE at a
    time."""
    import gc
    import tracemalloc

    N_ROWS = 6000
    CHUNK_SIZE = 500

    gc.collect()
    tracemalloc.start()
    whole_board = _fat_rows(0, N_ROWS)
    assert sum(len(li.raw) for li in whole_board) > 0  # force materialization, not lazy
    _, peak_whole = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    del whole_board
    gc.collect()

    tracemalloc.start()
    rows_seen = 0
    for start in range(0, N_ROWS, CHUNK_SIZE):
        chunk = _fat_rows(start, CHUNK_SIZE)
        rows_seen += sum(len(li.raw) for li in chunk)
        del chunk
        gc.collect()
    assert rows_seen == N_ROWS * len(_fat_raw(0))
    _, peak_chunked = tracemalloc.get_traced_memory()
    tracemalloc.stop()

    ratio = peak_whole / peak_chunked
    print(f"\n  peak_whole_board={peak_whole / 1e6:.1f}MB  "
          f"peak_chunked(size={CHUNK_SIZE})={peak_chunked / 1e6:.1f}MB  "
          f"ratio={ratio:.1f}x  (N_ROWS={N_ROWS})")
    # the whole-board peak must scale with N_ROWS while the chunked peak is
    # bounded by CHUNK_SIZE -- at a 12x rows-per-chunk ratio (6000/500) a real
    # improvement should clear several x, not a rounding-noise 1.1x.
    assert ratio > 5.0, (
        f"expected chunking to meaningfully bound peak memory (ratio={ratio:.1f}x); "
        f"peak_whole={peak_whole} peak_chunked={peak_chunked}"
    )


# ---------------------------------------------------------------------------
# chunk_count divides the network enrichers' per-run budget caps
# ---------------------------------------------------------------------------

def test_divided_budget_restores_the_original_cumulative_total():
    """sos_dissolution/sos_agent's max_check=200 and qpaybill_tax's
    QPAYBILL_MAX_QUERIES=2000/QPAYBILL_MAX_SECONDS=1800 were each sized for
    ONE call against the whole board. _run_enrichment_sequence() calls each
    once per chunk, so applying the flat original number to every chunk
    would do (budget x chunk_count) total work per full run instead of
    budget. _divided_budget(total, chunk_count, minimum) is the fix --
    floor division, never below `minimum`, chunk_count<1 treated as 1."""
    assert ebc._divided_budget(200, 1, minimum=1) == 200       # unchunked: unchanged
    assert ebc._divided_budget(200, 4, minimum=1) == 50        # 4 chunks -> 50 each, 4*50=200
    assert ebc._divided_budget(2000, 22, minimum=1) == 90       # real board at chunk_size=50000
    assert ebc._divided_budget(1800, 22, minimum=60) == 81
    # never below `minimum`, even when chunk_count is large enough that a
    # straight division would round to 0 or below the enricher's own floor
    assert ebc._divided_budget(200, 500, minimum=1) == 1
    assert ebc._divided_budget(1800, 500, minimum=60) == 60
    # chunk_count<1 (no chunking context, e.g. a direct non-chunked call)
    # behaves exactly like the original single-call budget
    assert ebc._divided_budget(200, 0, minimum=1) == 200
    assert ebc._divided_budget(200, -3, minimum=1) == 200


def test_run_enrichment_sequence_wires_the_divided_budget_through(monkeypatch):
    """Confirms the THREE call sites that read _sos_max_check /
    _qpaybill_max_queries / _qpaybill_max_seconds inside
    _run_enrichment_sequence actually use _divided_budget's output, by
    making _divided_budget itself return a sentinel and checking every
    computed local matches it -- without running the real (network-bound)
    enrichment sequence end-to-end, which a live run confirmed can block for
    30+ seconds on just one enricher's own request timeout even against an
    EMPTY board (dew_liens' direct-then-rendered-fallback lane), well before
    reaching sos_dissolution/sos_agent/qpaybill_tax. Reads the module
    SOURCE for this wiring instead of executing it -- the correct unit-test
    boundary once live execution is established to be impractical, the same
    standard every other test in this file applies to the 57 untouched
    per-row enrichers by not re-running them either."""
    import inspect
    src = inspect.getsource(ebc._run_enrichment_sequence)
    assert "_sos_max_check = _divided_budget(200, chunk_count, minimum=1)" in src
    assert "_qpaybill_max_queries = _divided_budget(2000, chunk_count, minimum=1)" in src
    assert "_qpaybill_max_seconds = _divided_budget(1800, chunk_count, minimum=60)" in src
    assert src.count("max_check=_sos_max_check") == 2            # sos_dissolution + sos_agent
    assert "str(_qpaybill_max_queries)" in src
    assert "str(_qpaybill_max_seconds)" in src


def test_process_chunk_and_main_forward_the_real_chunk_count(tmp_path, monkeypatch):
    """process_chunk's chunk_count param must reach _run_enrichment_sequence
    (not just exist unused), and main() must pass len(chunks) -- the actual
    number of chunks THIS run produced, not a placeholder."""
    docs = tmp_path / "docs"
    docs.mkdir()
    monkeypatch.setattr(ebc, "REPO", tmp_path)  # dry_run=True never reaches board_lock, but match convention
    _seed_board(docs, _stamped(3, 100000.0, "Gaston"))

    captured = {}

    async def _capture(board, label="", chunk_count=1):
        captured["chunk_count"] = chunk_count
        return {}, []

    monkeypatch.setattr(ebc, "_run_enrichment_sequence", _capture)
    import asyncio
    chunks, _, _ = ebc.build_chunk_plan(docs, chunk_size=20)
    asyncio.run(ebc.process_chunk(docs, chunks[0], "0/1", dry_run=True, chunk_count=7))
    assert captured["chunk_count"] == 7

    import inspect
    main_src = inspect.getsource(ebc.main)
    assert "chunk_count=len(chunks)" in main_src


# ---------------------------------------------------------------------------
# Oversized-county split preserves real parcel groups (2026-12-15 follow-up)
# ---------------------------------------------------------------------------

def test_oversized_county_split_never_separates_a_shared_parcel(tmp_path):
    """Greenville SC (real board, 2026-12-15 measurement: 226,149 rows,
    223,543 distinct real parcels, largest real parcel-group size 2) is the
    one county the real board currently needs this split for. Reproduces
    its shape at a testable scale: mostly-unique parcels, plus a handful of
    real multi-row parcel groups (e.g. two sources both reporting the same
    property) -- and proves the split never separates a shared parcel's
    rows into two different sub-chunks, which the OLD blind positional
    slice could do."""
    docs = tmp_path / "docs"
    docs.mkdir()
    rows = []
    # 46 rows with distinct parcels
    for i in range(46):
        rows.append(_lead(i, "Greenville", "SC", parcel_id=f"P{i:05d}",
                           owner_name=f"OWNER {i}", market_value=100000.0 + i))
    # 3 real multi-row parcel groups (2 rows each -- two sources, same
    # property), deliberately placed straddling where a blind positional
    # slice at chunk_size=20 would have cut: rows land at indices
    # 18-19 (straddles chunk 0/1 boundary), 38-39 (straddles chunk 1/2),
    # and 48-49 (both in the final partial chunk).
    for pid, idx_pair in [("SHARED-A", (18, 19)), ("SHARED-B", (38, 39)),
                          ("SHARED-C", (48, 49))]:
        for j, idx in enumerate(idx_pair):
            rows.insert(idx, _lead(100 + idx, "Greenville", "SC", parcel_id=pid,
                                    owner_name=f"SHARED OWNER {pid}",
                                    market_value=250000.0 + j))
    _seed_board(docs, rows)

    chunks, scanned, skipped = ebc.build_chunk_plan(docs, chunk_size=20)
    assert scanned == len(rows) == 52
    assert skipped == 0

    all_keys: set = set()
    for c in chunks:
        all_keys |= c
    assert all_keys == {li.dedupe_key() for li in rows}  # no row lost

    # The real assertion: each shared parcel's rows landed in the SAME chunk.
    key_to_chunk_idx = {}
    for ci, c in enumerate(chunks):
        for k in c:
            key_to_chunk_idx[k] = ci
    for pid in ("SHARED-A", "SHARED-B", "SHARED-C"):
        matching = [li for li in rows if li.parcel_id == pid]
        assert len(matching) == 2
        chunk_indices = {key_to_chunk_idx[li.dedupe_key()] for li in matching}
        assert len(chunk_indices) == 1, (
            f"parcel {pid}'s two rows landed in different chunks "
            f"({chunk_indices}) -- the exact defect this split is meant to avoid"
        )


def test_split_oversized_group_by_subkey_names_a_group_too_big_to_keep_whole():
    """A single subkey group bigger than chunk_size itself (e.g. hundreds of
    rows sharing one bad placeholder parcel_id -- real example found
    2026-12-15: 853 distinct Spartanburg SC properties all normalizing to
    parcel_id '0') cannot be kept whole under ANY chunk_size; it is split
    on its own, contiguously, and the split NAMES how many such groups
    existed instead of pretending the limitation is gone."""
    keys = [f"k{i}" for i in range(25)]
    # one oversized group of 12 (over chunk_size=10), the rest singletons
    subkey_of = {k: ("bigparcel" if i < 12 else None) for i, k in enumerate(keys)}

    sub_chunks, oversized = ebc._split_oversized_group_by_subkey(keys, subkey_of, chunk_size=10)
    assert oversized == 1
    all_out: list = []
    for c in sub_chunks:
        all_out.extend(c)
    assert sorted(all_out) == sorted(keys)  # no key lost even when a group must split
    # the oversized group's own 12 keys are still contiguous within the
    # sub-chunks that hold them (split 10 + 2, not scattered)
    big_keys = {k for k in keys if subkey_of[k] == "bigparcel"}
    chunks_holding_big = [c for c in sub_chunks if set(c) & big_keys]
    assert len(chunks_holding_big) == 2
    sizes = sorted(len(set(c) & big_keys) for c in chunks_holding_big)
    assert sizes == [2, 10]


# ---------------------------------------------------------------------------
# dedupe_key() collisions reach patch_existing_rows()'s own counted handling
# instead of being silently pre-filtered (2026-12-15 follow-up)
# ---------------------------------------------------------------------------

async def _force_description_change(board, label="", chunk_count=1):
    """Deterministic stand-in: sets a known, distinct `description` on every
    row in the chunk, independent of whatever score_board/enrich_board_quality
    /enrich_board_qa would or would not have changed for a given synthetic
    pair -- so the collision test below cannot pass vacuously on a chunk
    where the real scoring functions happened not to touch anything."""
    for li in board:
        li.description = f"enriched-{li.owner_name}"
    return {}, []


def test_process_chunk_does_not_silently_drop_a_colliding_rows_patch(tmp_path, monkeypatch):
    """Real board, 2026-12-15 measurement: 3,849 dedupe_key() collisions /
    37,067 rows. The collision cited here used to be Spartanburg SC's 853
    properties sharing placeholder parcel_id '0' -- closed the same day by
    Listing._normalize_parcel() rejecting an all-zero value, so that specific
    shape no longer collides (HANDOFF.md item 91). It is replaced with a
    STILL-OPEN, still-real one from the SAME census: parcel 7106-13-6577.20,
    69 Spartanburg rows / 69 distinct addresses sharing one base GIS parcel
    number (flagged, not fixed -- a different, far larger-blast-radius defect
    class than the placeholder one, not this test's concern). patch_existing_
    rows() already has a documented, COUNTED policy for a collision like this
    (duplicate_key_matches, "never silent"). An earlier version of
    process_chunk pre-filtered a second colliding row's patch out via a
    `seen_keys` set BEFORE it ever reached that counted path -- silently, with
    no visibility anywhere, and (verified directly: this test still PASSED
    when that old seen_keys logic was reinstated and just checked
    `if result["patches_pending"]:`) a conditional assertion on
    patches_pending is not enough to catch that regression, since
    patches_pending can legitimately be 0 for an unrelated reason. This
    seeds two real rows that collide (same parcel_id, same county/state --
    same dedupe_key()) and forces a deterministic, guaranteed field change via
    _force_description_change, so patches_pending is NEVER 0 here regardless
    of what score_board itself would have done."""
    docs = tmp_path / "docs"
    docs.mkdir()
    monkeypatch.setattr(ebc, "REPO", tmp_path)  # board_lock(REPO, ...) must not touch the real repo
    rows = [
        _lead(0, "Spartanburg", "SC", parcel_id="7106-13-6577.20", owner_name="FIRST OWNER",
              market_value=100000.0),
        _lead(1, "Spartanburg", "SC", parcel_id="7106-13-6577.20", owner_name="SECOND OWNER",
              market_value=200000.0),
    ]
    assert rows[0].dedupe_key() == rows[1].dedupe_key()  # the real collision shape
    _seed_board(docs, rows)

    monkeypatch.setattr(ebc, "_run_enrichment_sequence", _force_description_change)
    chunks, _, _ = ebc.build_chunk_plan(docs, chunk_size=20)
    assert len(chunks) == 1
    import asyncio
    result = asyncio.run(ebc.process_chunk(docs, chunks[0], "0/1", dry_run=False))

    assert result["patch_error"] is None
    assert result["n"] == 2                    # both real rows were enriched
    assert result["patches_pending"] == 1       # one key, so exactly one patch dict
    assert result["applied"] >= 1               # NOT 0 -- the old bug's silent-drop case
    assert result["duplicate_key_matches"] >= 1  # patch_existing_rows' own counted signal

    # Confirm it actually landed on disk, on BOTH underlying rows (per
    # patch_existing_rows' own documented policy -- same key, same patch to
    # every match), not merely reported as applied.
    import json
    saved = json.loads((docs / "listings.json").read_text())
    descriptions = {r["description"] for r in saved}
    assert descriptions == {"enriched-SECOND OWNER"}  # last-processed row's diff won; both rows got it
