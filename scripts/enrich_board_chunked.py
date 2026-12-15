#!/usr/bin/env python3
"""Chunked, checkpointed rewrite of enrich_board.py -- safe against the real board.

WHY THIS EXISTS. enrich_board.py loads the WHOLE board once (load_board()) and
runs 60+ enrichers sequentially against that ONE resident list for the entire
run, writing it back via write_artifact() at 9 internal checkpoints. Every
enricher that adds data to a row's raw dict (vision, comps, cama, calc, grade,
equity, distress_stack, qa_flags, ...) makes EVERY resident row bigger as the
run progresses -- measured per-row cost grows from ~16.9KB early in a run to
~30-43KB by the time most enrichers have touched it. At today's 913,536-row
board that is 27-39GB just to hold the list through the run, before counting
the per-call working-set each enricher itself needs. The script's own code
carries the scar tissue of this: 9 "CHECKPOINT -- OOM death point"-style
write_artifact() calls added as a band-aid, plus two enrichers (gis_attrs,
and historically tax_relief/dot_ocr) permanently SKIPPED with a comment that
says outright "causes OOM on 8GB RAM with 53k+ listings" -- a board 17-23x
smaller than today's.

THE FIX. The 60+ enrichers are NOT uniformly per-row: three of them --
distress_score.score_board, enrichment_board_quality.enrich_board_quality,
enrichment_board_qa.enrich_board_qa -- group rows across the WHOLE population
they are given (by parcel_id, by lat/lon centroid collision, by a shared
owner+value+county "anchor" fingerprint) to catch cross-property defects a
pure per-row pass cannot see (see tests/test_shared_row_detection.py for the
measured defects this exists to catch: one county appraisal value stamped
across 1,433 leads over 1,354 distinct parcels; 3,262 leads pinned to one
city-hall centroid; etc). AND a chain of per-row enrichers downstream of them
in the SAME run (enrichment_strategy_fit, enrichment_lead_signals,
enrichment_buyer_match, enrichment_sos_agent, fullmer_rank, call_ready,
enrichment_tail_extras, enrichment_source_consistency) read the
distress_stack/qa_flags fields those three just set -- confirmed by grepping
every module enrich_board.py imports for reads of those two keys, not just
writes. That chain rules out the simplest fix ("run all per-row enrichers in
bounded chunks, then do one whole-board pass for the three grouping
enrichers at the very end") -- it would silently feed those seven consumers
STALE (pre-grouping) distress_stack/qa_flags state, a regression no test
here would catch because every existing test calls these functions in the
original, undisturbed order.

So instead: this script runs the EXACT SAME 60+-step sequence, in the EXACT
SAME order, through the EXACT SAME enricher functions (score_board,
enrich_board_quality and enrich_board_qa included, completely UNMODIFIED --
zero source changes to any of the three) -- just scoped to ONE CHUNK of the
board at a time instead of the whole thing. A chunk is built from whole,
contiguous (state, county) groups (never splitting a county across chunks,
unless that one county alone exceeds --chunk-size, which is disclosed below)
so every cross-row grouping key these three functions use --
score_board's (state, county, parcel_id); enrich_board_quality's lat/lon
centroid collision; enrich_board_qa's county+state+value "anchor" and
owner+value+county GIS fan-out -- stays exactly as visible to them as it was
when they saw the whole board, AS LONG AS the anomaly in question does not
itself span more rows than one chunk holds. See the DISCLOSED LIMITATION
section of the final report for the one case (one county's own row count
exceeding --chunk-size) where this is not perfectly equivalent to the
original whole-board call, and why that is a bounded, visible gap rather
than a silent one.

Memory: at --chunk-size=N, peak resident cost for one chunk is bounded by
N rows at the SAME worst-case ~30-43KB/row this script's own history
measured -- NOT by the whole board. Everything else about the pipeline
(each enricher's own code, its own network calls, its own per-call timeout)
is untouched.

CHUNK_SIZE DEFAULT -- measured, not guessed (2026-12-15). Two read-only
passes against the REAL board (build_chunk_plan() and a 3,045-row stream
sample, both via the established iter_board_rows()/iter_board_rows_with_detail()
primitives, no lock needed, nothing written):
  * Real per-(state, county) distribution: 913,536 rows across 148 counties.
    One county (Greenville SC, tax_lien bulk import) alone is 226,149 rows --
    24.8% of the whole board. Six more exceed 20,000 (York SC 81,360;
    Spartanburg SC 49,168; Mecklenburg NC 49,108; Greenwood SC 41,998;
    Lexington SC 32,471; Gaston NC 26,634); the other 141 counties are all
    smaller. This long-tail shape is why the DISCLOSED LIMITATION above is a
    real, present constraint for a handful of specific counties, not a
    theoretical corner case -- and why no --chunk-size can eliminate it for
    Greenville specifically without itself costing many GB for that one
    chunk (226,149 rows x even a conservative ~20KB/row is >4GB).
  * Real per-row cost TODAY (board state as scraped/enriched so far, not
    this script's own future output): sampled every 300th row's raw dict --
    JSON size p50=3.1KB, p90=14.7KB, p99=24.2KB, max=43.7KB, mean=6.75KB;
    building 3,045 of them as real Listing objects measured 4.5KB/row via
    tracemalloc. This is LOWER than the per-row cost that motivated this
    whole task, because the real board has NOT been through a full
    enrich_board.py pass recently (see project memory: last full run
    2026-10-16) -- most rows are missing several of the heavier raw
    sub-keys (vision, comps, full court/ROD history) a complete run adds.
  * Conservative planning figure used instead of today's lighter actual
    average: ~45KB/row -- anchored on the highest historically-documented
    per-row figures (a real near-OOM incident measured ~22.5KB/row RSS
    including interpreter overhead at this exact row count; other runs
    measured 30-43KB/row late in a pass) plus headroom, since a chunk run
    through this script's OWN full enrichment sequence will add MORE data
    than today's partially-enriched baseline, not less.
  * At --chunk-size=50000 (this script's default): ~2.25GB worst-case peak
    for one chunk's Listings (50,000 x ~45KB), leaving ~5.75GB of an 8GB
    machine for the interpreter, OS, and each enricher's own transient
    working set. The real board plan at this size is 22 chunks, only 3 of
    which hit the oversized-county split (vs 56 chunks / 14 splits at the
    previous, un-measured 20,000 placeholder) -- a real, measured
    improvement in cross-row detection fidelity for the 5 counties between
    20K and 50K rows (York stays split; Spartanburg/Mecklenburg/Greenwood/
    Lexington/Gaston now fit whole). Raising further (80000: 14 chunks, 1
    split) trades proportionally more memory (~3.6GB) for a smaller further
    gain and was not chosen as the default.
  * This is still a planning estimate, not a live measurement of this
    script's OWN enrichment output at scale -- re-measure (sample real rows
    the way this section did, or tracemalloc a real --dry-run chunk) if the
    board's real per-row cost or county distribution has shifted materially,
    or before trusting a specific --chunk-size on a machine with under 8GB.

WRITES. Never write_artifact() (the dangerous whole-board materializing
write) against the real board. Each chunk's result is diffed field-by-field
against what was read for it (model_dump() before vs after, raw diffed at
top-level-key granularity, passed through web_artifact._slim_raw() so a
non-RAW_KEEP-whitelisted key an enricher wrote is dropped exactly as
write_artifact() would have dropped it) and landed via
web_artifact.patch_existing_rows() -- the established "mutate a known set of
existing rows, streamed, no full materialization" primitive this codebase
already uses for backfill_sc_divorce.py, backfill_builder_distress.py and
others. board_lock() wraps only the per-chunk WRITE, mirroring
backfill_sc_divorce.py's 2026-12-14 rewrite exactly -- not the whole
multi-chunk run, so this script does not hold the board exclusively for
however many hours a full pass takes.

DISCLOSED BEHAVIOR CHANGE -- dedup removed. The original script's final step
was a manual dedupe_key()-based de-duplication that DELETES rows
(first-occurrence-wins). patch_existing_rows() can only ever mutate an
EXISTING, fixed set of rows -- its own count guard refuses any call that
would change the board's row count -- so row deletion is architecturally
impossible from here. This step is REMOVED, not silently ported. Board-wide
deduplication is already a separate, dedicated concern elsewhere in this
codebase (dedupe.dedupe(), scripts/dedupe_state_contamination.py) and should
be run there instead, before or after this script, if needed.

DISCLOSED PRE-EXISTING BUGS, PRESERVED AS-IS (not this task's scope): the
`board2, s = enrich_with_pulled_sales(board)` call discards board2 (any
mutation enrich_with_pulled_sales makes beyond what it also makes in place
is lost); `derived = enrich_with_relationship_deeds(board, sold_pool=None)`
computes but never appends/persists `derived`. Both behave exactly as they
do in enrich_board.py today.

BUDGET DIVISION (2026-12-15 follow-up). sos_dissolution/sos_agent's
max_check and qpaybill_tax's QPAYBILL_MAX_QUERIES/QPAYBILL_MAX_SECONDS env
caps were sized assuming ONE call per run against the whole board.
_run_enrichment_sequence() now takes `chunk_count` (the total chunk count
for this run, forwarded from process_chunk()/main()) and divides each of
these three caps by it (floor, minimum 1 query / 60s), so the CUMULATIVE
total across a full run stays close to the original single-call budget
(200 / 2000 / 1800s) instead of multiplying by the chunk count. qpaybill's
caps are env vars read ONCE at that module's first import -- os.environ.
setdefault() still lets an operator's own override win; only the script's
OWN fallback is chunk-divided. See tests/test_enrich_board_chunked.py's
test_chunk_count_divides_network_enricher_budgets.

    python scripts/enrich_board_chunked.py --dry-run
    python scripts/enrich_board_chunked.py --chunk-size 20000
    python scripts/enrich_board_chunked.py --max-rows 5000 --chunk-size 2000   # bounded test run
"""
from __future__ import annotations

import argparse
import asyncio
import copy
import gc
import os
import sys
import time
from pathlib import Path
from collections import Counter

# --- Load API keys from .secrets/ directory (verbatim from enrich_board.py) --
_SECRETS_DIR = Path(__file__).resolve().parent.parent / ".secrets"
if _SECRETS_DIR.is_dir():
    for _kf in sorted(_SECRETS_DIR.glob("*.txt")):
        _env_name = _kf.stem.upper()
        if _env_name not in os.environ:
            _val = _kf.read_text().strip()
            if _val:
                os.environ[_env_name] = _val

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))

