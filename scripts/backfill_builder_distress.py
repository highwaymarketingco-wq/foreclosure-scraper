#!/usr/bin/env python3
"""Apply the builder_distress signal that ingest_liensnc.py defines but never populated.

ingest_liensnc.py's own docstring states the distress signal is a CLUSTER, not a
lone filing:

    "a project with 'Active Related Filings? = Yes' (multiple contractors preserving
     lien rights on one job) or the same address appearing on multiple rows = an
     over-leveraged flipper/builder running out of capital, contractors lining up to
     file mechanic's liens = a motivated seller BEFORE bank foreclosure"

Everything downstream is already wired -- enrichment_lead_signals.py:114 reads
raw['builder_distress'] and emits the 'builder_distress' signal, and
web_artifact.py:484 ships it to the dashboard -- but the flag is set on 0 of the
56,452 liensnc rows on the published board.

Two reasons it was missing: these rows entered by a path that skipped the flag,
and the address-cluster half of the test was unmeasurable until the raw re-parse
(scripts/backfill_liensnc_raw.py) recovered street addresses.

Uses the SAME rule as the ingester (cluster = address seen >= 2; related =
"Active Related Filings? == Yes"), writes the SAME shape, then recomputes lead
signals so distress_stack / signal_stack / intent_score pick it up. Fills only --
never adds or removes a row, so the count guard is untouched.

REWRITTEN 2026-12-14 to stream the board instead of load_board(). The original
called load_board() -- full in-memory materialization of all ~913K rows -- then
wrote the whole board back via write_artifact(). Confirmed live (2026-12-09) this
grew to 20.6GB / 91.9% of VM2's 22GB RAM in 17 minutes under BOARD_LOAD_ALLOW_LARGE=1
(killed before it OOM'd anything; see project memory "builder_distress near-OOM").

THE FIX, same shape as backfill_comps.py's 2026-11-11 rewrite:
  - Board I/O is STREAMED (board_stream.iter_board_rows()), never load_board(). Only
    rows whose source contains "liensnc" -- 56,452 of 913K+, a FIXED, bounded ~6%
    slice of the board, not scaled by board size the way comps/divorce candidates
    are -- become Listing objects; every other row is discarded as it streams past.
  - enrich_lead_signals() is called on just this liensnc subset instead of the whole
    board. It is a pure per-row function (reads/writes only that row's own
    raw['signal_stack']/['intent_score']/['intent_band'], see its own docstring --
    "Mutates in place; idempotent") with no cross-row aggregation, so this produces
    byte-identical output for every row it touches. The old load_board()-based call
    re-scored literally every row on the board as a side effect of having them all
    in memory anyway, not because this backfill's own job needed that: the normal
    pipeline (main.py) already re-scores the whole board on its own schedule, and
    re-deriving that here requires re-materializing exactly the board this rewrite
    exists to stop loading. Narrowed deliberately, not accidentally.
  - The write is patch_existing_rows() (only the liensnc rows whose raw actually
    changed, diffed before/after -- same pattern backfill_comps.py uses), never
    write_artifact()'s full-board re-serialize.
  - board_lock() wraps ONLY the final patch_existing_rows() write, not the read.

    python scripts/backfill_builder_distress.py --dry-run
    python scripts/backfill_builder_distress.py
"""
from __future__ import annotations

import argparse
import collections
import copy
import sys
from pathlib import Path
from typing import Optional

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))
DOCS = REPO / "docs"

from foreclosure_scraper.board_stream import iter_board_rows  # noqa: E402
from foreclosure_scraper.enrichment_lead_signals import enrich_lead_signals  # noqa: E402
from foreclosure_scraper.models import Listing  # noqa: E402
from foreclosure_scraper.web_artifact import BoardLockBusy, board_lock, patch_existing_rows  # noqa: E402

# Identity fields dedupe_key() needs, same set backfill_comps.py uses.
_IDENTITY_FIELDS = ("state", "county", "parcel_id", "street_address", "zip_code",
                    "case_number", "source_url")
# raw sub-keys this backfill (builder_distress) + its lead-signals re-score
# (signal_stack/intent_score/intent_band) can set -- diffed before/after per row.
_RAW_WATCH_KEYS = ("builder_distress", "signal_stack", "intent_score", "intent_band")


