#!/usr/bin/env python3
"""Backfill REAL heated sqft (+ beds/baths) from county assessor cards.

WHY. ARV is built from $/sqft rehab tiers on ``living_sqft``; without true sqft,
calc caps ARV confidence at MEDIUM and falls back to a crude bid/tax proxy. The
nightly run chews the missing-sqft backlog at ASSESSOR_CARD_MAX/run; this
script grinds it on demand in daylight, bounded + resumable (the enricher skips
leads that already have true sqft, so each pass advances the queue). The
backlog is large and growing (913k-row board, 2026-12-14: ~205k built leads
still missing/estimated sqft, concentrated in a few bulk-imported counties --
Greenville alone is most of it) and not what this docstring once said (a
stale "~12k... Rutherford 4.7k, Buncombe 3.1k..." estimate from when the board
was far smaller; left uncorrected to a specific number since it will be stale
again by the next time this is read -- run --dry-run for today's real count).

Card render is slow (~seconds/lead), so pick --max for the time you have
(~1500/pass is a reasonable daytime chunk). Filling sqft clears the ESTIMATE
flag, so touched leads are re-graded here -> their ARV can move to HIGH.

SAFETY: board-lock-guarded (won't write while a scrape run holds the lock).

REWRITTEN 2026-12-14: was load_board(DOCS) (~2.8GB for the whole board) called
TWICE (once for the dry-run-style stats, again inside the lock "to fold the
freshest sidecar"). A first streamed rewrite built a full Listing for every
row the real eligibility gate (enrichment_assessor_card._is_card_eligible, not
this script's own looser, dry-run-display-only _eligible()) accepted -- safe
when that population was the ~12k the docstring claimed, but measured against
today's real ~205k it peaked at 5.6-6.1GB RSS, close to the OOM this rewrite
exists to fix. The ORIGINAL script never faced this because enrich_assessor_
card()'s own _aenrich() applies a fair-share rank-and-cap (grouped by county,
_rank_key, a per-county share bounded by ASSESSOR_CARD_COUNTY_MAX, the whole
slate bounded by ASSESSOR_CARD_MAX) BEFORE any per-row work, shrinking its
`listings` argument to at most ASSESSOR_CARD_MAX regardless of how many came
in -- but that happens AFTER full Listings already exist in memory, and this
script cannot change enrich_assessor_card()'s Iterable[Listing] signature to
move that earlier (a real, live caller in main.py's own pipeline on an already
-small batch -- changing it was out of scope, same reasoning as every other
rewrite this week that left a library function's signature alone). Fixed by
reproducing the SAME fair-share algorithm one step earlier, on thin,
model_construct()'d Listings (reusing _rank_key itself, not a re-derived
substitute) kept in a bounded per-county min-heap (size ASSESSOR_CARD_COUNTY_
MAX) as the board streams -- so at most ~(adapter counties x county cap) thin
rows are ever in memory, not the whole eligible population. Only the capped
winners (at most ASSESSOR_CARD_MAX) are promoted to full Listing.model_
validate(rec) objects, via iter_board_rows_with_detail(keys=LAZY_DETAIL_KEYS)
rather than plain iter_board_rows() -- load_board() merges the lazy-detail
sidecar (comps, vision, ...) into raw before handing Listings to a caller, and
vcalc.compute() reads raw["comps"]/raw["vision"] directly, so a plain streamed
row would silently lack them. enrich_assessor_card() itself is unchanged and
still gets the same small, already-capped-equivalent list it always would
have ranked down to internally -- this script's own fair-share pass and its
internal one agree because both reuse the identical _rank_key/grouping/share
math, just at different points in the pipeline.

shared_points NOTE: enrich_assessor_card()'s own _aenrich() computes
block_binding.shared_points() from whatever `listings` it receives, to detect
a geocoder-fallback point many rows share (the Anderson SC courthouse-parcel-
on-446-rows bug class) before trusting a lat/lng-derived parcel key. Recomputing
it from only the eligible subset -- rather than the whole board, as the
original script's single unfiltered enrich_assessor_card(board) call did --
would silently weaken that guard: a point shared by 8+ rows board-wide might
have only 1-2 representatives in the subset, never reaching the threshold.
Fixed with a small, additive enrichment_assessor_card.py change: an optional
shared_points parameter (None preserves the original compute-from-listings
behavior for every other caller), so this script can pass the one true,
whole-board-computed set in in its place.

USAGE:
    python scripts/sqft_backfill.py --dry-run          # count eligible, no write
    python scripts/sqft_backfill.py --max 1500         # fill up to 1500, then write
"""
from __future__ import annotations

