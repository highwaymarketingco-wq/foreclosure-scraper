"""Empirical memory proof for scripts/backfill_sc_divorce.py's 2026-12-14 two-pass streaming
rewrite, same method as tests/test_board_load_memory.py (tracemalloc, not OS RSS -- see that
file's own docstring for why: this machine's background load makes subprocess RSS vary run to
run, while tracemalloc's traced-byte counts are exact and reproducible).

THE REAL INCIDENT this guards against (project memory, "low_yield_families_workflow", SC-divorce
update): the OLD backfill called load_board() -- a full Listing with its FULL raw dict for every
row on the board, SC-eligible or not -- then wrote the whole board back via write_artifact()
after EVERY round (up to MAX_ROUNDS_DEFAULT=60 times). On VM2 it climbed to ~22GB RSS (~93% of
VM2's 22GB RAM) and was killed before it could OOM the box.

The axis that actually matters here is NOT row count (unlike backfill_builder_distress's liensnc
slice, SC is 56% of this board -- there is no small fixed subset to narrow to) but PER-ROW RAW
PAYLOAD SIZE: this board's SC rows average ~4.4KB of raw JSON each, for ~509,502 SC-eligible rows
(~2.2GB of raw text alone before any Python-object inflation). The fix's actual memory-safety
property is that pass 1 (scan_thin) extracts only ~13 small scalar fields per SC-eligible row --
NEVER the row's raw dict -- so its cost per row is a small, FIXED constant regardless of how big
that row's real raw payload is; only pass 2 (fetch_full_rows) retains full raw, and only for the
<=cap rows pass 1 already selected, never for the whole SC-eligible population. The tests below
prove this directly on the axis that matters: raw payload SIZE per row (holding row counts
fixed), showing the OLD pattern's traced peak scales with it while the NEW pattern's does not --
not just "less memory at one size", but "memory bounded by the right variable".
"""
from __future__ import annotations

import gc
import sys
import tracemalloc
from datetime import datetime, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

from foreclosure_scraper import web_artifact as wa  # noqa: E402
from foreclosure_scraper.models import Listing, ListingType  # noqa: E402

import backfill_sc_divorce as B  # noqa: E402

CAP = 50  # pass-2's per-round cap in these fixtures -- realistically PER_CALL_CAP (3000) in
          # production, but a smaller number here makes pass-2's own bounded retention cost
          # visible against pass-1's, without changing what property is being demonstrated.


def _sc_lead(i: int, pad_len: int) -> Listing:
    return Listing(
        source="counties_sc.tax_delinquent", source_url=f"https://example.test/sc/{i}",
        listing_type=ListingType.TAX_LIEN, state="SC", county="Spartanburg",
        parcel_id=f"SC{i}", street_address=f"{i} Palmetto Way", zip_code="29301",
        owner_name=f"Person {i} Smith",
        raw={"vision": {"notes": "x" * pad_len}, "distress_stack": {"tier": None, "categories": []}},
    )


def _noise_lead(i: int, pad_len: int) -> Listing:
    return Listing(
        source="counties_nc.some_other_scraper", source_url=f"https://example.test/noise/{i}",
        listing_type=ListingType.FORECLOSURE_SALE, state="NC", county="Wake",
        parcel_id=f"NOISE{i}", street_address=f"{i} Noise Ave",
        raw={"vision": {"notes": "x" * pad_len},
             "cama": {"fields": {f"f{j}": j for j in range(20)}}},
    )


def _build_board(tmp_path_factory, n_sc: int, n_noise: int, pad_len: int) -> Path:
    docs = tmp_path_factory.mktemp("scd_board") / "docs"
    rows: list[Listing] = ([_sc_lead(i, pad_len) for i in range(n_sc)] +
                           [_noise_lead(i, pad_len) for i in range(n_noise)])
    wa.write_artifact(rows, {"notes": "sc_divorce memory fixture"}, docs_dir=docs)
    return docs


def _old_style_run(docs: Path) -> int:
    """Faithful reconstruction of the PRE-REWRITE backfill_sc_divorce.py's memory-relevant
    shape: load_board() (every row, SC-eligible or not, as a full Listing with full raw),
    then write_artifact() over the whole result -- exactly what the original did once per
    round. The actual network-calling enrich_sc_divorce() search phase is deliberately
    excluded here: it is bounded by `cap` either way and contributes nothing to the OOM risk,
    which is entirely in this full-board load+write I/O shape (the same reasoning
    test_board_load_memory.py applies to load_board()/write_artifact() directly)."""
    board = wa.load_board(docs)
    wa.write_artifact(board, {"notes": "old-style sc_divorce round"}, docs_dir=docs)
    return len(board)


