"""Empirical memory proof for scripts/backfill_builder_distress.py's 2026-12-14 streaming
rewrite, same method as tests/test_board_load_memory.py (tracemalloc, not OS RSS -- see that
file's own docstring for why: this machine's background load makes subprocess RSS vary run to
run, while tracemalloc's traced-byte counts are exact and reproducible).

THE REAL INCIDENT this guards against (project memory, "builder_distress near-OOM",
2026-12-09): the OLD backfill called load_board() -- a full Listing for every row on the
board, liensnc or not -- then write_artifact() over the whole result. On VM2 (22GB RAM) that
grew to 20.6GB / 91.9% of total RAM in 17 minutes and was killed before it could OOM the box.

The fix scopes memory to the liensnc row count (a FIXED ~6% slice of the board, 56,452 of
913K+ rows at last count), not to the board's total size. The test below proves that
directly: it builds two synthetic boards with the SAME liensnc row count but a DIFFERENT
(much larger) amount of non-liensnc "noise", and shows the OLD pattern's traced peak grows
with the noise while the NEW pattern's does not -- not just "less memory at one size", but
"memory bounded by the right variable".
"""
from __future__ import annotations

import gc
import tracemalloc
from pathlib import Path

import pytest

from foreclosure_scraper import web_artifact as wa
from foreclosure_scraper.board_stream import iter_board_rows
from foreclosure_scraper.enrichment_lead_signals import enrich_lead_signals
from foreclosure_scraper.models import Listing, ListingType

PAD_LEN = 2_000  # realistic-ish per-row raw payload width (this board's own measured
                  # average is ~4-6 KB/row of raw JSON; this is deliberately in that range)


def _noise_lead(i: int) -> Listing:
    pad = "x" * PAD_LEN
    return Listing(
        source="counties_nc.some_other_scraper", source_url=f"https://example.test/noise/{i}",
        listing_type=ListingType.FORECLOSURE_SALE, state="NC", county="Wake",
        parcel_id=f"NOISE{i}", street_address=f"{i} Noise Ave",
        raw={"vision": {"notes": pad}, "cama": {"fields": {f"f{j}": j for j in range(20)}},
             "distress_stack": {"tier": "warm", "score": 40, "stack": 1,
                                "signals": ["recorded_debt"], "categories": ["FINANCIAL"]}},
    )


def _liensnc_lead(i: int, addr: str) -> Listing:
    return Listing(
        source="liensnc", source_url=f"https://example.test/liensnc/{i}",
        listing_type=ListingType.LIEN_CLAIM, state="NC", county="Mecklenburg",
        parcel_id=f"LN{i}", street_address=addr, zip_code="28202",
        raw={"liensnc": {"related_filings": "No"}},
    )


def _build_board(tmp_path_factory, n_noise: int, n_liensnc_clusters: int = 25,
                 cluster_size: int = 4) -> Path:
    docs = tmp_path_factory.mktemp("bd_board") / "docs"
    rows: list[Listing] = [_noise_lead(i) for i in range(n_noise)]
    i = 0
    for c in range(n_liensnc_clusters):
        addr = f"{c} CLUSTER CT"
        for _ in range(cluster_size):
            rows.append(_liensnc_lead(i, addr))
            i += 1
    wa.write_artifact(rows, {"notes": "builder_distress memory fixture"}, docs_dir=docs)
    return docs


def _old_style_run(docs: Path) -> dict:
    """Faithful reconstruction of the PRE-REWRITE backfill_builder_distress.py: load_board()
    (every row, liensnc or not), filter to liensnc in Python, flag, enrich_lead_signals() over
    the WHOLE board, write_artifact() over the whole result."""
    import collections

    board = wa.load_board(docs)
    liensnc_rows = [li for li in board if "liensnc" in str(getattr(li, "source", "") or "")]
    counts: collections.Counter = collections.Counter()
    for li in liensnc_rows:
        a = (li.street_address or "").strip().upper()
        if a:
            counts[a] += 1
    for li in liensnc_rows:
        raw = li.raw if isinstance(li.raw, dict) else {}
        blk = raw.get("liensnc") or {}
        a = (li.street_address or "").strip().upper()
        cluster = bool(a) and counts.get(a, 0) >= 2
        related = str(blk.get("related_filings", "")).strip().lower() == "yes"
        if not (cluster or related):
            continue
        if not raw.get("builder_distress"):
            raw["builder_distress"] = {"related_filings": related, "cluster": cluster,
                                       "source": "liensnc"}
        li.raw = raw
    enrich_lead_signals(board)
    wa.write_artifact(board, {"notes": "old-style builder_distress"}, docs_dir=docs)
    return {"board": len(board), "liensnc": len(liensnc_rows)}


