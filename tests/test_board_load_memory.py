"""audit O13's real fix (2026-09-29): load_board()/read_board_records() used to do a plain
json.loads() of the whole board file, THEN (for load_board()) build a completely separate
Listing-validation graph from it, both alive in memory at the same time. Against the real
board (217,773 rows, 2.52 GB listings.json + 249 MB listings_detail.json) that combination
measured at 26.3 GB peak RSS and never finished; see BoardLoadTooLarge's and
web_artifact._iter_board_records's docstrings for the full incident.

The fix streams both files (board_parts.iter_plain_rows / iter_gz_rows / iter_rows: an
incremental JSON-array decoder that never holds the whole file's text or the whole parsed
list in memory at once) and merges the lazy-detail sidecar in as rows arrive, so load_board()
validates each row into a Listing and lets the raw dict become garbage immediately, rather
than keeping a full list[dict] alive for the whole pass.

These tests demonstrate the improvement is real, not just structurally different:

  1. test_load_board_traces_meaningfully_less_memory_than_the_old_double_materialization runs
     a faithful reconstruction of the OLD (pre-audit-O13) implementation and the CURRENT
     load_board() against the SAME synthetic board, in the SAME process, and compares
     tracemalloc's traced peak for each. tracemalloc is used instead of resource.getrusage/RSS
     because this machine (an 8 GB Mac that runs other things during a normal session --
     CLAUDE.md's memory-safety notes) is often under enough background memory pressure that
     OS-level RSS for a subprocess varies run to run (observed: +/-15% between trials at this
     test's scale from macOS's own memory compression alone) -- tracemalloc's counts are exact
     Python-allocator byte counts and were observed bit-for-bit IDENTICAL across repeated
     trials in a quick probe, which is what a non-flaky assertion needs.

  2. test_open_board_source_rows_is_lazy_not_an_eager_full_read proves the new reader really
     is a streaming generator (cheap to open, proportional-to-size to drain), which is WHY the
     memory result in (1) holds -- an eager reader could not show that gap no matter what was
     done with its result afterward.

WHY THE MEASURED RATIO HERE (~25-30% less peak) IS SMALLER THAN THE REAL INCIDENT'S 26.3 GB:
at this test's safe, moderate scale, a pydantic Listing's own per-row overhead is a big enough
share of the total that removing the SECOND (raw dict) copy is a real but partial win, not a
2x-or-more one. At the real board's scale (217,773 rows) the old code did not just use ~2x the
memory -- it measured GC-thrashing (RSS oscillating in a sawtooth, never completing in 240s),
which is a super-linear pathology from the garbage collector repeatedly re-scanning a huge,
long-lived object graph as hundreds of thousands of ephemeral parse allocations churn around
it. Streaming avoids that pathology by design (each row's raw dict is short-lived, gen0
garbage, never added to the huge long-lived graph the collector has to re-walk), which a
linear small-scale test cannot reproduce -- it can only show that the STRUCTURAL double-copy
this fix removes is real and measurable, which is what it does.

A moderate row count and payload (not the real board's 217K rows / 2.5GB) is used deliberately
so this test is safe to run unattended, including inside a full-suite run. The real-board-scale
measurement (subset loads at 20K/60K/120K rows, extrapolated to 217K) is recorded where
BOARD_LOAD_MAX_SOURCE_MB is set, in web_artifact.py -- run by hand, once, under close memory
monitoring, not as an automated test.
"""
from __future__ import annotations

import gc
import json
import shutil
import time
import tracemalloc
from datetime import datetime
from pathlib import Path

import pytest

from foreclosure_scraper import board_persist as bp
from foreclosure_scraper import web_artifact as wa
from foreclosure_scraper.board_persist import merge_prior_board as new_merge_prior_board
from foreclosure_scraper.models import Listing, ListingType

# Large enough for the fixed per-row overhead of a pydantic Listing (independent of payload
# size) to stop dominating the comparison, so the double-materialization this fix removes shows
# up clearly; small enough (~350-400 MB on disk) to be safe to allocate on an 8 GB Mac that may
# be running other things at the same time (CLAUDE.md's memory-safety notes). The padding size
# is chosen, not incidental: pad=6000 chars x ~4 padded fields approximates the real board's
# ~11.5 KB average raw-JSON-per-row (2.52 GB + 249 MB over 217,773 rows), because a smaller,
# unrealistically thin payload understates the win a real board actually gets.
N_ROWS = 10_000
PAD_LEN = 6_000


def _fat_lead(i: int) -> Listing:
    """A synthetic row shaped like a real one: some RAW_KEEP-whitelisted top-level detail
    (grade/calc/skip_trace -- stays in listings.json) plus a LAZY_DETAIL_KEYS block (comps --
    moves to listings_detail.json, index-aligned), padded to a realistic per-row size."""
    pad = "x" * PAD_LEN
    return Listing(
        source=f"src.{i % 3}", source_url=f"https://example.test/u{i}",
        listing_type=ListingType.FORECLOSURE_SALE, state="NC", county="Gaston",
        parcel_id=f"P{i}", street_address=f"{i} Main St",
        raw={
            "grade": {"overall": "B", "notes": pad},
            "calc": {"arv": 200000 + i, "rehab": 30000, "max_bid": 140000, "notes": pad},
            "skip_trace": {"owner": f"Owner {i}", "phone": "555-0100", "notes": pad},
            "comps": [{"addr": f"{i} Elm St", "sold_price": 190000 + i, "notes": pad}
                      for _ in range(3)],
        },
    )


@pytest.fixture(scope="module")
def big_board(tmp_path_factory):
    docs = tmp_path_factory.mktemp("big_board") / "docs"
    wa.write_artifact([_fat_lead(i) for i in range(N_ROWS)], {"notes": "memory test fixture"},
                      docs_dir=docs)
    size_mb = (docs / "listings.json").stat().st_size / (1024 * 1024)
    detail_mb = (docs / "listings_detail.json").stat().st_size / (1024 * 1024)
    assert size_mb > 50, f"fixture board is only {size_mb:.1f} MB -- too small to be meaningful"
    return docs, size_mb, detail_mb