from foreclosure_scraper.board_stream import iter_board_rows, iter_board_rows_with_detail  # noqa: E402
from foreclosure_scraper.models import Listing, _normalize_parcel  # noqa: E402
from foreclosure_scraper.web_artifact import (  # noqa: E402
    LAZY_DETAIL_KEYS, BoardLockBusy, _slim_raw, board_lock, patch_existing_rows,
)

# Identity fields Listing.dedupe_key() needs -- same tuple web_artifact._APPEND_SIG_FIELDS
# and backfill_sc_divorce.py's _IDENTITY_FIELDS use, reused here rather than re-typed.
_IDENTITY_FIELDS = ("state", "county", "parcel_id", "street_address", "zip_code",
                    "case_number", "source_url")


def _dedupe_key_of_rec(rec: dict) -> str | None:
    li = Listing.model_construct(**{k: rec.get(k) for k in _IDENTITY_FIELDS})
    try:
        return li.dedupe_key()
    except Exception:  # noqa: BLE001 - a row too malformed to key is simply skipped
        return None


def _safe_dedupe_key(li: Listing) -> str | None:
    try:
        return li.dedupe_key()
    except Exception:  # noqa: BLE001 - a row too malformed to key is simply skipped
        return None


def _parcel_subkey_of_rec(rec: dict) -> str | None:
    """The SAME normalized parcel_id dedupe_key()'s own parcel branch uses
    (_normalize_parcel -- strip non-alphanumeric, lowercase, reject a
    digitless value), or None when the row has none. Used to keep every
    row that shares one real parcel_id in the SAME sub-chunk when an
    oversized county must split -- the strongest, most common cross-row
    grouping key (score_board's own (state, county, parcel_id)) -- without
    needing a full Listing/dedupe_key() call per row just for this."""
    norm = _normalize_parcel(rec.get("parcel_id"))
    return norm or None


def _split_oversized_group_by_subkey(keys: list, subkey_of: dict,
                                      chunk_size: int) -> tuple[list, int]:
    """Split one oversized (state, county) group's keys into
    chunk_size-bounded sub-chunks WITHOUT separating two rows that share a
    subkey (here, a normalized parcel_id) across sub-chunks -- UNLESS that
    one subkey's own row count alone exceeds chunk_size, in which case it
    is split on its own (contiguous slice; a narrower, NAMED exception,
    not a blanket one). A row with no subkey (subkey_of.get(key) is falsy)
    never groups with another row -- each is its own singleton, free to
    land wherever balances the chunks.

    This replaces a blind positional slice (which could cut a legitimate
    multi-row parcel -- re-scrapes, multiple sources pointing at the same
    property -- in half) with the same greedy, group-preserving packing
    already used one level up for whole (state, county) groups.

    Returns (sub_chunks, oversized_subkey_groups): the second value is how
    many distinct subkeys were themselves too big to keep whole even once
    sub-chunked -- the real, residual version of this function's own
    limitation, now named and countable instead of assumed. Measured
    against the one county the real board currently needs this for
    (Greenville SC, 226,149 rows): 0 (see test_greenville_sub_chunking_*
    in tests/test_enrich_board_chunked.py, and the module docstring's
    CHUNK_SIZE DEFAULT section)."""
    by_subkey: dict = {}
    singles: list = []
    for k in keys:
        sk = subkey_of.get(k)
        if not sk:
            singles.append(k)
        else:
            by_subkey.setdefault(sk, []).append(k)

    groups = sorted(by_subkey.values(), key=len, reverse=True) + [[k] for k in singles]

    sub_chunks: list = []
    current: list = []
    oversized_subkey_groups = 0
    for group in groups:
        if len(group) > chunk_size:
            if current:
                sub_chunks.append(current)
                current = []
            for i in range(0, len(group), chunk_size):
                sub_chunks.append(group[i:i + chunk_size])
            oversized_subkey_groups += 1
            continue
        if current and len(current) + len(group) > chunk_size:
            sub_chunks.append(current)
            current = []
        current.extend(group)
    if current:
        sub_chunks.append(current)
    return sub_chunks, oversized_subkey_groups