import argparse
import collections
import heapq
import itertools
import os
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))

from foreclosure_scraper.block_binding import shared_points as _shared_points  # noqa: E402
from foreclosure_scraper.board_stream import iter_board_rows, iter_board_rows_with_detail  # noqa: E402
from foreclosure_scraper.enrichment_assessor_card import (  # noqa: E402
    _adapters, _DEFAULT_COUNTY_MAX, _DEFAULT_MAX, _eligible_grades, _is_card_eligible,
    _rank_key, enrich_assessor_card,
)
from foreclosure_scraper.models import Listing  # noqa: E402
from foreclosure_scraper.valuation import calc as vcalc, grading as vgrade  # noqa: E402
from foreclosure_scraper.web_artifact import (  # noqa: E402
    LAZY_DETAIL_KEYS, board_lock, patch_existing_rows,
)

DOCS = "docs"

# Every field enrich_assessor_card.py's _apply() or _aenrich()'s own parcel-key
# resolver can write, plus the two raw sub-keys this script's own re-grade step
# writes. Exhaustive -- see both functions' bodies, re-confirmed 2026-12-14.
_TOP_LEVEL_WRITES = ("parcel_id", "living_sqft", "living_sqft_estimated", "year_built",
                     "bedrooms", "bathrooms", "market_value", "assessed_value")
_RAW_WRITES = ("assessor_card", "calc", "grade")


def _eligible(rec: dict) -> bool:
    """Built (not land) lead whose sqft is missing or only an estimate. Dry-run
    display only -- a cheap, deliberately LOOSER over-approximation of the real
    gate (enrichment_assessor_card._is_card_eligible), which also needs a
    covered county, grade, and a usable key. Never used to decide --apply
    candidacy -- main()'s own apply path calls _is_card_eligible directly."""
    kind = str(rec.get("property_kind") or "").lower()
    if "land" in kind or "vacant" in kind:
        return False
    return (not rec.get("living_sqft")) or bool(rec.get("living_sqft_estimated"))


def _dedupe_key(li) -> str | None:
    try:
        return li.dedupe_key()
    except Exception:  # noqa: BLE001 - a row too malformed to key is simply skipped
        return None


def _snapshot(li) -> dict:
    raw = li.raw if isinstance(li.raw, dict) else {}
    snap = {f: getattr(li, f, None) for f in _TOP_LEVEL_WRITES}
    snap["raw"] = {k: raw.get(k) for k in _RAW_WRITES}
    return snap


