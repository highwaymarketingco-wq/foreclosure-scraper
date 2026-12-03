#!/usr/bin/env python3
"""Backfill: search Richland Library's Polaris "Local History and Obituary Index" LIVE, by
owner surname, for each eligible SC Richland board row (enrichment_richland_polaris_obituary.py)
and patch raw['obituary'] (+ raw['richland_polaris_obituary_search'], the search-attempt record)
onto the board.

A live network call per row -- two plain GETs sharing one session cookie (no VIEWSTATE round-
trip; see the enrichment module's own docstring for why this is NOT the WebForms-postback dead
end it looks like at a glance). --max-rows caps a single invocation (self-looping wrapper
pattern already used by every other continuous backfill here); a small per-row delay keeps this
a light, polite load on the library's own public catalog.

Usage:
    python scripts/backfill_richland_polaris_obituary.py --dry-run --max-rows 10
    python scripts/backfill_richland_polaris_obituary.py --max-rows 50 --allow-large
"""
from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))

from foreclosure_scraper.board_stream import iter_board_rows  # noqa: E402
from foreclosure_scraper.enrichment_richland_polaris_obituary import (  # noqa: E402
    RAW_KEY, SRC_KEY, _eligible, enrich_richland_polaris_obituary,
)
from foreclosure_scraper.models import Listing  # noqa: E402
from foreclosure_scraper.web_artifact import (  # noqa: E402
    BoardChangedSinceLoad, BoardLockBusy, _APPEND_SIG_FIELDS, board_lock,
    board_patch_size_state, patch_existing_rows,
)

_LIGHT_FIELDS = _APPEND_SIG_FIELDS + ("raw", "state", "county", "owner_name")
_WATCH_KEYS = (SRC_KEY, RAW_KEY)
_PAGE_DELAY_S = 1.0  # between owners -- a light, polite pace for the library's own catalog


def _light(rec: dict) -> Listing:
    return Listing.model_construct(**{k: rec.get(k) for k in _LIGHT_FIELDS})


def _collect_candidates(docs: Path, max_rows: int) -> tuple[dict[str, Listing], dict[str, dict]]:
    """Returns (candidates, before), capped at max_rows -- see enrichment_richland_polaris_
    obituary._eligible() for the exact gate (SC, Richland, a person-shaped owner name, not
    already searched)."""
    cands: dict[str, Listing] = {}
    before: dict[str, dict] = {}
    for rec in iter_board_rows(docs / "listings.json.gz"):
        if len(cands) >= max_rows:
            break
        li = _light(rec)
        if not _eligible(li):
            continue
        try:
            key = li.dedupe_key()
        except Exception:  # noqa: BLE001
            continue
        before[key] = dict(li.raw) if isinstance(li.raw, dict) else {}
        cands[key] = li
    return cands, before


class _PacedSession:
    """Wraps an httpx.Client so every GET this backfill makes sleeps first -- the bare module
    (enrich_richland_polaris_obituary) stays pace-agnostic for its own unit tests, which use a
    fake session with no delay at all."""

    def __init__(self, inner):
        self._inner = inner

    def get(self, *a, **k):
        time.sleep(_PAGE_DELAY_S)
        return self._inner.get(*a, **k)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--allow-large", action="store_true")
    ap.add_argument("--max-rows", type=int, default=50)
    args = ap.parse_args()

    docs = REPO / "docs"
    candidates, before = _collect_candidates(docs, args.max_rows)
    print(f"SC Richland candidates with a person-shaped owner, not yet searched: "
          f"{len(candidates):,} (this invocation capped at --max-rows {args.max_rows:,})")
    if not candidates:
        print("\nnothing to do.")
        return 0

    import httpx
    listings = list(candidates.values())
    stats = enrich_richland_polaris_obituary(
        listings, session=_PacedSession(httpx.Client(timeout=25, follow_redirects=True)))
    print(f"\nstats: {stats}")

    patches: dict[str, dict] = {}
    qualified = 0
    for key, li in candidates.items():
        b = before[key]
        raw_patch = {k: li.raw.get(k) for k in _WATCH_KEYS
                    if isinstance(li.raw, dict) and li.raw.get(k) != b.get(k)}
        if raw_patch:
            patches[key] = {"raw": raw_patch}
            if RAW_KEY in raw_patch:
                qualified += 1
    print(f"\npatches staged: {len(patches):,} (of which {qualified:,} carry a real "
          f"obituary citation match)")

    if args.dry_run:
        print("\nDRY RUN -- nothing written.")
        return 0
    if not patches:
        print("\nnothing to do.")
        return 0

    size_state = board_patch_size_state(docs)
    _allow_large = args.allow_large or os.environ.get(
        "BOARD_PATCH_ALLOW_LARGE", "").strip().lower() in ("1", "true", "yes")
    if not size_state["ok"] and not _allow_large:
        print(f"\nREFUSING: {size_state['reason']}. Re-run with --allow-large.")
        return 1
    if _allow_large:
        os.environ["BOARD_PATCH_ALLOW_LARGE"] = "1"

    # Retry pattern matches backfill_watauga_tax_search.py's own (board_lock's wait=/poll=
    # already retries internally up to 600s; the outer _ATTEMPTS loop additionally covers
    # BoardChangedSinceLoad, giving real headroom beyond one 600s window) -- avoids throwing
    # away a whole invocation's worth of live network fetches to a late lock collision.
    _ATTEMPTS = 8
    result = None
    for attempt in range(_ATTEMPTS):
        try:
            with board_lock(REPO, owner="richland_polaris_obituary_backfill", wait=600, poll=10):
                result = patch_existing_rows(patches, {"qualified": qualified}, docs_dir=docs)
            break
        except (BoardLockBusy, BoardChangedSinceLoad) as exc:
            if attempt == _ATTEMPTS - 1:
                raise
            print(f"  board write contention (attempt {attempt + 1}/{_ATTEMPTS}), retrying: "
                  f"{type(exc).__name__}: {exc}")
    print(f"\nwrote board: patched {result['applied']:,}/{len(patches):,} rows "
          f"(existing: {result['existing']:,}, not_found: {result['not_found']:,}, "
          f"duplicate_key_matches: {result['duplicate_key_matches']:,})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