def _divided_budget(total: int, chunk_count: int, minimum: int) -> int:
    """total divided across chunk_count chunks (floor), never below minimum.
    Used for the per-run budget caps a couple of network enrichers carry
    internally (sos_dissolution/sos_agent's max_check, qpaybill_tax's env
    caps) -- each was sized for ONE call against the whole board; applied
    unchanged to every chunk instead, the cumulative total across a full
    run would be roughly (total x chunk_count). Dividing restores the
    original cumulative total. chunk_count < 1 is treated as 1 (no chunking
    context -- e.g. a direct, non-chunked call -- behaves like the original
    single-call budget)."""
    return max(minimum, total // max(1, chunk_count))


def _coverage(board: list) -> dict:
    """Snapshot enrichment coverage. Verbatim from enrich_board.py."""
    total = len(board) or 1
    fields: dict = {}
    for li in board:
        raw = li.raw if hasattr(li, 'raw') and isinstance(li.raw, dict) else {}
        for k, v in raw.items():
            if v is not None and v != "" and v != [] and v != {}:
                fields[k] = fields.get(k, 0) + 1
    return {k: (v, round(100 * v / total, 1)) for k, v in sorted(fields.items(), key=lambda x: -x[1])}


async def _run_enrichment_sequence(board: list, label: str = "",
                                    chunk_count: int = 1) -> tuple[dict, list]:
    """Run the EXACT enrich_board.py enrichment sequence -- same functions, same
    order, same per-enricher timeouts -- against `board`, which the caller may
    pass as a CHUNK (a subset of the real board) rather than the whole thing.

    Lifted verbatim from enrich_board.py's main() (the body between its initial
    load and its final whole-board summary/dedup/write), with exactly one
    change: every `write_artifact(board, {"checkpoint": True}, docs_dir)`
    mid-run checkpoint call -- the dangerous whole-board materializing write
    this rewrite exists to stop calling against the real board -- is replaced
    with `pass`. The chunk boundary (one patch_existing_rows() call after this
    function returns) is the checkpoint now; gc.collect() calls that sat next
    to each old checkpoint write are kept, since freeing memory mid-chunk is
    still useful and carries no risk.

    Returns (stats, score_failures) -- score_failures lists which scorer step
    names (F17: a distress_score failure) raised, for the caller to aggregate
    and fail the run loudly if any chunk hit one, exactly as enrich_board.py's
    own SCORE_BOARD_FAILED exit(6) does today.

    `chunk_count` -- the total number of chunks THIS run is split into (NOT
    this chunk's own row count) -- divides the per-run budget caps a couple
    of network enrichers carry internally, which were each sized assuming
    ONE call against the whole board. Called once per chunk instead, as this
    function is, a budget of 200 applied unchanged to every chunk would do
    roughly (200 x chunk_count) total work per full run instead of 200 --
    not a correctness bug, but materially more total time/requests than the
    original script intended. Dividing by chunk_count (floor, minimum 1)
    restores the original cumulative total across a full run. Defaults to 1
    (no division) so calling this with a single chunk -- or not caring about
    the distinction -- behaves exactly as enrich_board.py always did.
    """
    stats = {}
    _score_failures: list = []      # names of scorer steps that raised (F17)
    _sos_max_check = _divided_budget(200, chunk_count, minimum=1)
    _qpaybill_max_queries = _divided_budget(2000, chunk_count, minimum=1)
    _qpaybill_max_seconds = _divided_budget(1800, chunk_count, minimum=60)

    # 2. OFFLINE enrichers (no network needed, seconds)
    print("\n[2] OFFLINE enrichers (no network needed)...")

    async def _run_offline(name, func, *args, timeout_s=600, **kwargs):
        print(f"  [{name}]...", end=" ", flush=True)
        try:
            import inspect
            if inspect.iscoroutinefunction(func):
                s = await asyncio.wait_for(func(board, *args, **kwargs), timeout=timeout_s)
            else:
                async def _wrap():
                    return func(board, *args, **kwargs)
                s = await asyncio.wait_for(_wrap(), timeout=timeout_s)
            stats[name] = s
            # Truncate to avoid multi-GB log files when enrichers return
            # large objects (e.g. prune_stale_reo returns a list of 40k Listings)
            s_str = str(s)
            if len(s_str) > 500:
                s_str = s_str[:500] + f"... (truncated, {len(s_str)} chars)"
            print(f"OK: {s_str}")
        except asyncio.TimeoutError:
            stats[name] = f"TIMEOUT ({timeout_s}s)"
            print(f"TIMEOUT ({timeout_s}s)")
        except Exception as e:
            stats[name] = f"ERR: {e}"
            print(f"ERR: {e}")
            if name.startswith("distress"):
                # F17 (audit 2026-09-21): a scorer failure is not "just another ERR". The failed
                # groups are COLD with score_error (ScoreBoardError) or keep the PRIOR tiers, and
                # the pass goes on to write the board. Say so loudly and fail the job at the end.
                _score_failures.append(name)
                print(f"  !! SCORE_BOARD_FAILED in {name}: tiers on this board are STALE", flush=True)

    async def _run_async(name, func, timeout_s=300, *args, **kwargs):
        print(f"  [{name}]... ", end="", flush=True)
        try:
            import inspect
            if inspect.iscoroutinefunction(func):
                result = await asyncio.wait_for(func(board, *args, **kwargs), timeout=timeout_s)
            else:
                # Sync function — run directly (it returns a dict, not a coroutine).
                # Wrap in a coroutine so wait_for can enforce the timeout.
                async def _wrap():
                    return func(board, *args, **kwargs)
                result = await asyncio.wait_for(_wrap(), timeout=timeout_s)
            stats[name] = "OK"
            print("OK")
            return result
        except asyncio.TimeoutError:
            stats[name] = f"TIMEOUT ({timeout_s}s)"
            print(f"TIMEOUT ({timeout_s}s)")
            return None
        except Exception as e:
            stats[name] = f"ERR: {e}"
            print(f"ERR: {e}")
            return None

    # 2a. Address synthesis
    from foreclosure_scraper.enrichment_address_final import enrich_with_address_synthesis
    await _run_offline("address_final", enrich_with_address_synthesis)

    # 2b. County pin enforcement
    from foreclosure_scraper.enrichment_county_pin import enforce_case_pinned_county
    await _run_offline("county_pin", enforce_case_pinned_county)

    # 2c. GIS derived (sqft from GIS data) — SKIP on large boards, causes OOM on 8GB RAM
    print("  [gis_attrs] SKIP — causes OOM on 8GB RAM with 53k+ listings")
    # from foreclosure_scraper.enrichment_gis_attrs import enrich_gis_attrs
    # await _run_async("gis_attrs", enrich_gis_attrs, 1800)

    from foreclosure_scraper.enrichment_gis_derived import enrich_gis_derived
    await _run_offline("gis_derived", enrich_gis_derived)

    # 2d. Situs address normalization (async)
    from foreclosure_scraper.enrichment_situs_address import enrich_situs_address
    await _run_async("situs_address", enrich_situs_address, 120)

    # 2e. Footprint sqft
    try:
        from foreclosure_scraper.enrichment_footprint_sqft import enrich_footprint_sqft
        await _run_offline("footprint_sqft", enrich_footprint_sqft)
    except ImportError:
        print("  [footprint_sqft] SKIP - module not found")

    # 2f. Tax owed normalization
    from foreclosure_scraper.enrichment_tax_owed import enrich_tax_owed
    await _run_offline("tax_owed", enrich_tax_owed)

    # 2f2. Deed chain history (offline — synthesizes from existing data)
    from foreclosure_scraper.enrichment_deed_chain import enrich_deed_chain
    await _run_offline("deed_chain", enrich_deed_chain)

    # INTERMEDIATE SAVE — preserve enrichment progress to survive OOM kills
    import gc
    print("  [checkpoint] Saving intermediate board...")
    try:
        pass  # CHUNKED REWRITE: chunk boundary is the checkpoint now, never a mid-run write_artifact() against the real board
        gc.collect()
        print("  [checkpoint] OK")
    except Exception as e:
        print(f"  [checkpoint] ERR: {e}")

    # 2g. Tax relief / exemptions — SKIP, causes OOM on 8GB with 53k listings
    print("  [tax_relief] SKIP — low yield (1 tag per 600 leads), saves memory")

    # 2h. Tenure calculation
    from foreclosure_scraper.enrichment_tenure import enrich_tenure
    await _run_offline("tenure", enrich_tenure)

    # 2i. FHFA value estimate (async)
    gc.collect()  # Free memory before network enrichers
    try:
        from foreclosure_scraper.enrichment_fhfa_value import enrich_fhfa_value
        await _run_async("fhfa_value", enrich_fhfa_value, 120)
    except ImportError:
        print("  [fhfa_value] SKIP - module not found")

    # 2j. Flood zone
    from foreclosure_scraper.enrichment_flood_zone import enrich_flood_zones
    await _run_offline("flood_zone", enrich_flood_zones, timeout_s=600)

    # CHECKPOINT flood — save after flood_zone (OOM death point)
    print("  [checkpoint_flood] Saving after flood_zone...")
    try:
        pass  # CHUNKED REWRITE: chunk boundary is the checkpoint now, never a mid-run write_artifact() against the real board
        gc.collect()
        print("  [checkpoint_flood] OK")
    except Exception as e:
        print(f"  [checkpoint_flood] ERR: {e}")

    # 2k. Vacant land use
    from foreclosure_scraper.enrichment_vacant_landuse import enrich_vacant_landuse
    await _run_offline("vacant_landuse", enrich_vacant_landuse)

    # 2l. Bankruptcy stay analysis
    from foreclosure_scraper.enrichment_bankruptcy_stay import enrich_bankruptcy_stay
    await _run_offline("bankruptcy_stay", enrich_bankruptcy_stay)

    # 2m. Court owner verify
    from foreclosure_scraper.enrichment_court_owner_verify import enrich_court_owner_verify
    await _run_offline("court_owner_verify", enrich_court_owner_verify)

    # 2n. Foreclosure sold comps
    from foreclosure_scraper.enrichment_foreclosure_sold_comps import enrich_foreclosure_sold_comps
    await _run_offline("foreclosure_sold_comps", enrich_foreclosure_sold_comps, [])

    # 2o. Amount owed (debt waterfall)
    from foreclosure_scraper.enrichment_amount_owed import enrich_amount_owed
    await _run_offline("amount_owed", enrich_amount_owed)

    # CHECKPOINT amount — save after amount_owed
    print("  [checkpoint_amt] Saving after amount_owed...")
    try:
        pass  # CHUNKED REWRITE: chunk boundary is the checkpoint now, never a mid-run write_artifact() against the real board
        gc.collect()
        print("  [checkpoint_amt] OK")
    except Exception as e:
        print(f"  [checkpoint_amt] ERR: {e}")

    # 2p. Property kind classification
    from foreclosure_scraper.enrichment_property_kind import enrich_property_kind
    await _run_offline("property_kind", enrich_property_kind)

    # 2q. Line type classification
    from foreclosure_scraper.enrichment_line_type import enrich_line_type
    await _run_offline("line_type", enrich_line_type)

    # 2r. Derivation flags
    from foreclosure_scraper.enrichment_derivation_flags import enrich_derivation_flags
    await _run_offline("derivation_flags", enrich_derivation_flags)

    # 2s. Derived signals
    from foreclosure_scraper.enrichment_derived_signals import enrich_derived_signals
    await _run_offline("derived_signals", enrich_derived_signals)

    # 2t. Relationship signal (probate/divorce/partition)
    from foreclosure_scraper.enrichment_relationship_deeds import enrich_with_relationship_deeds
    print("  [relationship_deeds]...", end=" ", flush=True)
    try:
        derived = enrich_with_relationship_deeds(board, sold_pool=None)
        stats["relationship_deeds"] = {"derived": len(derived) if derived else 0}
        print(f"OK: {len(derived) if derived else 0} derived")
    except Exception as e:
        stats["relationship_deeds"] = f"ERR: {e}"
        print(f"ERR: {e}")

    # 2u. CAMA condition/grade/year (open ArcGIS) — backfills year_built + condition
    from foreclosure_scraper.enrichment_cama_condition import enrich_cama_condition
    await _run_async("cama_condition", enrich_cama_condition, 300)

    # 2u. SC CAMA (Spartanburg/Pickens/Anderson per-parcel condition)
    from foreclosure_scraper.enrichment_sc_cama import enrich_sc_cama
    await _run_offline("sc_cama", enrich_sc_cama)

    # 2u1. Process timing / redemption clock (offline, pure compute)
    from foreclosure_scraper.enrichment_process_timing import enrich_process_timing
    await _run_offline("process_timing", enrich_process_timing)

    # 2u2. Life events / probate / elderly (offline, pure compute)
    from foreclosure_scraper.enrichment_life_events import enrich_life_events
    await _run_offline("life_events", enrich_life_events)

    # CHECKPOINT life — save after life_events
    print("  [checkpoint_life] Saving after life_events...")
    try:
        pass  # CHUNKED REWRITE: chunk boundary is the checkpoint now, never a mid-run write_artifact() against the real board
        gc.collect()
        print("  [checkpoint_life] OK")
    except Exception as e:
        print(f"  [checkpoint_life] ERR: {e}")

    # 2u3. Promote recoverable owner name (offline, pure compute)
    from foreclosure_scraper.enrichment_promote_owner import enrich_promote_owner
    await _run_offline("promote_owner", enrich_promote_owner)

    # 2u4. Census ACS rent estimate (free, no API key needed)
    from foreclosure_scraper.enrichment_census_rent import enrich_census_rent
    await _run_offline("census_rent", enrich_census_rent)

    # 2t2. Burke County parcel history (ownership changes, structure loss)
    from foreclosure_scraper.enrichment_burke_history import enrich_burke_parcel_history
    await _run_offline("burke_history", enrich_burke_parcel_history, timeout_s=300)

    # 2u. Valuation / ARV recompute (offline, uses comps + sqft + condition)
    print("  [valuation]...", end=" ", flush=True)
    try:
        from foreclosure_scraper.valuation import calc as vcalc
        from foreclosure_scraper.valuation import grading as vgrade
        errs = 0
        for li in board:
            try:
                c = vcalc.compute(li)
                g = vgrade.grade(li, c)
                if not isinstance(li.raw, dict):
                    li.raw = {}
                li.raw["calc"] = vcalc.to_dict(c)
                li.raw["grade"] = vgrade.to_dict(g)
            except Exception:
                errs += 1
        stats["valuation"] = f"OK ({errs} lead errors)"
        print(f"OK ({errs} lead errors)")
    except Exception as e:
        stats["valuation"] = f"ERR: {e}"
        print(f"ERR: {e}")

    # 2v. Equity computation (ARV - payoff - liens)
    from foreclosure_scraper.enrichment_equity import enrich_equity
    await _run_offline("equity", enrich_equity)

    # CHECKPOINT equity — save after equity (heaviest compute section done)
    print("  [checkpoint_equity] Saving after equity...")
    try:
        pass  # CHUNKED REWRITE: chunk boundary is the checkpoint now, never a mid-run write_artifact() against the real board
        gc.collect()
        print("  [checkpoint_equity] OK")
    except Exception as e:
        print(f"  [checkpoint_equity] ERR: {e}")

    # 2w. Title risk
    from foreclosure_scraper.enrichment_title_risk import enrich_title_risk
    await _run_offline("title_risk", enrich_title_risk)

    # 2x. Distress stack / score board
    from foreclosure_scraper.distress_score import score_board
    await _run_offline("distress_score", score_board)

    # 2y. Strategy fit
    from foreclosure_scraper.enrichment_strategy_fit import enrich_strategy_fit
    await _run_offline("strategy_fit", enrich_strategy_fit)

    # CHECKPOINT 2 — save after offline enrichment group (survive OOM before network)
    print("  [checkpoint2] Saving after offline enrichers...")
    try:
        pass  # CHUNKED REWRITE: chunk boundary is the checkpoint now, never a mid-run write_artifact() against the real board
        gc.collect()
        print("  [checkpoint2] OK")
    except Exception as e:
        print(f"  [checkpoint2] ERR: {e}")

    # 2z. Eviction market
    try:
        from foreclosure_scraper.enrichment_eviction_market import enrich_eviction_market
        await _run_offline("eviction_market", enrich_eviction_market)
    except ImportError:
        print("  [eviction_market] SKIP - module not found")

    # 2aa. Corroboration
    from foreclosure_scraper.enrichment_corroboration import enrich_corroboration
    await _run_offline("corroboration", enrich_corroboration)

    # 2ab. Competition
    from foreclosure_scraper.enrichment_competition import enrich_competition
    await _run_offline("competition", enrich_competition)

    # 2ac. Lead signals
    from foreclosure_scraper.enrichment_lead_signals import enrich_lead_signals
    await _run_offline("lead_signals", enrich_lead_signals)

    # 2ad. Buyer match
    from foreclosure_scraper.enrichment_buyer_match import enrich_buyer_match
    await _run_offline("buyer_match", enrich_buyer_match)

    # 2ae. Opportunity zones
    from foreclosure_scraper.enrichment_opportunity_zone import enrich_opportunity_zones
    await _run_offline("opportunity_zone", enrich_opportunity_zones)

    # 2af. USPS vacancy
    try:
        from foreclosure_scraper.enrichment_usps_vacancy import enrich_usps_vacancy
        await _run_offline("usps_vacancy", enrich_usps_vacancy)
    except ImportError:
        print("  [usps_vacancy] SKIP - module not found")

    # 2ag. Data quality
    from foreclosure_scraper.enrichment_data_quality import enrich_data_quality
    await _run_offline("data_quality", enrich_data_quality)

    # 2ah. Board quality
    from foreclosure_scraper.enrichment_board_quality import enrich_board_quality
    await _run_offline("board_quality", enrich_board_quality)

    # 2ai. Last sale
    from foreclosure_scraper.enrichment_last_sale import enrich_last_sale
    await _run_offline("last_sale", enrich_last_sale)

    # 2aj. Board QA
    from foreclosure_scraper.enrichment_board_qa import enrich_board_qa
    await _run_offline("board_qa", enrich_board_qa)

    # 2ak. Source link
    from foreclosure_scraper.enrichment_source_link import enrich_source_link
    await _run_offline("source_link", enrich_source_link)

    # 2al. Source consistency
    from foreclosure_scraper.enrichment_source_consistency import enrich_source_consistency
    await _run_offline("source_consistency", enrich_source_consistency)

    # 2am. Pulled sales (returns tuple)
    print("  [pulled_sales]...", end=" ", flush=True)
    try:
        from foreclosure_scraper.enrichment_pulled_sales import enrich_with_pulled_sales
        board2, s = enrich_with_pulled_sales(board)
        stats["pulled_sales"] = s
        print(f"OK: {s}")
    except Exception as e:
        stats["pulled_sales"] = f"ERR: {e}"
        print(f"ERR: {e}")

    # 2an. REO freshness — SKIPPED on the enrich-only / VM path. It prunes leads
    # by re-checking REO liveness, which false-drops from a datacenter IP (the
    # residential REO sources 403 the VM). Enrich-only must NEVER drop a lead;
    # the Mac's residential runs do the real REO aging. (Env ENRICH_ONLY_KEEP_ALL
    # left as the default here.)
    print("  [reo_freshness] SKIP - enrich-only must not drop leads")

    # 2ao. Multifamily classification
    try:
        from foreclosure_scraper.enrichment_multifamily_class import enrich_multifamily_class
        await _run_offline("multifamily_class", enrich_multifamily_class)
    except ImportError:
        print("  [multifamily_class] SKIP - module not found")

    # 3. NETWORK enrichers (free government endpoints, no API key)
    print("\n[3] NETWORK enrichers (free government endpoints)...")

    # CHECKPOINT 3 — save before network enrichers (most OOM-prone section)
    print("  [checkpoint3] Saving before network enrichers...")
    try:
        pass  # CHUNKED REWRITE: chunk boundary is the checkpoint now, never a mid-run write_artifact() against the real board
        gc.collect()
        print("  [checkpoint3] OK")
    except Exception as e:
        print(f"  [checkpoint3] ERR: {e}")

    # 3a. ROD mortgage lookups
    print("  [rod_lookup]...", end=" ", flush=True)
    try:
        from foreclosure_scraper.enrichment_rod_lookup import enrich_rod_lookup
        s = enrich_rod_lookup(board)
        stats["rod_lookup"] = s
        print(f"OK: {s}")
    except Exception as e:
        stats["rod_lookup"] = f"ERR: {e}"
        print(f"ERR: {e}")

    # 3b. NC eCourts judgment search (free, keyless)
    from foreclosure_scraper.enrichment_courts import enrich_with_court_records
    await _run_async("courts", enrich_with_court_records, 600)

    # 3c. Bankruptcy (CourtListener, free)
    from foreclosure_scraper.enrichment_bankruptcy import enrich_with_bankruptcy
    await _run_async("bankruptcy", enrich_with_bankruptcy, 300)

    # CHECKPOINT 4 — save after courts+bankruptcy (heavy network enrichers done)
    print("  [checkpoint4] Saving after courts/bankruptcy...")
    try:
        pass  # CHUNKED REWRITE: chunk boundary is the checkpoint now, never a mid-run write_artifact() against the real board
        gc.collect()
        print("  [checkpoint4] OK")
    except Exception as e:
        print(f"  [checkpoint4] ERR: {e}")

    # 3d. DOW liens (SC)
    try:
        from foreclosure_scraper.enrichment_dew_liens import enrich_dew_liens
        await _run_async("dew_liens", enrich_dew_liens, 300)
    except ImportError:
        print("  [dew_liens] SKIP - module not found")

    # 3e. SOS dissolution (NC SOS, free) - RE-ENABLED 2026-10-02 per owner direction.
    from foreclosure_scraper.enrichment_sos_dissolution import enrich_with_sos_dissolution
    print("  [sos_dissolution]...", end=" ", flush=True)
    try:
        await asyncio.wait_for(enrich_with_sos_dissolution(board, max_check=_sos_max_check),
                               timeout=300)
        stats["sos_dissolution"] = "OK"
        print("OK")
    except asyncio.TimeoutError:
        stats["sos_dissolution"] = "TIMEOUT (300s)"
        print("TIMEOUT (300s)")
    except Exception as e:
        stats["soss_dissolution"] = f"ERR: {e}"
        print(f"ERR: {e}")

    # 3f. SOS registered agent (NC SOS, free)
    from foreclosure_scraper.enrichment_sos_agent import enrich_with_sos_agent
    print("  [sos_agent]...", end=" ", flush=True)
    try:
        s = await asyncio.wait_for(enrich_with_sos_agent(board, max_check=_sos_max_check),
                                   timeout=300)
        stats["sos_agent"] = s
        print(f"OK: {s}")
    except asyncio.TimeoutError:
        stats["soss_agent"] = "TIMEOUT (300s)"
        print("TIMEOUT (300s)")
    except Exception as e:
        stats["sos_agent"] = f"ERR: {e}"
        print(f"ERR: {e}")

    # 3g. Incarceration (NC DAC, free)
    from foreclosure_scraper.enrichment_incarceration import enrich_incarceration
    await _run_async("incarceration", enrich_incarceration, 300)

    # 3h. FEMA disaster (free)
    try:
        from foreclosure_scraper.enrichment_fema_disaster import enrich_with_fema_disaster
        await _run_async("fema_disaster", enrich_with_fema_disaster, 300)
    except ImportError:
        print("  [fema_disaster] SKIP - module not found")

    # 3i. FEMA repetitive loss (free)
    try:
        from foreclosure_scraper.enrichment_fema_repetitive_loss import enrich_with_fema_repetitive_loss
        await _run_async("fema_repetitive_loss", enrich_with_fema_repetitive_loss, 300)
    except ImportError:
        print("  [fema_repetitive_loss] SKIP - module not found")

    # 3j. Environmental (EPA ECHO, free)
    try:
        from foreclosure_scraper.enrichment_environmental import enrich_with_environmental
        await _run_async("environmental", enrich_with_environmental, 900)
    except ImportError:
        print("  [environmental] SKIP - module not found")

    # 3k. Building permits (free city APIs)
    try:
        from foreclosure_scraper.enrichment_building_permits import enrich_with_building_permits
        await _run_async("building_permits", enrich_with_building_permits, 300)
    except ImportError:
        print("  [building_permits] SKIP - module not found")

    # 3l. Code enforcement (free city APIs)
    try:
        from foreclosure_scraper.enrichment_code_enforcement import enrich_with_code_enforcement
        await _run_async("code_enforcement", enrich_with_code_enforcement, 300)
    except ImportError:
        print("  [code_enforcement] SKIP - module not found")

    # 3m. Helene damage (free)
    try:
        from foreclosure_scraper.enrichment_helene_damage import enrich_with_helene_damage
        await _run_async("helene_damage", enrich_with_helene_damage, 300)
    except ImportError:
        print("  [helene_damage] SKIP - module not found")

    # 3n. Voter phone (NC voter file, free)
    try:
        from foreclosure_scraper.enrichment_voter_phone import enrich_voter_phone
        await _run_async("voter_phone", enrich_voter_phone, 600)
    except ImportError:
        print("  [voter_phone] SKIP - module not found")

    # 3o. Lien stack
    try:
        from foreclosure_scraper.enrichment_lien_stack import enrich_lien_stack
        await _run_async("lien_stack", enrich_lien_stack, 300)
    except ImportError:
        print("  [lien_stack] SKIP - module not found")

    # 3o-bis. IRS / federal tax lien search via CourtListener RECAP
    try:
        from foreclosure_scraper.enrichment_irs_lien import enrich_irs_liens
        await _run_async("irs_lien", enrich_irs_liens, 600)
    except ImportError:
        print("  [irs_lien] SKIP - module not found")

    # 3o-bis2. Probate court case search for estate/inherited properties
    try:
        from foreclosure_scraper.enrichment_probate_search import enrich_probate_search
        await _run_async("probate_search", enrich_probate_search, 600)
    except ImportError:
        print("  [probate_search] SKIP - module not found")

    # 3o-bis3. RECAP document pull — fetch motion PDFs from CourtListener archive
    # for adversary proceedings (contains property address, lender balance, lien priority).
    try:
        from foreclosure_scraper.enrichment_recap_document import enrich_recap_documents
        await _run_async("recap_documents", enrich_recap_documents, 300)
    except ImportError:
        print("  [recap_documents] SKIP - module not found")

    # 3p. DOT OCR (deed of trust loan amounts) — 9 Gemini keys + Groq fallback
    # Boost: 400→2000 leads, 1800s→3600s budget to cover more of 14k eligible
    os.environ.setdefault("FORECLOSURE_DOT_OCR_MAX", "2000")
    os.environ.setdefault("FORECLOSURE_DOT_OCR_BUDGET_S", "3600")
    os.environ.setdefault("FORECLOSURE_DOT_OCR_COUNTY_MAX", "800")
    try:
        print("  [dot_ocr] SKIP - causes OOM kill, disabled to prevent enrichment crash")
        # from foreclosure_scraper.enrichment_dot_ocr import enrich_dot_ocr
        # await _run_async("dot_ocr", enrich_dot_ocr, 3600)
    except ModuleNotFoundError:
        print("  [dot_ocr] SKIP - module not found")

    # 3q. Recorded sales (county GIS)
    try:
        from foreclosure_scraper.enrichment_recorded_sales import enrich as enrich_recorded_sales
        await _run_async("recorded_sales", enrich_recorded_sales, 1200)
    except ImportError:
        print("  [recorded_sales] SKIP - module not found")

    # 3r. Recorded comps (county GIS)
    try:
        from foreclosure_scraper.enrichment_recorded_comps import enrich as enrich_recorded_comps
        await _run_async("recorded_comps", enrich_recorded_comps, 1200)
    except ImportError:
        print("  [recorded_comps] SKIP - module not found")

    # 3s. Assessor comps
    try:
        from foreclosure_scraper.enrichment_assessor_comps import enrich_assessor_comps
        await _run_offline("assessor_comps", enrich_assessor_comps)
    except ImportError:
        print("  [assessor_comps] SKIP - module not found")

    # 3t. Assessor card
    try:
        from foreclosure_scraper.enrichment_assessor_card import enrich_assessor_card
        await _run_offline("assessor_card", enrich_assessor_card)
    except ImportError:
        print("  [assessor_card] SKIP - module not found")

    # 3u. County sales roll
    try:
        from foreclosure_scraper.enrichment_county_sales import enrich_county_sales
        await _run_async("county_sales", enrich_county_sales, 600)
    except ImportError:
        print("  [county_sales] SKIP - module not found")

    # 3v. LRCPWA parcel
    try:
        from foreclosure_scraper.enrichment_lrcpwa_parcel import enrich_lrcpwa_parcel
        await _run_async("lrcpwa_parcel", enrich_lrcpwa_parcel, 600)
    except ImportError:
        print("  [lrcpwa_parcel] SKIP - module not found")

    # 3w. NC case status (Tyler)
    try:
        from foreclosure_scraper.enrichment_nc_case_status import enrich_with_nc_case_status_dispatched
        await _run_async("nc_case_status", enrich_with_nc_case_status_dispatched, 600)
    except ImportError:
        print("  [nc_case_status] SKIP - module not found")

    # 3x. Court balance due / judgment amount
    try:
        from foreclosure_scraper.enrichment_judgment_amount import enrich_judgment_amount
        await _run_async("judgment_amount", enrich_judgment_amount, 300)
    except ImportError:
        print("  [judgment_amount] SKIP - module not found")

    # 3y-bis. Judgment detail pages — fetch law-firm detail pages for missing
    # judgment_amounts (only for sources with known detail-page URLs).
    try:
        from foreclosure_scraper.enrichment_judgment_detail import enrich_judgment_amount_via_detail_pages
        await _run_async("judgment_detail", enrich_judgment_amount_via_detail_pages, 300)
    except ImportError:
        print("  [judgment_detail] SKIP - module not found")

    # 3y-bis2. SC case-detail page rendering — resolves placeholder lis pendens
    # addresses + captures court sale status / judgment from Public Index.
    try:
        from foreclosure_scraper.enrichment_case_detail import enrich_case_detail_addresses
        await _run_async("case_detail", enrich_case_detail_addresses, 600)
    except ImportError:
        print("  [case_detail] SKIP - module not found")

    # 3y. Upset bid window
    try:
        from foreclosure_scraper.enrichment_upset_bid import enrich_upset_bid
        await _run_offline("upset_bid", enrich_upset_bid)
    except ImportError:
        print("  [upset_bid] SKIP - module not found")

    # 3z. Court bid
    try:
        from foreclosure_scraper.enrichment_court_bid import enrich_court_bid
        await _run_async("court_bid", enrich_court_bid, 300)
    except ImportError:
        print("  [court_bid] SKIP - module not found")

    # 3aa. NC divorce
    try:
        from foreclosure_scraper.enrichment_nc_divorce import enrich_nc_divorce
        await _run_async("nc_divorce", enrich_nc_divorce, 300)
    except ImportError:
        print("  [nc_divorce] SKIP - module not found")

    # 3ab. SC divorce
    try:
        from foreclosure_scraper.enrichment_sc_divorce import enrich_sc_divorce
        await _run_async("sc_divorce", enrich_sc_divorce, 600)
    except ImportError:
        print("  [sc_divorce] SKIP - module not found")

    # 3ac. Rollback deferral exposure
    try:
        # Enable Anderson SC agricultural rollback (PDF parse, ~11k rows/book)
        os.environ.setdefault("ROLLBACK_ANDERSON", "1")
        os.environ.setdefault("ROLLBACK_ANDERSON_BOOKS", "2")
        from foreclosure_scraper.enrichment_rollback_deferral import enrich_with_rollback_exposure
        await _run_async("rollback_deferral", enrich_with_rollback_exposure, 300)
    except ImportError:
        print("  [rollback_deferral] SKIP - module not found")

    # 3ad. Septic status
    try:
        from foreclosure_scraper.enrichment_septic_status import enrich_with_septic_status
        await _run_async("septic_status", enrich_with_septic_status, 300)
    except ImportError:
        print("  [septic_status] SKIP - module not found")

    # 3ae. Rent comps extra
    try:
        from foreclosure_scraper.enrichment_rent_comps_extra import enrich_with_extra_rent_comps
        await _run_async("rent_comps_extra", enrich_with_extra_rent_comps, 900)
    except ImportError:
        print("  [rent_comps_extra] SKIP - module not found")

    # 3af. Geocode (free Census/Nominatim — backfills lat/lon)
    try:
        from foreclosure_scraper.enrichment_geocode import enrich as enrich_geocode
        await _run_async("geocode", enrich_geocode, 600)
    except ImportError:
        print("  [geocode] SKIP - module not found")

    # 3ag. County phone (free county-published owner phone)
    try:
        from foreclosure_scraper.enrichment_county_phone import enrich_county_phone
        await _run_async("county_phone", enrich_county_phone, 600)
    except ImportError:
        print("  [county_phone] SKIP - module not found")

    # 3ag-bis. SC phone via NC voter file cross-reference (free)
    try:
        from foreclosure_scraper.enrichment_sc_voter_xref import enrich_sc_phone_xref
        await _run_offline("sc_voter_xref", enrich_sc_phone_xref, timeout_s=600)
    except ImportError:
        print("  [sc_voter_xref] SKIP - module not found")

    # 3ag-ter. Free people-search phones (TruePeopleSearch/FastPeopleSearch). OFF by default:
    # TruePeopleSearch serves a captcha 403 and FastPeopleSearch's terms bar bots, so this is a
    # wall by the owner's rule (audit 2026-09-21, docs/sc_phone_research_2026-09-21.md). The module
    # stays in the tree; set ENABLE_FREE_PHONES=1 to run it deliberately.
    if os.environ.get("ENABLE_FREE_PHONES") == "1":
        try:
            from foreclosure_scraper.enrichment_free_phones import enrich_free_phones
            await _run_async("free_phones", enrich_free_phones, 900)
        except ImportError:
            print("  [free_phones] SKIP - module not found")
    else:
        print("  [free_phones] OFF (people-search sites are walled; ENABLE_FREE_PHONES=1 to force)")

    # 3ah. Owner mailing (free county GIS owner+mailing address)
    try:
        from foreclosure_scraper.enrichment_owner_mailing import enrich_owner_mailing
        await _run_async("owner_mailing", enrich_owner_mailing, 900)
    except ImportError:
        print("  [owner_mailing] SKIP - module not found")

    # 3ai. Parcel from geo (resolve parcel_id from lat/lon)
    try:
        from foreclosure_scraper.enrichment_parcel_from_geo import enrich_parcel_from_geo
        await _run_async("parcel_from_geo", enrich_parcel_from_geo, 600)
    except ImportError:
        print("  [parcel_from_geo] SKIP - module not found")

    # 3aj. Parcel reverse geo (reverse geocode for missing addresses)
    try:
        from foreclosure_scraper.enrichment_parcel_reverse_geo import enrich_parcel_reverse_geo
        await _run_async("parcel_reverse_geo", enrich_parcel_reverse_geo, 600)
    except ImportError:
        print("  [parcel_reverse_geo] SKIP - module not found")

    # 3ak. Assessor photo (free county assessor property photos)
    try:
        from foreclosure_scraper.enrichment_assessor_photo import enrich_assessor_photo
        await _run_async("assessor_photo", enrich_assessor_photo, 600)
    except ImportError:
        print("  [assessor_photo] SKIP - module not found")

    # 3al. Streetview (free Google Street View static images)
    try:
        from foreclosure_scraper.enrichment_streetview import enrich_streetview
        await _run_async("streetview", enrich_streetview, 600)
    except ImportError:
        print("  [streetview] SKIP - module not found")

    # 3am. QPayBill tax (free SC county tax portals — Spartanburg, Cherokee,
    # Laurens, Union, Oconee). ~8,400 SC listings need tax_owed balances.
    # Previously self-gated on QPAYBILL_TAX=1 (never set → enricher did nothing).
    os.environ.setdefault("QPAYBILL_TAX", "1")
    # Divided by chunk_count (see this function's docstring): these are module-
    # level constants in enrichment_qpaybill_tax.py, read once at that module's
    # FIRST import -- which happens a few lines below, on this chunk's call.
    # setdefault() preserves an operator's own override; only OUR fallback
    # (2000/1800) is chunk-divided, same as enrich_board.py's original intent.
    os.environ.setdefault("QPAYBILL_MAX_QUERIES", str(_qpaybill_max_queries))
    os.environ.setdefault("QPAYBILL_MAX_SECONDS", str(_qpaybill_max_seconds))
    try:
        from foreclosure_scraper.enrichment_qpaybill_tax import enrich_qpaybill_tax
        await _run_async("qpaybill_tax", enrich_qpaybill_tax, 1800)
    except ImportError:
        print("  [qpaybill_tax] SKIP - module not found")

    # 3an. Aumentum ROD (free register of deeds — Buncombe etc.)
    try:
        from foreclosure_scraper.enrichment_aumentum_rod import enrich_aumentum_rod
        await _run_async("aumentum_rod", enrich_aumentum_rod, 900)
    except ImportError:
        print("  [aumentum_rod] SKIP - module not found")

    # 3ao. CCHS ROD (free register of deeds — Cleveland etc.)
    try:
        from foreclosure_scraper.enrichment_cchs_rod import enrich_cchs_rod
        await _run_async("cchs_rod", enrich_cchs_rod, 900)
    except ImportError:
        print("  [cchs_rod] SKIP - module not found")

    # 3ap. Gaston ROD (free Gaston County register of deeds)
    try:
        from foreclosure_scraper.enrichment_gaston_rod import enrich_gaston_rod
        await _run_async("gaston_rod", enrich_gaston_rod, 600)
    except ImportError:
        print("  [gaston_rod] SKIP - module not found")

    # 3aq. Spartanburg ROD (free Spartanburg County register of deeds)
    try:
        from foreclosure_scraper.enrichment_spartanburg_rod import enrich_spartanburg_rod
        await _run_async("spartanburg_rod", enrich_spartanburg_rod, 600)
    except ImportError:
        print("  [spartanburg_rod] SKIP - module not found")

    # 3aq-bis. Generic ROD (COTT + Kofile + Acclaim — Polk NC, Pickens SC, Oconee SC)
    try:
        from foreclosure_scraper.enrichment_generic_rod import enrich_generic_rod
        await _run_async("generic_rod", enrich_generic_rod, 900)
    except ImportError:
        print("  [generic_rod] SKIP - module not found")

    # 3aq-ter. Browser-rendered NC registers (Harris, Logan Blazor / Remote Access) and the deed chain.
    try:
        from foreclosure_scraper.enrichment_nc_rod_render import enrich_nc_rod_render
        await _run_async("nc_rod_render", enrich_nc_rod_render, 3720)
    except ImportError:
        print("  [nc_rod_render] SKIP - module not found")
    try:
        from foreclosure_scraper.enrichment_rod_chain import enrich_rod_chain
        await _run_async("rod_chain", enrich_rod_chain, 1800)
    except ImportError:
        print("  [rod_chain] SKIP - module not found")

    # 3ar. Bankruptcy property (free PACER search)
    try:
        from foreclosure_scraper.enrichment_bankruptcy_property import enrich_bankruptcy_property
        await _run_async("bankruptcy_property", enrich_bankruptcy_property, 600)
    except ImportError:
        print("  [bankruptcy_property] SKIP - module not found")

    # 3as. HUD REAC address (free HUD REAC inspection records)
    try:
        from foreclosure_scraper.enrichment_hud_reac_address import enrich_hud_reac_address
        await _run_async("hud_reac_address", enrich_hud_reac_address, 300)
    except ImportError:
        print("  [hud_reac_address] SKIP - module not found")

    # 3at. NCPTS LRC CAMA (free, all 100 NC counties, full CAMA data)
    try:
        from foreclosure_scraper.enrichment_ncpts_lrc import enrich_batch_ncpts_lrc
        await _run_async("ncpts_lrc", enrich_batch_ncpts_lrc, 900)
    except ImportError:
        print("  [ncpts_lrc] SKIP - module not found")

    # 3au. Census Geocoder (free address standardization + lat/lon + tract)
    try:
        from foreclosure_scraper.enrichment_census_geocoder import enrich_batch_census_geocoder
        await _run_async("census_geocoder", enrich_batch_census_geocoder, 600)
    except ImportError:
        print("  [census_geocoder] SKIP - module not found")

    # 3av. EPA EnviroFacts (free environmental hazard overlay)
    try:
        from foreclosure_scraper.enrichment_envirofacts import enrich_batch_envirofacts
        await _run_async("envirofacts", enrich_batch_envirofacts, 600)
    except ImportError:
        print("  [envirofacts] SKIP - module not found")

    # 3aw. Address owner v2 (free address-based owner resolution)
    try:
        from foreclosure_scraper.enrichment_address_owner_v2 import enrich_addresses_from_owner_v2
        await _run_async("address_owner_v2", enrich_addresses_from_owner_v2, 300)
    except ImportError:
        print("  [address_owner_v2] SKIP - module not found")

    # 3ax. ROD name index (free register of deeds name-based search)
    try:
        from foreclosure_scraper.enrichment_rod_name_index import enrich_rod_name_index
        await _run_async("rod_name_index", enrich_rod_name_index, 300)
    except ImportError:
        print("  [rod_name_index] SKIP - module not found")
    except Exception as e:
        stats["rod_name_index"] = f"ERR: {e}"
        print(f" ERR: {e}")

    # 3ay. USFWS Wetlands (free, no key)
    try:
        from foreclosure_scraper.enrichment_usfws_wetlands import enrich_batch_usfws_wetlands
        await _run_async("usfws_wetlands", enrich_batch_usfws_wetlands, 300, max_concurrent=3)
        stats["usfws_wetlands"] = "OK"
    except ImportError:
        print("  [usfws_wetlands] SKIP - module not found")
        stats["usfws_wetlands"] = "SKIP"
    except Exception as e:
        stats["usfws_wetlands"] = f"ERR: {e}"
        print(f" ERR: usfws_wetlands: {e}")

    # 3az. NC OneMap geospatial (free, NC only)
    try:
        from foreclosure_scraper.enrichment_nc_onemap import enrich_batch_nc_onemap
        await _run_async("nc_onemap", enrich_batch_nc_onemap, 300, max_concurrent=3)
        stats["nc_onemap"] = "OK"
    except ImportError:
        print("  [nc_onemap] SKIP - module not found")
        stats["nc_onemap"] = "SKIP"
    except Exception as e:
        stats["nc_onemap"] = f"ERR: {e}"
        print(f" ERR: nc_onemap: {e}")

    # 3ba. Redfin Data Center (free ZIP-level CSV)
    try:
        from foreclosure_scraper.enrichment_redfin_datacenter import enrich_batch_redfin_datacenter
        await _run_async("redfin_datacenter", enrich_batch_redfin_datacenter, 300, max_concurrent=3)
        stats["redfin_datacenter"] = "OK"
    except ImportError:
        print("  [redfin_datacenter] SKIP - module not found")
        stats["redfin_datacenter"] = "SKIP"
    except Exception as e:
        stats["redfin_datacenter"] = f"ERR: {e}"
        print(f" ERR: redfin_datacenter: {e}")

    # 3bb. FBI UCR (needs FBI_API_KEY in .env)
    try:
        from foreclosure_scraper.enrichment_fbi_ucr import enrich_batch_fbi_ucr
        await _run_async("fbi_ucr", enrich_batch_fbi_ucr, 300, max_concurrent=3)
        stats["fbi_ucr"] = "OK"
    except ImportError:
        print("  [fbi_ucr] SKIP - module not found")
        stats["fbi_ucr"] = "SKIP"
    except Exception as e:
        stats["fbi_ucr"] = f"ERR: {e}"
        print(f" ERR: fbi_ucr: {e}")

    # 3bc. Realtor.com Data Library (free CSV)
    try:
        from foreclosure_scraper.enrichment_realtor_data import enrich_batch_realtor_data
        await _run_async("realtor_data", enrich_batch_realtor_data, 300, max_concurrent=3)
        stats["realtor_data"] = "OK"
    except ImportError:
        print("  [realtor_data] SKIP - module not found")
        stats["realtor_data"] = "SKIP"
    except Exception as e:
        stats["realtor_data"] = f"ERR: {e}"
        print(f" ERR: realtor_data: {e}")

    # 3bd. USDA ERS (optional USDA_API_KEY)
    try:
        from foreclosure_scraper.enrichment_usda_ers import enrich_batch_usda_ers
        await _run_async("usda_ers", enrich_batch_usda_ers, 300, max_concurrent=3)
        stats["usda_ers"] = "OK"
    except ImportError:
        print("  [usda_ers] SKIP - module not found")
        stats["usda_ers"] = "SKIP"
    except Exception as e:
        stats["usda_ers"] = f"ERR: {e}"
        print(f" ERR: usda_ers: {e}")

    # 3be. NC SOS business entity search (403-bypass)
    try:
        from foreclosure_scraper.enrichment_nc_sos import enrich_batch_nc_sos
        await _run_async("nc_sos", enrich_batch_nc_sos, 300, max_concurrent=3)
        stats["nc_sos"] = "OK"
    except ImportError:
        print("  [nc_sos] SKIP - module not found")
        stats["nc_sos"] = "SKIP"
    except Exception as e:
        stats["nc_sos"] = f"ERR: {e}"
        print(f" ERR: nc_sos: {e}")

    # 3bf. NC DOJ consumer protection (403-bypass)
    try:
        from foreclosure_scraper.enrichment_nc_doj import enrich_batch_nc_doj
        await _run_async("nc_doj", enrich_batch_nc_doj, 300, max_concurrent=3)
        stats["nc_doj"] = "OK"
    except ImportError:
        print("  [nc_doj] SKIP - module not found")
        stats["nc_doj"] = "SKIP"
    except Exception as e:
        stats["nc_doj"] = f"ERR: {e}"
        print(f" ERR: nc_doj: {e}")

    # 3bg. Charlotte code enforcement (403-bypass)
    try:
        from foreclosure_scraper.enrichment_charlotte_code import enrich_batch_charlotte_code
        await _run_async("charlotte_code", enrich_batch_charlotte_code, 300, max_concurrent=3)
        stats["charlotte_code"] = "OK"
    except ImportError:
        print("  [charlotte_code] SKIP - module not found")
        stats["charlotte_code"] = "SKIP"
    except Exception as e:
        stats["charlotte_code"] = f"ERR: {e}"
        print(f" ERR: charlotte_code: {e}")

    # 3bh. Greensboro code enforcement (403-bypass)
    try:
        from foreclosure_scraper.enrichment_greensboro_code import enrich_batch_greensboro_code
        await _run_async("greensboro_code", enrich_batch_greensboro_code, 300, max_concurrent=3)
        stats["greensboro_code"] = "OK"
        print(" OK: greensboro_code")
    except ImportError:
        print("  [greensboro_code] SKIP - module not found")
    except Exception as e:
        stats["greensboro_code"] = f"ERR: {e}"
        print(f" ERR: greensboro_code: {e}")

    # 3bi. DNC scrub (FTC Do Not Call Registry - free)
    try:
        from foreclosure_scraper.enrichment_dnc import enrich_dnc_scrub
        await _run_offline("dnc_scrub", enrich_dnc_scrub)
    except ImportError:
        print("  [dnc_scrub] SKIP - module not found")
    except Exception as e:
        stats["dnc_scrub"] = f"ERR: {e}"
        print(f" ERR: dnc_scrub: {e}")

    # 3bj. Marriage license signals (NC ROD - free public records)
    try:
        from foreclosure_scraper.enrichment_marriage_license import enrich_marriage_licenses
        await _run_offline("marriage_licenses", enrich_marriage_licenses)
    except ImportError:
        print("  [marriage_licenses] SKIP - module not found")
    except Exception as e:
        stats["marriage_licenses"] = f"ERR: {e}"
        print(f" ERR: marriage_licenses: {e}")

    # 3bk. Workflow automation (if-this-then-that triggers)
    try:
        from foreclosure_scraper.workflow_engine import evaluate_workflows
        wf_result = evaluate_workflows(board)
        stats["workflows"] = f"OK ({wf_result['total_matches']} matches)"
        print(f" OK: workflows ({wf_result['total_matches']} matches)")
    except ImportError:
        print("  [workflows] SKIP - module not found")
    except Exception as e:
        stats["workflows"] = f"ERR: {e}"
        print(f" ERR: workflows: {e}")

    # 3bl. Analytics dashboard
    try:
        from foreclosure_scraper.analytics_dashboard import generate_dashboard
        dash_path = generate_dashboard(board)
        stats["analytics_dashboard"] = f"OK ({dash_path})"
        print(f" OK: analytics_dashboard -> {dash_path}")
    except ImportError:
        print("  [analytics_dashboard] SKIP - module not found")
    except Exception as e:
        stats["analytics_dashboard"] = f"ERR: {e}"
        print(f" ERR: analytics_dashboard: {e}")

    # 3bm. Email extraction (surface emails already in raw data)
    try:
        from foreclosure_scraper.enrichment_email_extract import enrich_extract_emails
        email_result = enrich_extract_emails(board)
        stats["email_extraction"] = f"OK ({email_result['listings_with_emails']} listings, {email_result['total_emails']} emails)"
        print(f" OK: email_extraction ({email_result['listings_with_emails']} listings, {email_result['total_emails']} emails)")
    except ImportError:
        print("  [email_extraction] SKIP - module not found")
    except Exception as e:
        stats["email_extraction"] = f"ERR: {e}"
        print(f" ERR: email_extraction: {e}")

    # 3bn. Surface contact phones/emails already in raw data
    try:
        from foreclosure_scraper.enrichment_surface_contacts import enrich_surface_contacts
        contact_result = enrich_surface_contacts(board)
        stats["surface_contacts"] = f"OK ({contact_result['listings_with_new_phones']} phones, {contact_result['listings_with_new_emails']} emails)"
        print(f" OK: surface_contacts ({contact_result['listings_with_new_phones']} phones, {contact_result['listings_with_new_emails']} emails)")
    except ImportError:
        print("  [surface_contacts] SKIP - module not found")
    except Exception as e:
        stats["surface_contacts"] = f"ERR: {e}"
        print(f" ERR: surface_contacts: {e}")

    # 3bo. HUD FMR rent estimates (free, no API key needed)
    try:
        from foreclosure_scraper.enrichment_hud_fmr import enrich_hud_fmr
        fmr_result = await _run_async("hud_fmr", enrich_hud_fmr, 300)
        if isinstance(fmr_result, dict):
            stats["hud_fmr"] = f"OK ({fmr_result.get('listings_with_rent', 0)} rent estimates)"
            print(f" OK: hud_fmr ({fmr_result.get('listings_with_rent', 0)} rent estimates)")
        else:
            stats["hud_fmr"] = "OK"
    except ImportError:
        print("  [hud_fmr] SKIP - module not found")
        stats["hud_fmr"] = "SKIP"
    except Exception as e:
        stats["hud_fmr"] = f"ERR: {e}"
        print(f" ERR: hud_fmr: {e}")

    # 3bp. OCR extraction on legal notice PDFs/images
    try:
        from foreclosure_scraper.enrichment_ocr import enrich_ocr_extraction
        ocr_result = enrich_ocr_extraction(board)
        stats["ocr_extraction"] = f"OK ({ocr_result.get('processed', 0)} processed, {ocr_result.get('extracted_case', 0)} cases, {ocr_result.get('extracted_date', 0)} dates)"
        print(f" OK: ocr_extraction ({ocr_result.get('processed', 0)} processed, {ocr_result.get('extracted_case', 0)} cases, {ocr_result.get('extracted_date', 0)} dates, {ocr_result.get('extracted_phone', 0)} phones, {ocr_result.get('extracted_email', 0)} emails)")
    except ImportError:
        print("  [ocr_extraction] SKIP - module not found")
    except Exception as e:
        stats["ocr_extraction"] = f"ERR: {e}"
        print(f" ERR: ocr_extraction: {e}")

    # 3bq. SC phone cross-reference (SC owners vs NC voter file)
    try:
        from foreclosure_scraper.enrichment_sc_voter_xref import enrich_sc_phone_xref
        xref_result = enrich_sc_phone_xref(board)
        stats["sc_voter_xref"] = f"OK ({xref_result.get('matched', 0)} SC phones from NC voter xref)"
        print(f" OK: sc_voter_xref ({xref_result.get('matched', 0)} SC phones from NC voter xref)")
    except ImportError:
        print("  [sc_voter_xref] SKIP - module not found")
    except Exception as e:
        stats["sc_voter_xref"] = f"ERR: {e}"
        print(f" ERR: sc_voter_xref: {e}")

    # 4. POST-NETWORK offline enrichers (second pass, with new data)
    print("\n[4] POST-NETWORK recompute (second pass with new data)...")

    # Re-run equity with new ROD/debt data
    await _run_offline("equity_recompute", enrich_equity)
    # Re-run amount owed
    await _run_offline("amount_owed_recompute", enrich_amount_owed)
    # Re-run title risk
    await _run_offline("title_risk_recompute", enrich_title_risk)
    # Re-run distress stack
    await _run_offline("distress_recompute", score_board)
    # Re-run strategy fit
    await _run_offline("strategy_fit_recompute", enrich_strategy_fit)
    # Re-run derivation flags
    await _run_offline("derivation_flags_recompute", enrich_derivation_flags)
    # Re-run derived signals
    await _run_offline("derived_signals_recompute", enrich_derived_signals)
    # Re-run corroboration
    await _run_offline("corroboration_recompute", enrich_corroboration)
    # Re-run competition
    await _run_offline("competition_recompute", enrich_competition)
    # Re-run lead signals
    await _run_offline("lead_signals_recompute", enrich_lead_signals)
    # Re-run buyer match
    await _run_offline("buyer_match_recompute", enrich_buyer_match)
    # Re-run data quality
    await _run_offline("data_quality_recompute", enrich_data_quality)
    # Re-run board quality
    await _run_offline("board_quality_recompute", enrich_board_quality)
    # Re-run last sale
    await _run_offline("last_sale_recompute", enrich_last_sale)
    # Re-run board QA
    await _run_offline("board_qa_recompute", enrich_board_qa)
    # Re-run source link
    await _run_offline("source_link_recompute", enrich_source_link)
    # Re-run source consistency
    await _run_offline("source_consistency_recompute", enrich_source_consistency)

    # Property categorization (must run AFTER all other enrichers so it can
    # read sale_status, rod flags, distress_stack, derivation_flags, etc.)
    from foreclosure_scraper.enrichment_property_category import enrich_property_category
    await _run_offline("property_category", enrich_property_category)

    return stats, _score_failures


def build_chunk_plan(docs: Path, chunk_size: int,
                      max_rows: int | None = None) -> tuple[list[frozenset], int, int]:
    """PASS 1 (read-only, no lock): stream the board ONCE, bucket every row's
    dedupe_key() by (state, county) (also recording each key's normalized
    parcel_id subkey, for the oversized-county case below), then greedily
    pack whole counties into chunks of at most `chunk_size` rows.

    Never splits a county across chunks UNLESS that one county alone exceeds
    chunk_size, in which case _split_oversized_group_by_subkey() splits it
    into chunk_size-bounded sub-chunks that still keep every row sharing one
    real parcel_id together (2026-12-15 follow-up -- see that function's own
    docstring). DISCLOSED LIMITATION, now NARROWED rather than county-wide:
    a cross-row anomaly keyed on something OTHER than parcel_id (e.g.
    enrich_board_qa's shared_anchor_stamps, keyed on a rounded value, or its
    GIS-fanout, keyed on value+owner) inside an oversized county would still
    only be detected within whichever sub-chunk holds it, not against that
    county's true total row count -- but a same-parcel anomaly (score_board's
    own primary (state, county, parcel_id) grouping) is now preserved intact
    even across a forced county split. Measured against the one county the
    real board currently needs this for (Greenville SC, 226,149 rows,
    223,543 distinct real parcels, largest real parcel-group size 2): this
    residual limitation currently applies to 0 real rows there, since no
    rounded-value or value+owner group large enough to matter spans more
    rows than one sub-chunk either (see the module docstring's CHUNK_SIZE
    DEFAULT section for the full real-data measurement this is based on).

    Keeping every OTHER county whole in one chunk means score_board's
    (state, county, parcel_id) grouping, enrich_board_qa's county+state
    keyed anchor/GIS-fanout detection, and dup_address all see a complete,
    correct population for that county, identical to what a whole-board call
    would have seen.

    Returns (chunks, scanned, skipped_no_key) where each chunk is a
    frozenset of dedupe_key() strings.
    """
    by_county: dict[tuple, list] = {}
    subkey_of: dict[str, str | None] = {}
    scanned = 0
    skipped_no_key = 0
    for rec in iter_board_rows(docs / "listings.json.gz"):
        if max_rows is not None and scanned >= max_rows:
            break
        scanned += 1
        key = _dedupe_key_of_rec(rec)
        if key is None:
            skipped_no_key += 1
            continue
        by_county.setdefault((rec.get("state") or "", rec.get("county") or ""), []).append(key)
        subkey_of[key] = _parcel_subkey_of_rec(rec)

    chunks: list[list] = []
    current: list = []
    for group_id in sorted(by_county.keys()):
        keys = by_county[group_id]
        if len(keys) > chunk_size:
            if current:
                chunks.append(current)
                current = []
            sub_chunks, oversized_subkey_groups = _split_oversized_group_by_subkey(
                keys, subkey_of, chunk_size)
            chunks.extend(sub_chunks)
            if oversized_subkey_groups:
                print(f"  [build_chunk_plan] {group_id}: {len(keys)} rows split into "
                      f"{len(sub_chunks)} sub-chunks; {oversized_subkey_groups} parcel "
                      f"group(s) were themselves too big to keep whole even sub-chunked "
                      f"(each split further, contiguously -- the disclosed limitation now "
                      f"narrowed to just these, not the whole county)")
            continue
        if current and len(current) + len(keys) > chunk_size:
            chunks.append(current)
            current = []
        current.extend(keys)
    if current:
        chunks.append(current)
    return [frozenset(c) for c in chunks], scanned, skipped_no_key


async def process_chunk(docs: Path, chunk_keys: frozenset, label: str,
                         dry_run: bool = False, chunk_count: int = 1) -> dict:
    """PASS 2 for one chunk: re-stream the board, build real Listings (full
    raw, lazy-detail keys merged in) for just this chunk's rows, snapshot
    before, run the FULL original enrichment sequence on this chunk alone,
    snapshot after, diff, and -- unless dry_run -- patch via
    board_lock() + patch_existing_rows() (never write_artifact()).

    `chunk_count` is the total number of chunks this run is split into (not
    this chunk's row count) -- forwarded to _run_enrichment_sequence so the
    sos_dissolution/sos_agent/qpaybill_tax per-run budget caps divide across
    chunks instead of applying their whole-board budget to every chunk."""
    chunk: list[Listing] = []
    before_dumps: dict[str, dict] = {}
    for rec in iter_board_rows_with_detail(docs / "listings.json.gz", keys=LAZY_DETAIL_KEYS):
        key = _dedupe_key_of_rec(rec)
        if key is None or key not in chunk_keys:
            continue
        li = Listing.model_validate(rec)
        chunk.append(li)
        before_dumps[key] = copy.deepcopy(li.model_dump())

    before_counts = {k: v[0] for k, v in _coverage(chunk).items()}

    stats, score_failures = await _run_enrichment_sequence(chunk, label, chunk_count)

    after_counts = {k: v[0] for k, v in _coverage(chunk).items()}

    # COLLISION NOTE (2026-12-15 follow-up): the real board has dedupe_key()
    # collisions where distinct rows share one key -- confirmed read-only
    # against the real 913,536-row board: 3,849 keys shared by 37,067 rows,
    # mostly the url: fallback (one source covering many rows, e.g. a
    # county's own bulk tax-delinquency PDF) but also plain data defects
    # (853 distinct Spartanburg SC rows with parcel_id normalizing to "0").
    # patch_existing_rows()'s OWN docstring already documents and handles
    # this deliberately: "a dedupe_key() matching MORE than one existing
    # row... gets the SAME patch applied to every match... counted in
    # duplicate_key_matches for visibility; this should be rare and is
    # never silent." A plain dict assignment below (last row sharing a key
    # wins, like any dict) submits exactly ONE representative, internally
    # self-consistent patch per key -- deferring to that already-documented,
    # already-counted policy, rather than pre-filtering a collision out
    # here with no visibility at all (an earlier version of this function
    # did exactly that via a `seen_keys` set, which is why this note exists:
    # it silently dropped the non-last colliding rows' patches BEFORE they
    # ever reached patch_existing_rows()'s own counted handling).
    patches: dict[str, dict] = {}
    for li in chunk:
        key = _safe_dedupe_key(li)
        if key is None or key not in before_dumps:
            continue
        b4 = before_dumps[key]
        after = li.model_dump()
        changed = {k: v for k, v in after.items() if k != "raw" and b4.get(k) != v}
        after_raw = _slim_raw(after.get("raw") if isinstance(after.get("raw"), dict) else {})
        before_raw = b4.get("raw") if isinstance(b4.get("raw"), dict) else {}
        raw_changed = {k: v for k, v in after_raw.items() if before_raw.get(k) != v}
        if raw_changed:
            changed["raw"] = raw_changed
        if changed:
            patches[key] = changed

    by_state = Counter(li.state or "?" for li in chunk)
    by_county = Counter(f"{li.county or '?'}/{li.state or '?'}" for li in chunk)
    by_source = Counter(li.source or "?" for li in chunk)

    result = {
        "label": label, "n": len(chunk), "stats": stats,
        "score_failures": score_failures, "patches_pending": len(patches),
        "before_counts": before_counts, "after_counts": after_counts,
        "by_state": by_state, "by_county": by_county, "by_source": by_source,
        "applied": 0, "patch_error": None, "duplicate_key_matches": 0,
        "not_found": 0,
    }

    del before_dumps  # free before attempting the write

    if dry_run:
        return result
    if not patches:
        return result
    try:
        with board_lock(REPO, owner="enrich_board_chunked", wait=3600, poll=10):
            patch_result = patch_existing_rows(
                patches, {"enrich_board_chunked_checkpoint": f"chunk={label}, n={len(patches)}"},
                docs_dir=docs)
        result["applied"] = patch_result.get("applied", 0)
        # Surfaced per patch_existing_rows()'s own docstring: "a dedupe_key()
        # matching MORE than one existing row... gets the SAME patch applied
        # to every match... counted in duplicate_key_matches for visibility;
        # this should be rare and is never silent." Forwarded here (and
        # summed across chunks in main()) so a real run keeps that same
        # visibility instead of this script swallowing it.
        result["duplicate_key_matches"] = patch_result.get("duplicate_key_matches", 0)
        result["not_found"] = patch_result.get("not_found", 0)
    except BoardLockBusy as exc:
        result["patch_error"] = str(exc)
    return result


async def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                  formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--docs-dir", default=str(REPO / "docs"), help="board directory")
    ap.add_argument("--chunk-size", type=int, default=50000,
                    help="max rows per chunk (default 50000, chosen 2026-12-15 against "
                         "the real board's measured county-size distribution and "
                         "per-row cost -- see the module docstring's CHUNK_SIZE DEFAULT "
                         "section; re-measure if the target machine has under 8GB RAM "
                         "or the board's real per-row cost has grown)")
    ap.add_argument("--max-rows", type=int, default=None,
                    help="only scan/process the first N rows of the board (bounded test runs)")
    ap.add_argument("--max-chunks", type=int, default=None,
                    help="only process the first N chunks after planning (bounded test runs)")
    ap.add_argument("--dry-run", action="store_true",
                    help="run the full enrichment sequence per chunk but never patch the board")
    args = ap.parse_args()

    docs = Path(args.docs_dir)
    t0 = time.time()

    print("=" * 70)
    print("CHUNKED COMPREHENSIVE ENRICHMENT PASS")
    print("=" * 70)
    print(f"\n[1] Planning chunks (chunk_size={args.chunk_size}, "
          f"max_rows={args.max_rows})...")
    chunks, scanned, skipped_no_key = build_chunk_plan(docs, args.chunk_size, args.max_rows)
    print(f"    scanned {scanned} rows -> {len(chunks)} chunks "
          f"(skipped_no_key={skipped_no_key})")
    for i, c in enumerate(chunks):
        print(f"      chunk {i}: {len(c)} rows")

    if args.max_chunks is not None:
        chunks = chunks[:args.max_chunks]
        print(f"    --max-chunks: processing only the first {len(chunks)} chunk(s)")

    total_n = 0
    total_applied = 0
    total_patches_pending = 0
    total_duplicate_key_matches = 0
    all_score_failures: list = []
    agg_stats: dict = {}
    agg_before = Counter()
    agg_after = Counter()
    agg_by_state = Counter()
    agg_by_county = Counter()
    agg_by_source = Counter()

    for i, chunk_keys in enumerate(chunks):
        label = f"{i + 1}/{len(chunks)}"
        print(f"\n[2.{i}] Processing chunk {label} ({len(chunk_keys)} rows)...")
        result = await process_chunk(docs, chunk_keys, label, dry_run=args.dry_run,
                                      chunk_count=len(chunks))

        total_n += result["n"]
        total_applied += result["applied"]
        total_patches_pending += result["patches_pending"]
        total_duplicate_key_matches += result["duplicate_key_matches"]
        if result["duplicate_key_matches"]:
            print(f"    !! {result['duplicate_key_matches']} dedupe_key() collision(s) in "
                  f"this chunk's patch: patch_existing_rows() applied the same submitted "
                  f"update to more than one on-disk row sharing that key (its own "
                  f"documented policy for this -- see process_chunk()'s COLLISION NOTE)")
        if result["score_failures"]:
            all_score_failures.extend(f"chunk{label}:{n}" for n in result["score_failures"])
        if result["patch_error"]:
            print(f"    !! PATCH ERROR: {result['patch_error']}")
        agg_before.update(result["before_counts"])
        agg_after.update(result["after_counts"])
        agg_by_state.update(result["by_state"])
        agg_by_county.update(result["by_county"])
        agg_by_source.update(result["by_source"])
        for k, v in result["stats"].items():
            agg_stats.setdefault(k, []).append(v)

        print(f"    chunk {label}: {result['n']} rows, "
              f"{result['patches_pending']} rows changed, "
              f"{result['applied']} applied"
              f"{' (dry-run, not written)' if args.dry_run else ''}")
        gc.collect()

    print(f"\n[3] TOTAL: {total_n} rows across {len(chunks)} chunks, "
          f"{total_patches_pending} rows changed, {total_applied} applied"
          f"{f', {total_duplicate_key_matches} duplicate_key_matches' if total_duplicate_key_matches else ''}")

    print(f"\n[4] BEFORE -> AFTER coverage (top 25 by after-count):")
    for k, n_after in sorted(agg_after.items(), key=lambda x: -x[1])[:25]:
        n_before = agg_before.get(k, 0)
        pct = round(100 * n_after / total_n, 1) if total_n else 0.0
        delta = n_after - n_before
        delta_str = f" (+{delta})" if delta > 0 else (f" ({delta})" if delta < 0 else "")
        print(f"  {k:40s} {n_after:6d}  {pct:5.1f}%{delta_str}")

    elapsed = time.time() - t0
    print(f"\n{'=' * 70}")
    print(f"COMPLETE: {total_n} listings processed in {elapsed:.0f}s "
          f"({'DRY RUN -- nothing written' if args.dry_run else f'{total_applied} rows patched'})")
    print(f"{'=' * 70}")

    if all_score_failures:
        print(f"\n!! SCORE_BOARD_FAILED ({', '.join(all_score_failures)}): some chunks' "
              f"HOT/WARM/COLD tiers are STALE. Exiting non-zero.", flush=True)
        return 6
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