def _dedupe_key(li: Listing) -> Optional[str]:
    try:
        return li.dedupe_key()
    except Exception:  # noqa: BLE001 - a row too malformed to key is simply skipped
        return None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    # BOARD I/O (streamed, read-only) happens here, before any lock -- discarded rows
    # never become Listing objects. Only liensnc rows are kept; everything else is
    # dropped as it streams past, so memory is bounded by the liensnc row count
    # (56,452, a fixed slice of this board), not by the board's 913K+ total.
    rows: list[Listing] = []
    keys: list[Optional[str]] = []
    before: list[dict] = []
    scanned = 0
    for rec in iter_board_rows(DOCS / "listings.json.gz"):
        scanned += 1
        if "liensnc" not in str(rec.get("source") or ""):
            continue
        li = Listing.model_construct(
            **{k: rec.get(k) for k in _IDENTITY_FIELDS},
            source=rec.get("source"),
            raw=rec.get("raw") if isinstance(rec.get("raw"), dict) else {},
        )
        rows.append(li)
        keys.append(_dedupe_key(li))
        raw = li.raw if isinstance(li.raw, dict) else {}
        before.append(copy.deepcopy({k: raw.get(k) for k in _RAW_WATCH_KEYS}))

    print(f"board {scanned:,} | liensnc {len(rows):,}")

    # cluster = same property address on 2+ filings (the ingester's rule)
    counts: collections.Counter = collections.Counter()
    for li in rows:
        a = (getattr(li, "street_address", None) or "").strip().upper()
        if a:
            counts[a] += 1

    st: collections.Counter = collections.Counter()
    for li in rows:
        raw = li.raw if isinstance(getattr(li, "raw", None), dict) else {}
        blk = raw.get("liensnc") or {}
        a = (getattr(li, "street_address", None) or "").strip().upper()
        cluster = bool(a) and counts.get(a, 0) >= 2
        related = str(blk.get("related_filings", "")).strip().lower() == "yes"
        if not (cluster or related):
            continue
        if not raw.get("builder_distress"):
            raw["builder_distress"] = {
                "related_filings": related,
                "cluster": cluster,
                "source": "liensnc",
            }
            st["flagged"] += 1
            st["both"] += 1 if (cluster and related) else 0
            st["related_only"] += 1 if (related and not cluster) else 0
            st["cluster_only"] += 1 if (cluster and not related) else 0
        li.raw = raw

    print(f"\nbuilder_distress flagged: {st['flagged']:,}")
    print(f"   both (cluster AND related): {st['both']:,}   <- strongest")
    print(f"   related filings only      : {st['related_only']:,}")
    print(f"   address cluster only      : {st['cluster_only']:,}")

    if args.dry_run:
        print("\n--dry-run: nothing written")
        return 0

    # Re-run signals on the liensnc rows held in memory -- see module docstring for
    # why this is scoped to liensnc rather than the whole board.
    stats = enrich_lead_signals(rows)
    print(f"\nenrich_lead_signals: {stats}")

    # Diff + patch -- same pattern as backfill_comps.py: only rows whose watched raw
    # keys actually changed get a patch, keyed by dedupe_key(), skipping any key this
    # batch could not uniquely resolve.
    key_counts: dict[str, int] = {}
    for k in keys:
        if k is not None:
            key_counts[k] = key_counts.get(k, 0) + 1

    patches: dict[str, dict] = {}
    collisions = 0
    for li, key, b4 in zip(rows, keys, before):
        raw = li.raw if isinstance(li.raw, dict) else {}
        after = {k: raw.get(k) for k in _RAW_WATCH_KEYS}
        changed = {k: v for k, v in after.items() if v != b4.get(k)}
        if not changed:
            continue
        if key is None:
            continue
        if key_counts.get(key, 0) > 1:
            collisions += 1
            continue
        patches[key] = {"raw": changed}

    print(f"patches staged: {len(patches):,} (dropped as dedupe_key collisions: {collisions:,})")
    if not patches:
        print("no changes to write.")
        return 0

    # THE LOCK, narrowed to just this write -- patch_existing_rows() self-enforces
    # require_board_lock() regardless, so this is belt-and-suspenders.
    try:
        with board_lock(REPO, owner="backfill_builder_distress", wait=3600, poll=10):
            result = patch_existing_rows(
                patches,
                {"backfill_builder_distress": f"n={len(patches)}, flagged={st['flagged']}, "
                                              f"both={st['both']}, related_only={st['related_only']}, "
                                              f"cluster_only={st['cluster_only']}"},
                docs_dir=DOCS)
    except BoardLockBusy as exc:
        print(f"{exc} -- refusing to write ({len(patches):,} patches from this invocation are "
              f"lost; re-run to redo them and retry).")
        return 1
    print(f"patch_existing_rows: {result}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