def _old_style_load(docs: Path) -> list[Listing]:
    """A faithful reconstruction of the OLD (pre-audit-O13) read_board_records()/load_board():
    json.loads() the whole file, merge the sidecar by index, THEN build a completely separate
    list of validated Listings from the merged dicts -- both fully alive at once. This is not
    the code under test; it exists only so the CURRENT streaming implementation has something
    real to be measured against."""
    records = json.loads((docs / "listings.json").read_text())
    details = json.loads((docs / "listings_detail.json").read_text())
    for i, rec in enumerate(records):
        if i < len(details) and isinstance(details[i], dict) and details[i]:
            raw = rec.get("raw")
            if isinstance(raw, dict):
                raw.update(details[i])
    return [Listing.model_validate(r) for r in records]


def _traced_peak(fn) -> tuple[int, object]:
    """Run fn() with tracemalloc active, return (peak traced bytes, fn's result). gc.collect()
    before and after so neither call's result nor GC timing pollutes the other's measurement."""
    gc.collect()
    tracemalloc.start()
    try:
        result = fn()
        _current, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    return peak, result


def test_load_board_traces_meaningfully_less_memory_than_the_old_double_materialization(big_board):
    docs, size_mb, detail_mb = big_board

    old_peak, old_result = _traced_peak(lambda: _old_style_load(docs))
    n_old = len(old_result)
    del old_result
    gc.collect()

    new_peak, new_result = _traced_peak(lambda: wa.load_board(docs))
    n_new = len(new_result)
    del new_result
    gc.collect()

    assert n_old == n_new == N_ROWS, "both loaders must see the same board"

    old_mb = old_peak / (1024 * 1024)
    new_mb = new_peak / (1024 * 1024)

    # Real, not structural: tracemalloc reports ACTUAL bytes the Python allocator handed out
    # during each call, not an inference from the code's shape. 0.85 is a deliberately loose
    # threshold relative to what was actually measured while tuning this test (~0.72-0.75) --
    # this asserts the improvement is real and comfortably reproducible, without pinning an
    # exact ratio that would make the test brittle to unrelated future changes.
    assert new_mb < old_mb * 0.85, (
        f"streaming load_board() ({new_mb:.0f} MB traced peak) should use meaningfully less "
        f"memory than the old double-materialization ({old_mb:.0f} MB traced peak) on a "
        f"{size_mb:.0f} MB + {detail_mb:.0f} MB board of {N_ROWS:,} rows -- "
        f"the improvement did not show up as expected"
    )


def test_open_board_source_rows_is_lazy_not_an_eager_full_read(big_board):
    """Proves _open_board_source_rows() -- what load_board()/read_board_records() now use in
    place of the old eager _read_board_json_ex() -- really is a streaming generator: opening it
    is cheap regardless of file size, and the bulk of the size-proportional cost only appears
    once the iterator is actually drained. This is WHY the peak-memory result above holds: an
    eager reader could not show this gap no matter what was done with its result afterward."""
    docs, size_mb, _ = big_board
    t0 = time.perf_counter()
    used, rows_iter = wa._open_board_source_rows(docs / "listings.json")
    open_s = time.perf_counter() - t0

    t0 = time.perf_counter()
    rows = list(rows_iter)
    drain_s = time.perf_counter() - t0

    assert len(rows) == N_ROWS
    assert used.exists()
    # "open" is not free -- the manifest-verification path hashes the whole plain file
    # (board_load_size_state / _file_matches_manifest's sha256 check) before handing back the
    # generator, so it IS proportional to file size too. But hashing raw bytes is far cheaper
    # per byte than incrementally decoding JSON and building N_ROWS Listing-shaped dicts, so
    # opening should still be a small fraction of draining (measured on this machine at this
    # scale: 6-8x; 3x is a conservative floor that leaves headroom for a busier run).
    assert open_s * 3 < drain_s, (
        f"opening the row iterator ({open_s:.4f}s) should be meaningfully cheaper than "
        f"draining {size_mb:.0f} MB through it ({drain_s:.4f}s) -- if it isn't, "
        f"_open_board_source_rows stopped being lazy and is reading the file eagerly again"
    )


# ===========================================================================
# append_new_rows() (task_0658b33b, follow-up to the fix above): landing a SMALL number of new
# rows should not need load_board()'s full list[Listing] of the EXISTING rows at all. These
# tests are the append_new_rows() counterpart of the two above: same tracemalloc method, same
# safe synthetic scale (this file's big_board fixture), for the same reason (a deterministic,
# CI-safe number instead of RSS/subprocess measurement that varies under this machine's real
# background load).
#
# THE REAL-BOARD-SCALE NUMBERS (real board slices at 20K/40K rows, via board_parts.iter_plain_rows
# and macOS's `/usr/bin/time -l` peak-footprint, the same way the load_board() ceiling above was
# calibrated) are recorded where BOARD_APPEND_MAX_SOURCE_MB is set, in web_artifact.py -- run by
# hand, once, under close memory monitoring on an 8 GB Mac already under real background load,
# not as an automated test. The headline finding there: skipping Listing.model_validate() ALONE
# was a much smaller win than expected (~5.0x peak-footprint:source-size, barely under
# load_board()'s ~4.4-5.0x); discarding each row's PARSED FORM immediately after re-encoding it
# to bytes, rather than keeping any full-length list of parsed rows alive at all (dict or
# Listing), is what actually cuts the ratio to about half. This test's smaller, synthetic scale
# reproduces that same structural comparison deterministically.
# ===========================================================================

def _fresh_copy(docs: Path, tmp_path_factory) -> Path:
    """An independent copy of `docs` so two destructive measurements (each appends to /
    rewrites its own copy of the board) never share state or interfere with each other or with
    the other tests sharing the module-scoped big_board fixture."""
    dst = tmp_path_factory.mktemp("copy") / "docs"
    shutil.copytree(docs, dst)
    return dst


def _new_lead(pad_len: int = PAD_LEN) -> Listing:
    pad = "x" * pad_len
    return Listing(
        source="src.new", source_url="https://example.test/u_new",
        listing_type=ListingType.FORECLOSURE_SALE, state="NC", county="Gaston",
        parcel_id="P_NEW", street_address="1 New St",
        raw={"grade": {"overall": "A", "notes": pad}},
    )