def _new_style_run(docs: Path, cap: int = CAP) -> dict:
    """The NEW two-pass logic for one round: scan_thin() (pass 1, thin tuples only) ->
    _select_targets() -> fetch_full_rows() (pass 2, full raw, bounded by cap) -> a cheap
    stand-in for enrich_sc_divorce()'s _apply() mutation (no network -- the search phase
    itself is async/network-bound and memory-irrelevant, exactly as excluded from
    _old_style_run above) -> build_patches() -> patch_existing_rows(). Mirrors
    backfill_sc_divorce.main()'s per-round core."""
    thin, scanned = B.scan_thin(docs)
    selected, pending = B._select_targets(thin, cap=cap)
    want_keys = {k for k in (B._dedupe_key_of_thin(r) for r in selected) if k is not None}
    candidates, keys, before = B.fetch_full_rows(docs, want_keys)

    now = datetime.now(timezone.utc)
    for li in candidates:
        li.raw["divorce"] = {"fetched_at": now.isoformat(), "case_count": 0}

    patches, _collisions = B.build_patches(candidates, keys, before)
    with B.board_lock(docs.parent, owner="test_new_style_sc_divorce", wait=5, poll=1):
        result = B.patch_existing_rows(
            patches, {"notes": "new-style sc_divorce round"}, docs_dir=docs)
    return {"scanned": scanned, "sc_eligible": len(thin), "selected": len(candidates),
            "patched": result.get("applied", 0)}


def _traced_peak(fn):
    gc.collect()
    tracemalloc.start()
    try:
        result = fn()
        _current, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    return peak, result


@pytest.mark.parametrize("pad_len", [1500, 12000])
def test_new_style_traces_meaningfully_less_memory_than_old_style(tmp_path_factory, pad_len):
    """1,000 SC-eligible rows + 300 noise rows, at two raw-payload sizes (1,500B -- near this
    board's own measured ~4.4KB/row average -- and 12,000B, an outsized-payload row). At both
    sizes the new two-pass path should use meaningfully less traced peak memory than the old
    full-load/full-write path, because pass 2 retains full raw for only `cap`=50 rows instead
    of all 1,300."""
    docs = _build_board(tmp_path_factory, n_sc=1000, n_noise=300, pad_len=pad_len)
    old_peak, old_n = _traced_peak(lambda: _old_style_run(docs))
    assert old_n == 1300
    del old_n
    gc.collect()

    docs2 = _build_board(tmp_path_factory, n_sc=1000, n_noise=300, pad_len=pad_len)
    new_peak, new_result = _traced_peak(lambda: _new_style_run(docs2))
    assert new_result["sc_eligible"] == 1000
    assert new_result["selected"] == CAP
    del new_result
    gc.collect()

    old_mb = old_peak / (1024 * 1024)
    new_mb = new_peak / (1024 * 1024)
    assert new_mb < old_mb * 0.65, (
        f"new-style ({new_mb:.1f} MB traced peak) should use meaningfully less memory than "
        f"old-style load_board()+write_artifact() ({old_mb:.1f} MB traced peak) at pad_len="
        f"{pad_len} -- the improvement did not show up as expected"
    )


def test_new_style_peak_does_not_scale_with_raw_payload_size_the_way_old_style_does(
        tmp_path_factory):
    """THE key structural claim: old-style RETAINS a full Listing with full raw for every one
    of the 1,300 rows (load_board() builds them all, write_artifact() serializes them all), so
    its peak scales with per-row raw payload size. New-style's pass 1 (scan_thin) extracts only
    ~13 scalar fields per SC-eligible row -- never the raw dict -- and pass 2 (fetch_full_rows)
    retains full raw for only the cap=50 selected rows, so growing every row's payload 40x
    (300B -> 12,000B) should barely move new-style's peak while clearly moving old-style's.
    This is the real-incident axis: SC rows average ~4.4KB of raw JSON each across ~509,502
    eligible rows on the real board -- row COUNT was never the problem, PER-ROW SIZE was."""
    small_docs = _build_board(tmp_path_factory, n_sc=1000, n_noise=300, pad_len=300)
    big_docs = _build_board(tmp_path_factory, n_sc=1000, n_noise=300, pad_len=12_000)  # 40x

    old_small_peak, _ = _traced_peak(lambda: _old_style_run(small_docs))
    gc.collect()
    old_big_peak, _ = _traced_peak(lambda: _old_style_run(big_docs))
    gc.collect()

    small_docs2 = _build_board(tmp_path_factory, n_sc=1000, n_noise=300, pad_len=300)
    big_docs2 = _build_board(tmp_path_factory, n_sc=1000, n_noise=300, pad_len=12_000)
    new_small_peak, _ = _traced_peak(lambda: _new_style_run(small_docs2))
    gc.collect()
    new_big_peak, _ = _traced_peak(lambda: _new_style_run(big_docs2))
    gc.collect()

    old_growth = old_big_peak / old_small_peak
    new_growth = new_big_peak / new_small_peak

    assert old_growth > 2.5, (
        f"sanity check on the OLD pattern: its traced peak should grow substantially with the "
        f"40x per-row payload increase (measured {old_growth:.2f}x) -- if it doesn't, this "
        f"fixture isn't exercising the full-board raw retention the real incident actually hit"
    )
    assert new_growth < 2.5, (
        f"new-style's traced peak grew {new_growth:.2f}x when every row's raw payload grew "
        f"40x -- it should grow nowhere near that, because pass 1 never retains a row's raw "
        f"dict at all, and pass 2 retains full raw for only {CAP} rows regardless of their size"
    )
    assert new_growth < old_growth * 0.6, (
        f"new-style's traced peak grew {new_growth:.2f}x on a 40x per-row payload increase, "
        f"old-style grew {old_growth:.2f}x on the SAME two boards -- new-style should grow "
        f"meaningfully less than old-style since its peak is bounded by cap ({CAP}), not by "
        f"how big each of the 1,300 rows' raw payloads are"
    )
