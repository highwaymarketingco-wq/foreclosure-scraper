#!/usr/bin/env python3
"""One-off/repeatable backfill: run the REAL, unmodified enrichment_assessor_card.
enrich_assessor_card() against the ALREADY-PUBLISHED board's historical Florence SC rows.

WHY THIS EXISTS (2026-12-04, Round 3 follow-up). assessor_cards/florence_sc.py was built and
wired into main.py's enrichment chain tonight, but -- same shape this project has hit
repeatedly (tax_aging_surfaced, tax_owed, gis_attrs, Mecklenburg tax; see
backfill_mecklenburg_tax.py's own docstring) -- main.py's enrich tail only ever walks a run's
OWN newly-merged rows, never the historical backlog. gap_matrix's assessed_value column is
field-presence based (does the ROW have a non-zero market_value, not "does code exist"), so
Florence's ~3,838 existing board rows would sit unchecked forever without a dedicated pass.

Deliberately reuses enrich_assessor_card() wholesale -- not its own private _apply()/_aenrich()
-- so this backfill respects the SAME eligibility gating the live pipeline already applies
(grade, needs-sqft, has-structure, has-key; enrichment_assessor_card._is_card_eligible()), not
a looser "run on every row" pass. That means not every Florence row will get patched even
after this runs -- only the ones the module itself considers worth a card fetch. Still real
progress: Hermes's own live run tonight (docs/hermes_round3_findings_2026-12-04.md) sampled 3
real parcels successfully (sqft/beds/baths/market value/sale history all filled correctly).

CHECKPOINT FIX (2026-12-04, found live on this script's own 2nd real invocation). The module
never marks a NO-MATCH attempt on the row at all (enrichment_assessor_card.py: a failed/empty
fetch just `continue`s, no field, no timestamp) -- so a row that was tried-and-failed looks
IDENTICAL to a never-tried row on the next pass, and _rank_key()'s own ranking (grade, distress
score, has-parcel_id) is STABLE across calls (nothing about a failed row changes), so without
this fix every re-invocation just re-hammers the exact same top-`county_share` rows forever and
never reaches the other ~2,000 eligible ones. Confirmed live: round 1 matched 5/100, rounds 2-3
matched 1/100 each -- the same mostly-already-tried cohort. Fix: this script computes the SAME
selection enrich_assessor_card() would make (same _is_card_eligible/_rank_key, imported
directly rather than redriven, so it can never silently drift from the real selection) BEFORE
calling it, persists those dedupe_keys to a local JSON checkpoint regardless of outcome, and
excludes already-checkpointed keys from `board` on every future invocation -- so each real
round advances to a fresh cohort instead of retrying the same one.

    python scripts/backfill_florence_assessor_card.py --dry-run
    ASSESSOR_CARD_MAX=1500 BOARD_PATCH_ALLOW_LARGE=1 python scripts/backfill_florence_assessor_card.py --rounds 1
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Optional

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))

# enrich_assessor_card() itself checks ASSESSOR_CARD_ON and no-ops if unset -- force it on for
# this standalone backfill regardless of the caller's shell env, same as backfill_mecklenburg_
# tax.py does for FORECLOSURE_MECKLENBURG_MYDT.
os.environ.setdefault("ASSESSOR_CARD_ON", "1")

from foreclosure_scraper.board_stream import iter_board_rows  # noqa: E402
from foreclosure_scraper.enrichment_assessor_card import (  # noqa: E402
    _adapters, _eligible_grades, _is_card_eligible, _rank_key, enrich_assessor_card,
)
from foreclosure_scraper.models import Listing  # noqa: E402
from foreclosure_scraper.web_artifact import BoardLockBusy, board_lock, patch_existing_rows  # noqa: E402

_LIGHT_FIELDS = ("state", "county", "parcel_id", "street_address", "zip_code", "case_number",
                  "source_url", "listing_type", "source", "property_kind", "distress_score",
                  "latitude", "longitude", "living_sqft", "living_sqft_estimated",
                  "year_built", "bedrooms", "bathrooms", "market_value", "raw")
_WATCH_TOP_KEYS = ("living_sqft", "living_sqft_estimated", "year_built", "bedrooms",
                   "bathrooms", "market_value")
_RAW_KEY = "assessor_card"
_CHECKPOINT = REPO / "logs" / "backfill_florence_assessor_card.checkpoint.json"


def _load_checkpoint() -> set[str]:
    try:
        return set(json.loads(_CHECKPOINT.read_text()))
    except (OSError, ValueError):
        return set()


def _save_checkpoint(keys: set[str]) -> None:
    _CHECKPOINT.parent.mkdir(parents=True, exist_ok=True)
    _CHECKPOINT.write_text(json.dumps(sorted(keys)))


def _this_rounds_targets(board: list, keys: list, county_share: int) -> set[str]:
    """The exact dedupe_keys enrich_assessor_card() is about to attempt THIS call -- same
    eligibility + ranking it uses internally (imported directly, never redriven), so this can
    never silently drift from the real selection. Computed BEFORE the call so a tried-and-
    failed row still gets checkpointed (the module itself leaves no trace of a failure)."""
    adapters = _adapters()
    grades = _eligible_grades()
    ranked = sorted(
        ((li, k) for li, k in zip(board, keys) if _is_card_eligible(li, grades, adapters, False)),
        key=lambda pair: _rank_key(pair[0]), reverse=True,
    )
    return {k for _, k in ranked[:county_share] if k is not None}


def _dedupe_key(li) -> Optional[str]:
    try:
        return li.dedupe_key()
    except Exception:  # noqa: BLE001 - a row too malformed to key is simply skipped
        return None


def _snapshot(li: Listing) -> dict:
    s = {k: getattr(li, k, None) for k in _WATCH_TOP_KEYS}
    raw = li.raw if isinstance(li.raw, dict) else {}
    s["_raw_card"] = raw.get(_RAW_KEY)
    return s


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--rounds", type=int, default=1,
                     help="how many times to call enrich_assessor_card() in this invocation "
                          "(each round is its own ASSESSOR_CARD_MAX-capped pass over the "
                          "still-eligible rows; re-invoke the whole script across sessions to "
                          "keep grinding through the backlog)")
    args = ap.parse_args()

    docs = REPO / "docs"

    # BOARD I/O only happens at the final write below (patch_existing_rows()) -- same
    # narrowing rationale as backfill_mecklenburg_tax.py's own 2026-11-11 comment: everything
    # from here through the patches diff touches only in-memory Listing objects built by the
    # streamed read, never the board file, so none of it needs board_lock() held.
    board: list[Listing] = []
    keys: list[Optional[str]] = []
    before: list[dict] = []
    for rec in iter_board_rows(docs / "listings.json.gz"):
        if (rec.get("state") or "").strip().upper() != "SC":
            continue
        if (rec.get("county") or "").strip() != "Florence":
            continue
        li = Listing.model_construct(**{k: rec.get(k) for k in _LIGHT_FIELDS})
        board.append(li)
        keys.append(_dedupe_key(li))
        before.append(_snapshot(li))

    print(f"Florence/SC rows on board: {len(board):,}")

    # Same collision guard backfill_mecklenburg_tax.py applies BEFORE spending fetch budget,
    # not just at the write stage -- a dedupe_key shared with a sibling row (multi-unit/
    # multi-parcel cases) can never be safely patched, so there is no point burning a live
    # fetch on one.
    key_counts: dict[str, int] = {}
    for k in keys:
        if k is not None:
            key_counts[k] = key_counts.get(k, 0) + 1
    board_f, keys_f, before_f = [], [], []
    skipped_collision = 0
    for li, k, b4 in zip(board, keys, before):
        if k is not None and key_counts.get(k, 0) > 1:
            skipped_collision += 1
            continue
        board_f.append(li)
        keys_f.append(k)
        before_f.append(b4)
    if skipped_collision:
        print(f"  skipped {skipped_collision:,} rows up front: dedupe_key shared with a "
              f"sibling row on this board")
    board, keys, before = board_f, keys_f, before_f

    # CHECKPOINT: exclude rows this script has already put in front of enrich_assessor_card()
    # on a PRIOR invocation, tried or not -- otherwise the module's own stable ranking just
    # re-selects the exact same top-`county_share` rows forever (see module docstring above).
    tried = _load_checkpoint()
    if tried:
        board_u, keys_u, before_u = [], [], []
        skipped_tried = 0
        for li, k, b4 in zip(board, keys, before):
            if k is not None and k in tried:
                skipped_tried += 1
                continue
            board_u.append(li)
            keys_u.append(k)
            before_u.append(b4)
        print(f"  skipping {skipped_tried:,} rows already targeted by a prior invocation "
              f"({len(tried):,} total checkpointed)")
        board, keys, before = board_u, keys_u, before_u

    county_share = int(os.environ.get("ASSESSOR_CARD_COUNTY_MAX", "100"))
    total_stats: dict = {}
    total_applied = 0
    total_lost = 0
    for rnd in range(args.rounds):
        targets = _this_rounds_targets(board, keys, county_share)
        stats = enrich_assessor_card(board)
        print(f"  round {rnd + 1}/{args.rounds}: {stats}")
        for k, v in (stats or {}).items():
            if isinstance(v, (int, float)):
                total_stats[k] = total_stats.get(k, 0) + v
        if targets:
            tried |= targets
            _save_checkpoint(tried)
            print(f"  checkpointed {len(targets):,} targeted rows "
                  f"({len(tried):,} total checkpointed now)")

        patches: dict[str, dict] = {}
        collisions = 0
        for li, key, b4 in zip(board, keys, before):
            after = _snapshot(li)
            if after == b4:
                continue
            if key is None:
                continue
            if key_counts.get(key, 0) > 1:
                collisions += 1
                continue
            field_patch: dict = {}
            for k in _WATCH_TOP_KEYS:
                if after[k] != b4[k] and after[k] is not None:
                    field_patch[k] = after[k]
            if after["_raw_card"] != b4["_raw_card"] and after["_raw_card"] is not None:
                field_patch["raw"] = {_RAW_KEY: after["_raw_card"]}
            if field_patch:
                patches[key] = field_patch

        print(f"  round {rnd + 1} patches staged: {len(patches):,} "
              f"(dropped as dedupe_key collisions: {collisions:,})")

        if patches and not args.dry_run:
            try:
                with board_lock(owner="backfill_florence_assessor_card", wait=3600):
                    result = patch_existing_rows(patches, {"source": "backfill_florence_assessor_card"})
                print(f"  round {rnd + 1} write result: {result}")
                total_applied += len(patches)
            except BoardLockBusy as exc:
                print(f"  round {rnd + 1}: board lock busy, this round's patches lost: {exc}")
                total_lost += len(patches)
        elif patches:
            print(f"  round {rnd + 1}: --dry-run, not writing {len(patches):,} patches")

    print(f"Totals across {args.rounds} round(s): {total_stats}")
    print(f"total patches applied: {total_applied:,}, lost to lock contention: {total_lost:,}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