def test_append_new_rows_traces_meaningfully_less_memory_than_load_board_then_write(
        big_board, tmp_path_factory):
    docs, size_mb, detail_mb = big_board

    def _old_style_apply() -> int:
        """The pattern append_new_rows() replaces: load the WHOLE existing board as Listings,
        append the new one in Python, rewrite the whole board -- run_scoped_scrapers.py's old
        apply_rows() -> write_artifact(existing + fresh, ...)."""
        d = _fresh_copy(docs, tmp_path_factory)
        rows = wa.load_board(d)
        wa.write_artifact(rows + [_new_lead()], {"notes": "old-style append"}, docs_dir=d)
        return len(rows) + 1

    def _new_style_apply() -> int:
        d = _fresh_copy(docs, tmp_path_factory)
        stats = wa.append_new_rows([_new_lead()], {"notes": "new-style append"}, docs_dir=d)
        return stats["total_after"]

    old_peak, old_total = _traced_peak(_old_style_apply)
    gc.collect()
    new_peak, new_total = _traced_peak(_new_style_apply)
    gc.collect()

    assert old_total == new_total == N_ROWS + 1, "both paths must land the same final board"

    old_mb = old_peak / (1024 * 1024)
    new_mb = new_peak / (1024 * 1024)

    # Loose threshold for the same reason as the load_board() comparison above: this asserts a
    # real, reproducible improvement without pinning an exact ratio a future unrelated change
    # could trip. At this synthetic scale the measured margin was much wider than 0.85 (append
    # never builds a single Listing for the EXISTING rows, where load_board() built N_ROWS of
    # them) -- 0.85 leaves headroom without making the assertion toothless.
    assert new_mb < old_mb * 0.85, (
        f"append_new_rows() ({new_mb:.0f} MB traced peak) should use meaningfully less memory "
        f"than load_board()+write_artifact() ({old_mb:.0f} MB traced peak) to land ONE new row "
        f"onto a {size_mb:.0f} MB + {detail_mb:.0f} MB board of {N_ROWS:,} existing rows -- "
        f"the improvement did not show up as expected"
    )


def test_append_new_rows_never_validates_existing_rows_into_listings(big_board, tmp_path_factory,
                                                                      monkeypatch):
    """Structural proof, not just a memory-size inference: patch Listing.model_validate to
    count its calls, then append one new row to a board of N_ROWS existing ones. ZERO calls
    must happen -- the new row arrives already validated (a Listing the caller built), so
    append_new_rows() has no reason to validate it again, and it must never validate any of the
    N_ROWS existing rows either (that is the actual guarantee this function exists to provide;
    the memory result above is a consequence of it, not a separate claim). A regression that
    started re-validating existing rows (e.g. a future edit that routes them through
    load_board()-style logic by mistake) would turn this into N_ROWS calls, not a subtle
    memory-only change that only shows up on the real 217K-row board."""
    docs, _, _ = big_board
    d = _fresh_copy(docs, tmp_path_factory)

    calls = {"n": 0}
    orig_validate = Listing.model_validate.__func__

    def counting_validate(cls, *a, **k):
        calls["n"] += 1
        return orig_validate(cls, *a, **k)

    monkeypatch.setattr(Listing, "model_validate", classmethod(counting_validate))
    stats = wa.append_new_rows([_new_lead()], {"notes": "t"}, docs_dir=d)
    assert stats["written"] is True
    assert calls["n"] == 0, (
        f"append_new_rows() called Listing.model_validate() {calls['n']} times while landing "
        f"1 new row onto {N_ROWS:,} existing ones -- it must never validate ANY row (new rows "
        f"arrive pre-validated; existing rows must never be validated at all)"
    )


# ===========================================================================
# patch_existing_rows() (follow-up to append_new_rows(), 2026-09-29): mutating a SMALL, known
# subset of EXISTING rows in place -- resolver_backfill_parcel.py's real shape -- should not
# need load_board()'s full list[Listing] of the OTHER, untouched rows either. These tests are
# the patch_existing_rows() counterpart of the append_new_rows() section above: same tracemalloc
# method, same safe synthetic scale (this file's big_board fixture), for the same reason.
#
# THE REAL-BOARD-SCALE NUMBERS (synthetic boards sized to the real board's own ~12.7 KB/row
# average -- NOT this file's fatter _fat_lead() padding, which measured too heavy for a clean
# comparison at 20K/40K rows -- patched with ~1,200 pending patches, resolver_backfill_parcel.py's
# real per-checkpoint scale, run as a monitored child process and measured with BOTH RSS (`ps -o
# rss=` polling) AND macOS's real physical footprint (`sample <pid> 1 -f <file>`, the corrected
# methodology after load_board()'s RSS-looked-safe-but-footprint-was-11.1-GB incident) are
# recorded where BOARD_PATCH_MAX_SOURCE_MB is set, in web_artifact.py -- run by hand, once, not
# as an automated test. Headline finding: patch_existing_rows() measured statistically identical
# to append_new_rows() at 20,000 rows (2.39x footprint:source, both) and about 17% LESS
# footprint-efficient at 40,000 rows (2.29x vs append's 1.96x) -- close enough that assuming
# equality would have been a reasonable guess, but not proven, which is exactly why it earned its
# own measured ceiling instead.
# ===========================================================================

def _patch_for(li: Listing) -> dict:
    """A small, well-typed field update -- resolver_backfill_parcel.py's real shape: a resolved
    parcel_id plus a small provenance dict merged into raw, keyed by the row's OWN
    dedupe_key() (computed before any patch, exactly as patch_existing_rows() requires)."""
    return {li.dedupe_key(): {"parcel_id": "P_PATCHED",
                              "raw": {"parcel_from_geo": {"source": "test", "lat": 35.0,
                                                          "lng": -81.0}}}}