def _new_style_run(docs: Path) -> dict:
    """The NEW streaming logic: stream the board, keep only liensnc rows, flag, re-score just
    those, patch_existing_rows() with only the changed ones. Mirrors backfill_builder_distress.
    main()'s core (not a subprocess call -- importing+running main() would re-parse argv/sys
    state awkwardly inside a tracemalloc block; the logic itself is what's under test)."""
    import collections
    import copy

    _IDENTITY_FIELDS = ("state", "county", "parcel_id", "street_address", "zip_code",
                        "case_number", "source_url")
    _RAW_WATCH_KEYS = ("builder_distress", "signal_stack", "intent_score", "intent_band")

    rows: list[Listing] = []
    keys: list = []
    before: list[dict] = []
    scanned = 0
    for rec in iter_board_rows(docs / "listings.json.gz"):
        scanned += 1
        if "liensnc" not in str(rec.get("source") or ""):
            continue
        li = Listing.model_construct(
            **{k: rec.get(k) for k in _IDENTITY_FIELDS}, source=rec.get("source"),
            raw=rec.get("raw") if isinstance(rec.get("raw"), dict) else {})
        rows.append(li)
        try:
            keys.append(li.dedupe_key())
        except Exception:  # noqa: BLE001
            keys.append(None)
        raw = li.raw if isinstance(li.raw, dict) else {}
        before.append(copy.deepcopy({k: raw.get(k) for k in _RAW_WATCH_KEYS}))

    counts: collections.Counter = collections.Counter()
    for li in rows:
        a = (getattr(li, "street_address", None) or "").strip().upper()
        if a:
            counts[a] += 1
    for li in rows:
        raw = li.raw if isinstance(li.raw, dict) else {}
        blk = raw.get("liensnc") or {}
        a = (getattr(li, "street_address", None) or "").strip().upper()
        cluster = bool(a) and counts.get(a, 0) >= 2
        related = str(blk.get("related_filings", "")).strip().lower() == "yes"
        if not (cluster or related):
            continue
        if not raw.get("builder_distress"):
            raw["builder_distress"] = {"related_filings": related, "cluster": cluster,
                                       "source": "liensnc"}
        li.raw = raw

    enrich_lead_signals(rows)

    key_counts: dict = {}
    for k in keys:
        if k is not None:
            key_counts[k] = key_counts.get(k, 0) + 1
    patches: dict = {}
    for li, key, b4 in zip(rows, keys, before):
        raw = li.raw if isinstance(li.raw, dict) else {}
        after = {k: raw.get(k) for k in _RAW_WATCH_KEYS}
        changed = {k: v for k, v in after.items() if v != b4.get(k)}
        if not changed or key is None or key_counts.get(key, 0) > 1:
            continue
        patches[key] = {"raw": changed}

    with wa.board_lock(docs.parent, owner="test_new_style"):
        result = wa.patch_existing_rows(
            patches, {"notes": "new-style builder_distress"}, docs_dir=docs)
    return {"scanned": scanned, "liensnc": len(rows), "patched": result.get("applied", 0)}


def _traced_peak(fn):
    gc.collect()
    tracemalloc.start()
    try:
        result = fn()
        _current, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    return peak, result


@pytest.mark.parametrize("n_noise", [2_000, 8_000])
def test_new_style_traces_meaningfully_less_memory_than_old_style(tmp_path_factory, n_noise):
    docs = _build_board(tmp_path_factory, n_noise=n_noise)
    old_peak, old_result = _traced_peak(lambda: _old_style_run(docs))
    assert old_result["liensnc"] == 100
    del old_result
    gc.collect()

    docs2 = _build_board(tmp_path_factory, n_noise=n_noise)
    new_peak, new_result = _traced_peak(lambda: _new_style_run(docs2))
    assert new_result["liensnc"] == 100
    del new_result
    gc.collect()

    old_mb = old_peak / (1024 * 1024)
    new_mb = new_peak / (1024 * 1024)
    assert new_mb < old_mb * 0.5, (
        f"new-style ({new_mb:.1f} MB traced peak) should use meaningfully less memory than "
        f"old-style load_board()+write_artifact() ({old_mb:.1f} MB traced peak) at {n_noise:,} "
        f"noise rows + 100 liensnc rows -- the improvement did not show up as expected"
    )


def test_new_style_peak_does_not_scale_with_noise_row_count_the_way_old_style_does(
        tmp_path_factory):
    """THE key structural claim: old-style RETAINS a full Listing for every noise row for the
    whole pass (load_board() builds them all, write_artifact() serializes them all), so its
    peak scales with noise count. New-style streams noise rows through as transient dicts it
    never keeps a reference to -- some of that transient parsing cost still shows up in
    tracemalloc's peak (it is a real pass over every byte, not a free no-op), so this does NOT
    assert new-style is perfectly flat, only that it grows MUCH LESS than proportionally
    (nowhere near the 4x noise multiplier, and meaningfully less than old-style's own growth
    on the exact same two board sizes)."""
    small_docs = _build_board(tmp_path_factory, n_noise=1_500)
    big_docs = _build_board(tmp_path_factory, n_noise=6_000)  # 4x the noise, same liensnc count

    old_small_peak, _ = _traced_peak(lambda: _old_style_run(small_docs))
    gc.collect()
    old_big_peak, _ = _traced_peak(lambda: _old_style_run(big_docs))
    gc.collect()

    small_docs2 = _build_board(tmp_path_factory, n_noise=1_500)
    big_docs2 = _build_board(tmp_path_factory, n_noise=6_000)
    new_small_peak, _ = _traced_peak(lambda: _new_style_run(small_docs2))
    gc.collect()
    new_big_peak, _ = _traced_peak(lambda: _new_style_run(big_docs2))
    gc.collect()

    old_growth = old_big_peak / old_small_peak
    new_growth = new_big_peak / new_small_peak

    assert old_growth > 2.5, (
        f"sanity check on the OLD pattern: its traced peak should grow roughly with the 4x "
        f"noise increase (measured {old_growth:.2f}x) -- if it doesn't, this fixture isn't "
        f"exercising the full-board materialization the real incident actually hit"
    )
    assert new_growth < 2.5, (
        f"new-style's traced peak grew {new_growth:.2f}x when noise rows grew 4x -- it should "
        f"grow nowhere near the 4x noise multiplier, because it never materializes non-liensnc "
        f"rows as Listings at all (only transient per-row parsing of them, immediately discarded)"
    )
    assert new_growth < old_growth * 0.75, (
        f"new-style's traced peak grew {new_growth:.2f}x on a 4x noise increase, old-style grew "
        f"{old_growth:.2f}x on the SAME two boards -- new-style should grow meaningfully less "
        f"than old-style since its peak is bounded by the (unchanged) liensnc count, not noise"
    )