def _diff_patch(li, before: dict) -> dict | None:
    """Only the fields that actually changed since `before`, in patch_existing_rows'
    one-level-deep raw-merge shape. None when nothing changed."""
    patch: dict = {}
    for f in _TOP_LEVEL_WRITES:
        after = getattr(li, f, None)
        if after != before[f]:
            patch[f] = after
    raw = li.raw if isinstance(li.raw, dict) else {}
    raw_patch = {k: raw.get(k) for k in _RAW_WRITES if raw.get(k) != before["raw"][k]}
    if raw_patch:
        patch["raw"] = raw_patch
    return patch or None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--max", type=int, default=1500, help="max cards to render this pass")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    # The enricher reads this at call time (os.environ.get inside _aenrich) to bound its work.
    os.environ["ASSESSOR_CARD_MAX"] = str(args.max)
    os.environ.setdefault("ASSESSOR_CARD_ON", "1")

    docs_path = REPO / DOCS / "listings.json.gz"

    if args.dry_run:
        elig = 0
        by_county: collections.Counter = collections.Counter()
        scanned = 0
        for rec in iter_board_rows(docs_path):
            scanned += 1
            if _eligible(rec):
                elig += 1
                by_county[rec.get("county") or "?"] += 1
        print(f"board: {scanned} | eligible (built, missing/estimate sqft): {elig}")
        print("top eligible counties:")
        for co, c in by_county.most_common(12):
            print(f"   {c:5d}  {co}")
        print(f"this pass will render up to {args.max} cards.")
        print("DRY RUN — no render, no write.")
        return 0

    # Pass 1: shared_points over the WHOLE board (lat/lng only, cheap -- see
    # block_binding.shared_points, dict-compatible via its own _get() helper).
    shared_pts = _shared_points(iter_board_rows(docs_path))

    # Pass 2: the whole-board true-sqft count, plus the REAL eligibility gate
    # (_is_card_eligible, not the display-only _eligible above) via a throwaway
    # thin Listing per row, feeding a BOUNDED per-county heap -- _aenrich()'s own
    # fair-share ranking (_rank_key, then top county_cap per county, bounded by
    # cap overall) reused here via the same private functions, so this script's
    # own candidate pool is capped the identical way before ANY full Listing
    # gets built. Measured 2026-12-14: the board's real eligible count is
    # ~205k, not the docstring's stale "~12k" (Greenville alone carries most of
    # it); holding that many Listings -- even model_construct()'d thin ones,
    # since each still references its row's real raw dict -- peaked at 5.6-
    # 6.1GB RSS, a real OOM risk the original script's single enrich_assessor_
    # card(board) call never had to face (it built the fair-share cap FIRST,
    # inside _aenrich, from a `listings` argument that was already small
    # relative to the whole board when this script was last sized).
    adapters = _adapters()
    grades = _eligible_grades()
    skip_render = os.environ.get("ASSESSOR_CARD_SKIP_RENDER", "").lower() in ("1", "true", "yes")
    cap = int(os.environ.get("ASSESSOR_CARD_MAX", str(_DEFAULT_MAX)))
    county_cap = int(os.environ.get("ASSESSOR_CARD_COUNTY_MAX", str(_DEFAULT_COUNTY_MAX)))

    scanned = 0
    before = 0
    total_eligible = 0  # a plain counter, not the heap sizes -- those are capped at county_cap
    heaps: dict[tuple, list] = {}
    tie = itertools.count()
    for rec in iter_board_rows(docs_path):
        scanned += 1
        if rec.get("living_sqft") and not rec.get("living_sqft_estimated"):
            before += 1
        thin = Listing.model_construct(
            state=rec.get("state"), county=rec.get("county"),
            raw=rec.get("raw") if isinstance(rec.get("raw"), dict) else {},
            living_sqft=rec.get("living_sqft"),
            living_sqft_estimated=rec.get("living_sqft_estimated"),
            property_kind=rec.get("property_kind"), parcel_id=rec.get("parcel_id"),
            street_address=rec.get("street_address"), zip_code=rec.get("zip_code"),
            case_number=rec.get("case_number"), source_url=rec.get("source_url"),
            latitude=rec.get("latitude"), longitude=rec.get("longitude"))
        if not _is_card_eligible(thin, grades, adapters, skip_render):
            continue
        total_eligible += 1
        key = ((thin.state or "").strip(), (thin.county or "").strip())
        heap = heaps.setdefault(key, [])
        item = (_rank_key(thin), next(tie), _dedupe_key(thin))
        if len(heap) < county_cap:
            heapq.heappush(heap, item)
        elif item > heap[0]:
            heapq.heapreplace(heap, item)

    # Same fair-share slice _aenrich() applies, computed from each county's
    # bounded top-county_cap instead of its (potentially huge) full list --
    # equivalent as long as share <= county_cap, which the min() below always
    # holds, so the heap never discarded anything the slice could have wanted.
    share = max(1, min(county_cap, -(-cap // max(1, len(heaps)))))
    winners: list = []
    for heap in heaps.values():
        winners.extend(heapq.nlargest(share, heap))
    winners.sort(reverse=True)
    winners = winners[:cap]
    key_counts: dict = {}
    for _, _, dk in winners:
        if dk is not None:
            key_counts[dk] = key_counts.get(dk, 0) + 1
    winner_keys = {dk for _, _, dk in winners if dk is not None and key_counts[dk] == 1}

    # Pass 3: now that the winners are known (bounded by cap), stream once more
    # -- this time WITH the lazy-detail sidecar merged in (comps/vision/...,
    # which load_board() would also have merged; vcalc.compute() reads
    # raw["comps"]/raw["vision"] directly, so a plain iter_board_rows() row
    # would silently lack them) -- and build a FULL Listing.model_validate(rec)
    # (load_board()'s own construction call) for just those rows.
    targets: list = []
    by_county: collections.Counter = collections.Counter()
    if winner_keys:
        for rec in iter_board_rows_with_detail(docs_path, keys=LAZY_DETAIL_KEYS):
            thin = Listing.model_construct(
                state=rec.get("state"), county=rec.get("county"),
                parcel_id=rec.get("parcel_id"), street_address=rec.get("street_address"),
                zip_code=rec.get("zip_code"), case_number=rec.get("case_number"),
                source_url=rec.get("source_url"))
            if _dedupe_key(thin) not in winner_keys:
                continue
            li = Listing.model_validate(rec)
            targets.append(li)
            by_county[li.county or "?"] += 1

    print(f"board: {scanned} | eligible (built, missing/estimate sqft, card-covered county): "
          f"{total_eligible} | this pass: {len(targets)}")
    print("top counties this pass:")
    for co, c in by_county.most_common(12):
        print(f"   {c:5d}  {co}")
    print(f"this pass will render up to {args.max} cards.")

    if not targets:
        print("nothing eligible — board not touched.")
        return 0

    befores = [_snapshot(li) for li in targets]

    with board_lock(owner="sqft_backfill"):
        filled = enrich_assessor_card(targets, shared_points=shared_pts)
        print(f"enrich_assessor_card: {filled}")

        # Re-grade the leads the card just touched so new sqft lifts ARV confidence.
        touched = [li for li in targets if isinstance(li.raw, dict) and "assessor_card" in li.raw]
        regraded = 0
        for li in touched:
            try:
                c = vcalc.compute(li)
                g = vgrade.grade(li, c)
                li.raw["calc"] = vcalc.to_dict(c)
                li.raw["grade"] = vgrade.to_dict(g)
                regraded += 1
            except Exception:  # noqa: BLE001
                pass
        print(f"re-graded {regraded} card-touched leads")

        newly_true = sum(
            1 for li, snap in zip(targets, befores)
            if li.living_sqft and not li.living_sqft_estimated
            and not (snap["living_sqft"] and not snap["living_sqft_estimated"])
        )
        after = before + newly_true

        keys = [_dedupe_key(li) for li in targets]
        key_counts: dict = {}
        for k in keys:
            if k is not None:
                key_counts[k] = key_counts.get(k, 0) + 1
        patches: dict = {}
        for li, key, snap in zip(targets, keys, befores):
            if key is None or key_counts.get(key, 0) > 1:
                continue
            patch = _diff_patch(li, snap)
            if patch is not None:
                patches[key] = patch

        if not patches:
            print(f"true-sqft leads: {before} -> {after} (+{after - before})")
            print("no rows changed — board not touched.")
            return 0

        summary = {
            "by_source": dict(collections.Counter(li.source for li in targets if li.source)),
            "notes": f"sqft backfill: true-sqft {before} -> {after} (+{after - before})",
        }
        result = patch_existing_rows(patches, summary, docs_dir=DOCS)
        print(f"true-sqft leads: {before} -> {after} (+{after - before})")
        print(f"patched {len(patches)} rows (applied={result.get('applied', 0)})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