def test_patch_existing_rows_traces_meaningfully_less_memory_than_load_board_then_write(
        big_board, tmp_path_factory):
    docs, size_mb, detail_mb = big_board

    def _old_style_patch() -> int:
        """The pattern patch_existing_rows() replaces: load the WHOLE existing board as
        Listings, mutate the one matching row in Python, rewrite the whole board -- the
        load_board() -> mutate -> write_artifact() shape resolver_backfill_parcel.py used
        before this fix."""
        d = _fresh_copy(docs, tmp_path_factory)
        rows = wa.load_board(d)
        rows[0].parcel_id = "P_PATCHED"
        rows[0].raw["parcel_from_geo"] = {"source": "test", "lat": 35.0, "lng": -81.0}
        wa.write_artifact(rows, {"notes": "old-style patch"}, docs_dir=d)
        return len(rows)

    def _new_style_patch() -> int:
        d = _fresh_copy(docs, tmp_path_factory)
        first = wa.load_board(d)[0]      # read once, off the loop, just to get its identity
        stats = wa.patch_existing_rows(_patch_for(first), {"notes": "new-style patch"},
                                       docs_dir=d)
        return stats["total_after"]

    old_peak, old_total = _traced_peak(_old_style_patch)
    gc.collect()
    new_peak, new_total = _traced_peak(_new_style_patch)
    gc.collect()

    assert old_total == new_total == N_ROWS, "both paths must land the same final board"

    old_mb = old_peak / (1024 * 1024)
    new_mb = new_peak / (1024 * 1024)

    # _new_style_patch()'s traced peak includes one load_board() call just to fetch the target
    # row's identity (not part of what patch_existing_rows() itself does -- a real caller like
    # resolver_backfill_parcel.py already has the identity from its own board_stream-based scan,
    # never a full load_board()), so this comparison is already handicapped against
    # patch_existing_rows() and the gap would be wider without that. 0.85 is the same
    # deliberately loose threshold the append_new_rows() comparison above uses.
    assert new_mb < old_mb * 0.85, (
        f"patch_existing_rows() ({new_mb:.0f} MB traced peak) should use meaningfully less "
        f"memory than load_board()+write_artifact() ({old_mb:.0f} MB traced peak) to mutate ONE "
        f"existing row on a {size_mb:.0f} MB + {detail_mb:.0f} MB board of {N_ROWS:,} rows -- "
        f"the improvement did not show up as expected"
    )


MERGE_N_ROWS = 8_000
MERGE_PAD_LEN = 150
NOW = datetime(2026, 12, 14)  # fixed, like every other merge_prior_board() test's NOW --
# merge_prior_board() defaults `now` to datetime.utcnow() when omitted, so two calls made
# moments apart (as the shared-keys A/B test below does) would otherwise disagree on any
# now-derived field and fail a dump-equality assertion for a reason that has nothing to do
# with what is actually under test.


def _varied_lead(i: int, pad_len: int = MERGE_PAD_LEN) -> Listing:
    """Shaped like _fat_lead() (same realistic per-row padding), but with county/zip VARIED
    across rows instead of fixed to one ("Gaston"/no zip). dedupe()'s own pass-2 fuzzy match
    blocks candidates by zip and by (county, state) -- see dedupe.py's own "BLOCKING
    OPTIMIZATION" comment: 'Without this, merge_prior_board on 94K+22K hangs for hours'. A
    fixture where EVERY row shares one (county, state) defeats that blocking entirely (the
    whole board becomes one block) and reproduces exactly that hang at this test's scale -- this
    is what _fat_lead()'s OTHER users in this file never hit, because none of them call dedupe()
    at all. Varying county across 40 buckets and zip across 500 keeps each block's candidate set
    small, the way a real board's own geographic spread does."""
    pad = "x" * pad_len
    return Listing(
        source=f"src.{i % 3}", source_url=f"https://example.test/mv{i}",
        listing_type=ListingType.FORECLOSURE_SALE, state="NC", county=f"County{i % 40}",
        zip_code=f"{28801 + (i % 500)}", parcel_id=f"MP{i}", street_address=f"{i} Main St",
        raw={
            "grade": {"overall": "B", "notes": pad},
            "calc": {"arv": 200000 + i, "rehab": 30000, "max_bid": 140000, "notes": pad},
            "skip_trace": {"owner": f"Owner {i}", "phone": "555-0100", "notes": pad},
            "comps": [{"addr": f"{i} Elm St", "sold_price": 190000 + i, "notes": pad}
                      for _ in range(3)],
        },
    )


@pytest.fixture(scope="module")
def merge_board(tmp_path_factory):
    docs = tmp_path_factory.mktemp("merge_board") / "docs"
    wa.write_artifact([_varied_lead(i) for i in range(MERGE_N_ROWS)],
                      {"notes": "merge_prior_board memory test fixture"}, docs_dir=docs)
    size_mb = (docs / "listings.json").stat().st_size / (1024 * 1024)
    detail_mb = (docs / "listings_detail.json").stat().st_size / (1024 * 1024)
    return docs, size_mb, detail_mb


def test_merge_prior_board_traces_meaningfully_less_memory_than_load_board_then_dedupe(
        merge_board):
    """board_persist.merge_prior_board() (2026-10-04 streaming rewrite): folding a fresh scrape
    into the published board used to call load_board() (the WHOLE existing board as Listings)
    and then run dedupe() over a DOUBLED fresh+prior combined list on top of that -- see
    web_artifact.BOARD_PRIOR_MERGE_MAX_SOURCE_MB's comment for the real incident (the Oracle VM
    run that could never get past this step) this rewrite fixes. Same tracemalloc method as the
    append_new_rows()/patch_existing_rows() comparisons above; its own smaller, geographically
    varied fixture (merge_board, not big_board) so the OLD path's real dedupe() call -- the thing
    actually being measured here, unlike every other comparison in this file -- hits dedupe()'s
    zip/locale blocking the way a real board does, instead of degenerating into the O(n^2) fuzzy
    scan _varied_lead()'s own docstring describes.

    fresh here is a realistic MIX, not a single row: HALF share a parcel_id with an existing
    board row (so they actually exercise the matched/merge path, not just pass-through) and HALF
    are brand new -- proportioned like the real pipeline's fresh scrape against a board several
    times its size, scaled down to this fixture's MERGE_N_ROWS."""
    docs, size_mb, detail_mb = merge_board

    def _old_style_merge(fresh) -> list:
        """A faithful reconstruction of the ORIGINAL merge_prior_board(): load the WHOLE prior
        board as Listings, double it into a `fresh + prior` combined list, run dedupe() over
        that combined list. Omits the aging-loop post-processing (cheap, not what this
        comparison is measuring) -- the expensive part being compared is this load+combine+
        dedupe chain, unchanged from what board_persist.py actually did before 2026-10-04."""
        from foreclosure_scraper.dedupe import dedupe
        prior = wa.load_board(docs)
        combined = list(fresh) + list(prior)
        return dedupe(combined)

    def _fresh_batch() -> list[Listing]:
        half = MERGE_N_ROWS // 2
        matched = [
            Listing(source="src.fresh", source_url=f"https://example.test/fresh{i}",
                   listing_type=ListingType.FORECLOSURE_SALE, state="NC",
                   county=f"County{i % 40}", zip_code=f"{28801 + (i % 500)}",
                   parcel_id=f"MP{i}", street_address=f"{i} Main St",
                   raw={"grade": {"overall": "A"}})
            for i in range(0, MERGE_N_ROWS, 2)  # same parcel_id as half the board's rows
        ]
        new = [
            Listing(source="src.fresh", source_url=f"https://example.test/new{i}",
                   listing_type=ListingType.FORECLOSURE_SALE, state="NC",
                   county=f"County{i % 40}", zip_code=f"{28801 + (i % 500)}",
                   parcel_id=f"NEWP{i}", street_address=f"{i} New St",
                   raw={"grade": {"overall": "A"}})
            for i in range(len(matched))
        ]
        return matched + new

    old_peak, old_result = _traced_peak(lambda: _old_style_merge(_fresh_batch()))
    n_old = len(old_result)
    del old_result
    gc.collect()

    new_peak, new_result = _traced_peak(
        lambda: new_merge_prior_board(_fresh_batch(), docs_dir=docs)[0])
    n_new = len(new_result)
    del new_result
    gc.collect()

    # Both paths must land the same final count: MERGE_N_ROWS/2 matched (collapsed to one row
    # each) + MERGE_N_ROWS/2 fresh-only new siblings + MERGE_N_ROWS/2 untouched prior-only rows.
    expected_total = (MERGE_N_ROWS // 2) * 3
    assert n_old == n_new == expected_total, "both paths must land the same final board"

    old_mb = old_peak / (1024 * 1024)
    new_mb = new_peak / (1024 * 1024)

    # Loose threshold for the same reason as the other comparisons in this file: asserts a real,
    # reproducible improvement without pinning an exact ratio a future unrelated change could
    # trip. The streaming rewrite never builds a `combined` list (fresh+prior doubled) or any of
    # dedupe()'s full-board bucket/blocking/union-find structures, so the gap here is expected to
    # be wide; 0.85 leaves headroom without making the assertion toothless.
    assert new_mb < old_mb * 0.85, (
        f"merge_prior_board() ({new_mb:.0f} MB traced peak) should use meaningfully less memory "
        f"than load_board()+dedupe(combined) ({old_mb:.0f} MB traced peak) to fold "
        f"{MERGE_N_ROWS:,} fresh rows (half matched, half new) into a {size_mb:.0f} MB + "
        f"{detail_mb:.0f} MB board of {MERGE_N_ROWS:,} existing rows -- the improvement did not "
        f"show up as expected"
    )


def test_merge_prior_board_never_validates_terminal_rows_into_listings(big_board, tmp_path_factory,
                                                                        monkeypatch):
    """Structural proof, not just a memory-size inference: a prior row that is TERMINAL (dropped
    outright via the aging check: sold_confirmed here) must never be run through
    Listing.model_validate() at all -- the whole point of the streaming rewrite is to not pay
    that cost for a row that never survives into the output. Forces ALL N_ROWS board rows
    terminal (sold_confirmed=True) and fresh to a disjoint, non-matching single new lead, then
    counts Listing.model_validate() calls: zero is required, exactly mirroring append_new_rows's/
    patch_existing_rows's own "never validates untouched rows" tests above."""
    docs = tmp_path_factory.mktemp("terminal_board") / "docs"
    terminal_leads = []
    for i in range(N_ROWS):
        li = _fat_lead(i)
        li.raw["sold_confirmed"] = True
        terminal_leads.append(li)
    wa.write_artifact(terminal_leads, {"notes": "all-terminal fixture"}, docs_dir=docs)

    calls = {"n": 0}
    orig_validate = Listing.model_validate.__func__

    def counting_validate(cls, *a, **k):
        calls["n"] += 1
        return orig_validate(cls, *a, **k)

    monkeypatch.setattr(Listing, "model_validate", classmethod(counting_validate))
    fresh = [_new_lead()]
    out, stats = new_merge_prior_board(fresh, docs_dir=docs)
    assert stats["aged_out_terminal"] == N_ROWS
    assert len(out) == 1
    assert calls["n"] == 0, (
        f"merge_prior_board() called Listing.model_validate() {calls['n']} times while all "
        f"{N_ROWS:,} prior rows were terminal (dropped outright) -- a row that never survives "
        f"into the output must never be validated into a Listing at all"
    )


def test_patch_existing_rows_never_validates_untouched_rows_into_listings(
        big_board, tmp_path_factory, monkeypatch):
    """Structural proof, not just a memory-size inference: patch ONE row on a board of N_ROWS,
    counting Listing.model_validate() calls. ZERO calls must happen -- patch_existing_rows()
    applies the patch's field updates directly to the raw dict for the one row that matches
    (never Listing.model_validate(), per its own docstring) and streams every other row through
    completely unvalidated. A regression that started validating rows while scanning for a
    match (e.g. routing the identity check through model_validate() instead of
    model_construct()) would turn this into N_ROWS calls, not a subtle memory-only change that
    only shows up on the real 217K-row board."""
    docs, _, _ = big_board
    d = _fresh_copy(docs, tmp_path_factory)
    first = wa.load_board(d)[0]
    patches = _patch_for(first)

    calls = {"n": 0}
    orig_validate = Listing.model_validate.__func__

    def counting_validate(cls, *a, **k):
        calls["n"] += 1
        return orig_validate(cls, *a, **k)

    monkeypatch.setattr(Listing, "model_validate", classmethod(counting_validate))
    stats = wa.patch_existing_rows(patches, {"notes": "t"}, docs_dir=d)
    assert stats["written"] is True
    assert stats["applied"] == 1
    assert calls["n"] == 0, (
        f"patch_existing_rows() called Listing.model_validate() {calls['n']} times while "
        f"patching 1 row on a board of {N_ROWS:,} -- it must never validate ANY row (the "
        f"identity check uses model_construct(); the matched patch is applied to the raw dict "
        f"directly; every other row is streamed through untouched)"
    )


# ===========================================================================
# row_keys.SHARED_VALUE_KEYS extension (2026-12-14): a streaming scan of the real board's first
# 8,000 rows (bounded, read-only, via web_artifact._iter_board_records -- never a full load)
# found eight more raw[] keys shaped exactly like 'fema_disaster' (row_keys.py's own docstring
# has the measured dup_ratio and bytes for each): a small, finite pool of distinct county/
# tract-level reference blocks repeated across hundreds or thousands of rows apiece, each still
# paying for a private per-row copy. merge_prior_board()'s own RETURN CONTRACT is unchanged by
# this (still a full list[Listing] of the merged board -- see BOARD_PRIOR_MERGE_MAX_SOURCE_MB's
# comment in web_artifact.py for why that part is NOT fixable without rewriting main.run()'s own
# downstream consumption of it); this is the narrower, safe win available INSIDE merge_prior_
# board() alone: fewer duplicate objects alive on the way to that return. This test isolates
# JUST that increment -- current SHARED_VALUE_KEYS (9 keys) against only the original
# fema_disaster -- not sharing vs no sharing at all, which the comparison above already covers.
# ===========================================================================

_SHARED_BLOCK_POOLS = {
    # Pool sizes echo the real board's own measured distinct-value counts per key (row_keys.py's
    # docstring), scaled down to stay well under row_keys._MAX_CANONICAL (512) so every value in
    # a pool actually gets canonicalized, not evicted before its first repeat.
    "flood_zone": [{"zone": f"AE{z}", "panel": f"37021C0{z}D"} for z in range(8)],
    "flood": [{"risk": r, "base_flood_elev": 900 + r} for r in range(26)],
    "opportunity_zone": [{"tract": f"37021{t:06d}", "qoz": True} for t in range(50)],
    "hud_fmr": [{"fmr_monthly": 900 + f * 25, "fmr_br_tier": f % 5} for f in range(100)],
    "data_quality": [{"score": q % 100, "flags": [f"flag{q % 7}"]} for q in range(220)],
    "corroboration": [{"tier": c % 4, "source_count": c % 6, "sources": [f"src{c % 9}"]}
                      for c in range(260)],
    "property_category": [{"category": f"cat{p % 11}"} for p in range(150)],
    "call_ready": [{"ready": bool(r % 2), "reason": f"r{r % 9}"} for r in range(500)],
}


def _lead_with_shared_blocks(i: int) -> Listing:
    """_varied_lead()'s shape plus every SHARED_VALUE_KEYS block besides fema_disaster (that one
    is already covered by merge_board/_varied_lead's own fema_disaster-free baseline elsewhere in
    this file -- this fixture is only about the eight added 2026-12-14), each drawn from a small
    pool of distinct values so the fixture reproduces the real high-duplication pattern instead of
    a worst case (all unique) or best case (all byte-identical) one. dict(pool[...]) makes each
    row's copy independent in memory, the same as a real per-row JSON parse would -- sharing only
    happens once share_row() canonicalizes equal copies back down, which is the thing under test."""
    li = _varied_lead(i)
    for key, pool in _SHARED_BLOCK_POOLS.items():
        li.raw[key] = dict(pool[i % len(pool)])
    return li


def _matched_and_new_fresh_batch() -> list[Listing]:
    """Same shape as test_merge_prior_board_traces_meaningfully_less_memory_than_load_board_
    then_dedupe's own _fresh_batch() above (half matched by parcel_id, half brand new) --
    duplicated rather than shared so this test stays independent of that one's internals; call
    it once per measured branch (never reuse one call's Listing objects across two
    merge_prior_board() calls, which mutate fresh_deduped's rows in place via .merge())."""
    half = MERGE_N_ROWS // 2
    # first_seen/last_seen default to datetime.utcnow() (models.py) -- pin them to NOW so the
    # two batches built moments apart (old-branch call, then new-branch call) are byte-identical
    # inputs; otherwise the dump-equality assertion below would fail on an unrelated timestamp
    # drift, not on anything SHARED_VALUE_KEYS actually changed.
    matched = [
        Listing(source="src.fresh", source_url=f"https://example.test/fresh{i}",
               listing_type=ListingType.FORECLOSURE_SALE, state="NC",
               county=f"County{i % 40}", zip_code=f"{28801 + (i % 500)}",
               parcel_id=f"MP{i}", street_address=f"{i} Main St",
               raw={"grade": {"overall": "A"}}, first_seen=NOW, last_seen=NOW)
        for i in range(0, MERGE_N_ROWS, 2)
    ]
    new = [
        Listing(source="src.fresh", source_url=f"https://example.test/new{i}",
               listing_type=ListingType.FORECLOSURE_SALE, state="NC",
               county=f"County{i % 40}", zip_code=f"{28801 + (i % 500)}",
               parcel_id=f"NEWP{i}", street_address=f"{i} New St",
               raw={"grade": {"overall": "A"}}, first_seen=NOW, last_seen=NOW)
        for i in range(len(matched))
    ]
    return matched + new


def _dump(rows) -> list[str]:
    return [json.dumps(li.model_dump(mode="json")) for li in rows]


@pytest.fixture(scope="module")
def merge_board_with_shared_blocks(tmp_path_factory):
    docs = tmp_path_factory.mktemp("merge_board_shared") / "docs"
    wa.write_artifact([_lead_with_shared_blocks(i) for i in range(MERGE_N_ROWS)],
                      {"notes": "SHARED_VALUE_KEYS extension memory test fixture"}, docs_dir=docs)
    size_mb = (docs / "listings.json").stat().st_size / (1024 * 1024)
    return docs, size_mb


def test_merge_prior_board_traces_meaningfully_less_memory_with_the_extended_shared_keys(
        merge_board_with_shared_blocks, monkeypatch):
    docs, size_mb = merge_board_with_shared_blocks
    import foreclosure_scraper.row_keys as rk

    monkeypatch.setattr(rk, "SHARED_VALUE_KEYS", ("fema_disaster",))
    old_peak, old_result = _traced_peak(
        lambda: new_merge_prior_board(_matched_and_new_fresh_batch(), docs_dir=docs, now=NOW)[0])
    n_old = len(old_result)
    old_dump = _dump(old_result)
    del old_result
    gc.collect()

    monkeypatch.undo()  # back to the real, current (9-key) SHARED_VALUE_KEYS
    new_peak, new_result = _traced_peak(
        lambda: new_merge_prior_board(_matched_and_new_fresh_batch(), docs_dir=docs, now=NOW)[0])
    n_new = len(new_result)
    new_dump = _dump(new_result)
    del new_result
    gc.collect()

    assert n_old == n_new, "both must land the same final board"
    assert old_dump == new_dump, (
        "extending SHARED_VALUE_KEYS must never change a single serialized row -- only WHICH "
        "python object a repeated value lives in, never the value itself"
    )

    old_mb = old_peak / (1024 * 1024)
    new_mb = new_peak / (1024 * 1024)
    # Loose threshold, same reasoning as every other comparison in this file: real and
    # reproducible, not pinned to an exact ratio a future unrelated change could trip.
    assert new_mb < old_mb * 0.95, (
        f"merge_prior_board() with the extended SHARED_VALUE_KEYS ({new_mb:.0f} MB traced peak) "
        f"should use meaningfully less memory than with only fema_disaster shared "
        f"({old_mb:.0f} MB traced peak) on a {size_mb:.0f} MB board of {MERGE_N_ROWS:,} rows "
        f"carrying all 8 newly-shared blocks -- the improvement did not show up as expected"
    )


# ===========================================================================
# merge_prior_board(on_batch=...) streaming ceiling (2026-12-17, task_main_pipeline_dormant):
# on_batch's whole premise -- see BOARD_PRIOR_MERGE_STREAMING_MAX_SOURCE_MB's comment in
# web_artifact.py -- is that peak memory stops scaling with the PRIOR BOARD's size, bounded
# instead by the fresh scrape plus a few small, named-source-bounded structures (the alias
# table, the condo/placeholder-twin deferred groups). This test proves that claim empirically,
# the same way every other claim in this file is proven, rather than assuming it from the
# code's shape: traced peak for on_batch=None and for a real (non-accumulating) on_batch sink,
# at TWO prior-board sizes 4x apart, holding the fresh scrape's own size FIXED across both so
# the comparison isolates "does peak scale with the PRIOR board" and nothing else.
#
# A fixed, small number of real ALIAS_SOURCES rows (NOT scaling with board size -- matching the
# real board's own shape: 37,377 of 971,956 real rows measured 2026-12-17, 3.8%, capped by 4
# specific NC county sources rather than growing with the board) is mixed into both board
# sizes, so this measurement actually exercises the alias-table/disk_table seeding prescan
# merge_prior_board() runs before its main loop, not an idealized zero-alias best case.
# ===========================================================================

ON_BATCH_SMALL_N = 4_000
ON_BATCH_LARGE_N = 16_000  # 4x ON_BATCH_SMALL_N
ON_BATCH_ALIAS_ROWS = 80   # fixed across both sizes -- NOT a fraction of N
ON_BATCH_FRESH_N = 100     # fixed across both sizes -- isolates peak vs PRIOR board size
ON_BATCH_PAD_LEN = 150     # same per-row weight as MERGE_PAD_LEN

_ON_BATCH_ALIAS_SPECS = [
    ("counties_nc.lincoln_vacant", "lincoln_vacant", "PARCELID"),
    ("counties_nc.rutherford_tax", "rutherford_tax", "parcel"),
    ("counties_nc.rutherford_wildfire_tax", "rutherford_wildfire", "parcel"),
    ("counties_nc.nc_county_pdf_delinquent_tax", "nc_county_pdf_delinquent_tax", "county_id"),
]


def _on_batch_prior_lead(i: int) -> Listing:
    pad = "x" * ON_BATCH_PAD_LEN
    return Listing(
        source=f"src.{i % 3}", source_url=f"https://example.test/ob{i}",
        listing_type=ListingType.FORECLOSURE_SALE, state="NC", county=f"County{i % 40}",
        zip_code=f"{28801 + (i % 500)}", parcel_id=f"OB{i}", street_address=f"{i} Birch St",
        raw={
            "grade": {"overall": "B", "notes": pad},
            "calc": {"arv": 200000 + i, "notes": pad},
            "skip_trace": {"owner": f"Owner {i}", "notes": pad},
        },
    )


def _on_batch_alias_lead(i: int) -> Listing:
    """A real ALIAS_SOURCES row shape (parcel_alias.py): parcel_id is a 10-digit PIN, the
    source's own raw block carries the short id -- so merge_prior_board()'s disk_table-seeding
    prescan (filters _iter_board_records() to ALIAS_SOURCES) has real rows to find and build a
    table from, exactly as it would against the real board's own Lincoln/Rutherford rows."""
    source, block, short_key = _ON_BATCH_ALIAS_SPECS[i % len(_ON_BATCH_ALIAS_SPECS)]
    pin = f"9{i:09d}"[-10:]
    return Listing(
        source=source, source_url=f"https://example.test/obalias{i}",
        listing_type=ListingType.FORECLOSURE_SALE, state="NC", county="Lincoln",
        zip_code="28092", parcel_id=pin, street_address=f"{i} Alias Rd",
        raw={block: {short_key: f"AK{i}"}},
    )


def _write_on_batch_board(docs: Path, n_rows: int) -> None:
    rows = [_on_batch_prior_lead(i) for i in range(n_rows)]
    rows += [_on_batch_alias_lead(i) for i in range(ON_BATCH_ALIAS_ROWS)]
    wa.write_artifact(rows, {"notes": "on_batch memory-scaling fixture"}, docs_dir=docs)


def _on_batch_fresh_batch() -> list[Listing]:
    """FIXED size regardless of which board this runs against -- isolates whether peak scales
    with the PRIOR board's size, not with the fresh scrape's (already proven bounded/cheap by
    every other comparison in this file). Half match an existing prior row's parcel_id (exercises
    the merge path, not just pass-through aging), half are brand new."""
    half = ON_BATCH_FRESH_N // 2
    matched = [
        Listing(source="src.fresh", source_url=f"https://example.test/obfresh{i}",
               listing_type=ListingType.FORECLOSURE_SALE, state="NC", county=f"County{i % 40}",
               zip_code=f"{28801 + (i % 500)}", parcel_id=f"OB{i}", street_address=f"{i} Birch St",
               raw={"grade": {"overall": "A"}})
        for i in range(half)  # same parcel_id as the first `half` prior rows -> matched
    ]
    new = [
        Listing(source="src.fresh", source_url=f"https://example.test/obnew{i}",
               listing_type=ListingType.FORECLOSURE_SALE, state="NC", county=f"County{i % 40}",
               zip_code=f"{28801 + (i % 500)}", parcel_id=f"OBNEW{i}",
               street_address=f"{i} New Birch St", raw={"grade": {"overall": "A"}})
        for i in range(half)
    ]
    return matched + new


def _on_batch_peak(docs: Path, on_batch, batch_size: int = 500) -> tuple[int, dict]:
    """batch_size=500 (well under ON_BATCH_SMALL_N) deliberately forces several real flushes
    during even the smaller run, so this measures genuine incremental flushing, not one giant
    batch handed over right before return (which could hide a real problem by accident)."""
    gc.collect()
    tracemalloc.start()
    try:
        _out, stats = new_merge_prior_board(
            _on_batch_fresh_batch(), docs_dir=docs, now=NOW,
            on_batch=on_batch, batch_size=batch_size,
        )
        _current, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    return peak, stats


def test_on_batch_peak_memory_does_not_scale_with_prior_board_size(tmp_path_factory):
    small_docs = tmp_path_factory.mktemp("on_batch_small") / "docs"
    large_docs = tmp_path_factory.mktemp("on_batch_large") / "docs"
    _write_on_batch_board(small_docs, ON_BATCH_SMALL_N)
    _write_on_batch_board(large_docs, ON_BATCH_LARGE_N)

    # on_batch=None: the full-materialization shape BOARD_PRIOR_MERGE_MAX_SOURCE_MB protects.
    # Expected (and the whole reason that ceiling exists) to scale roughly WITH the board.
    #
    # Measured INTERLEAVED per size (none_n then batch_n, THEN move to the next size) rather
    # than all none_* first and all batch_* second: an earlier version of this test measured
    # both modes' SMALL size, then both modes' LARGE size, and got a confusing, non-reproducing
    # result for on_batch specifically (its small-board peak measured meaningfully higher
    # in that order than in this one, on an otherwise-identical computation) -- almost
    # certainly a process-level cache (row_keys.py-style interning, or similar) still warm
    # from an earlier call bleeding into tracemalloc's peak for a later, unrelated one.
    # Interleaving by size, confirmed stable across repeated standalone runs before this test
    # was written this way, avoids relying on any one call's measurement being uncontaminated
    # by what ran immediately before it in the same process.
    none_small_peak, none_small_stats = _on_batch_peak(small_docs, None)
    gc.collect()

    # A real, non-accumulating sink: StagedBatchWriter writes each batch to its own disk file
    # and keeps no Python reference to it afterward. A list.extend() sink would defeat this
    # measurement by accumulating every row in Python memory anyway -- not what a real caller
    # (main.py, once it is rewritten to consume batches) would actually do.
    small_staged = tmp_path_factory.mktemp("on_batch_small_staged") / "staged.json.gz"
    writer = bp.StagedBatchWriter(small_staged)
    try:
        batch_small_peak, batch_small_stats = _on_batch_peak(small_docs, writer.append)
        writer.close()
    except BaseException:
        writer.abort()
        raise
    gc.collect()

    none_large_peak, none_large_stats = _on_batch_peak(large_docs, None)
    gc.collect()

    large_staged = tmp_path_factory.mktemp("on_batch_large_staged") / "staged.json.gz"
    writer = bp.StagedBatchWriter(large_staged)
    try:
        batch_large_peak, batch_large_stats = _on_batch_peak(large_docs, writer.append)
        writer.close()
    except BaseException:
        writer.abort()
        raise
    gc.collect()

    assert none_small_stats["prior_count"] == ON_BATCH_SMALL_N + ON_BATCH_ALIAS_ROWS
    assert none_large_stats["prior_count"] == ON_BATCH_LARGE_N + ON_BATCH_ALIAS_ROWS
    assert batch_small_stats["merged_count"] == none_small_stats["merged_count"]
    assert batch_large_stats["merged_count"] == none_large_stats["merged_count"]

    none_growth = none_large_peak / none_small_peak
    batch_growth = batch_large_peak / batch_small_peak
    none_mb = (none_small_peak / 1e6, none_large_peak / 1e6)
    batch_mb = (batch_small_peak / 1e6, batch_large_peak / 1e6)

    # The actual claim under test: on_batch's peak growth, going 4x on the PRIOR board alone,
    # must be meaningfully less than on_batch=None's OWN growth over the identical size jump --
    # a relative, self-calibrating assertion (against this run's own on_batch=None measurement)
    # rather than a pinned absolute ratio, so this stays robust to this machine's own background
    # load while still failing if the architecture regresses toward scaling with board size.
    #
    # NOT a claim of FLAT (O(1)) memory -- measured (2026-12-17, this test, repeated 3x with
    # byte-identical results each time) at ~2.2-2.25x growth for this 4x size jump, i.e. real,
    # sub-linear growth (roughly size**0.57), not zero. 0.75 is set against that real number
    # (2.25/3.52 = 0.64) with real headroom, not a value picked to make this pass regardless --
    # a future change that made on_batch scale closer to on_batch=None's own ~linear growth
    # would still be caught; one that made it scale even BETTER would not be penalized for it.
    assert batch_growth < none_growth * 0.75, (
        f"on_batch's traced peak grew {batch_growth:.2f}x ({batch_mb[0]:.1f}->{batch_mb[1]:.1f} "
        f"MB) when the prior board grew {ON_BATCH_LARGE_N / ON_BATCH_SMALL_N:.0f}x "
        f"({ON_BATCH_SMALL_N:,}->{ON_BATCH_LARGE_N:,} rows) -- expected to grow much LESS than "
        f"on_batch=None's own {none_growth:.2f}x growth ({none_mb[0]:.1f}->{none_mb[1]:.1f} MB) "
        f"over the identical size jump. If on_batch's peak is now scaling with board size too, "
        f"the architecture no longer delivers what BOARD_PRIOR_MERGE_STREAMING_MAX_SOURCE_MB's "
        f"comment in web_artifact.py claims -- fix the claim or fix the regression, don't widen "
        f"this assertion to paper over it."
    )
