#!/usr/bin/env python3
"""One-time catch-up for enrichment_gis_attrs.py against Mecklenburg.

FOUND 2026-10-23: investigating atty_legal_description (335,515 est_affected board-wide,
Mecklenburg at 1.92%), traced the real producer -- gap_matrix's own next_action text just
says "existing enrichers", no specific module named. enrichment_gis_attrs.py is the real
producer (writes raw['gis_attrs_full'], which gap_matrix's _LEGAL_KEYS regex reads). Checked
directly: of 39,861 Mecklenburg rows, raw['gis']['queried'] is set on ZERO of them -- this
enricher has NEVER run against a single Mecklenburg row, despite being wired into main.py's
regular run() (line 1975-1977) and merge_today_sources.py. The 1,001 rows that DO carry
gis_attrs_full got it from a DIFFERENT path (parcel_cache_join), and of those, 604 (60.3%)
already have a real txt_legaldesc value -- strong evidence this is a dormant-producer
coverage gap, not a data-availability ceiling like deed_chain turned out to be.

Scoped to ONE county (not the whole 280K-472K-row board) specifically because
enrich_gis_attrs() is too complex to safely trim raw keys for (parcel_cache lookups,
owner_freshness staleness checks, a live-GIS-query fallback, several raw sub-keys
(gis.owner/mailing/last_sale/queried/source, gis_attrs, gis_attrs_full) plus several
top-level Listing fields (assessed_value, market_value, tax_value, living_sqft, year_built,
acreage, land_use, owner_name, street_address)) -- a full-raw-dict load of just Mecklenburg's
39,861 rows is a bounded, measured-safe population, unlike a board-wide full-raw-dict load.

    python scripts/backfill_mecklenburg_gis_attrs.py --dry-run
    BOARD_PATCH_ALLOW_LARGE=1 python scripts/backfill_mecklenburg_gis_attrs.py --allow-large
"""
from __future__ import annotations

import argparse
import asyncio
import copy
import os
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))

from collections import Counter  # noqa: E402

from foreclosure_scraper import board_db  # noqa: E402
from foreclosure_scraper.block_binding import FALLBACK_POINT_MIN_ROWS, imprecise_point  # noqa: E402
from foreclosure_scraper.board_stream import iter_board_rows  # noqa: E402
from foreclosure_scraper.enrichment_gis_attrs import enrich_gis_attrs  # noqa: E402
from foreclosure_scraper.models import Listing  # noqa: E402
from foreclosure_scraper.web_artifact import (  # noqa: E402
    LAZY_DETAIL_KEYS, BoardLockBusy, board_lock, board_patch_size_state, patch_existing_rows,
)

COUNTY = "Mecklenburg"
_TOP_FIELDS = ("assessed_value", "market_value", "tax_value", "living_sqft",
               "year_built", "acreage", "land_use", "owner_name", "street_address")
# owner_name_as_of is the owner's freshness stamp. Left out of this tuple (as it was until
# 2026-12-21), a refreshed owner was saved without its stamp, looked stale again on the next
# pass, and was refreshed again: 22,298 rows re-saved every pass.
_RAW_WATCH_KEYS = ("gis", "gis_attrs", "gis_attrs_full", "owner_name_as_of")


def _county_rows(docs_dir):
    """(row id, stored key, row) of the county's rows. On a database board each row keeps its
    id (a row on a shared key is then saved by id); on a file board both are None."""
    if board_db.routes(docs_dir):
        for lid, key, rec in board_db.iter_records_with_ids():
            if (rec.get("county") or "").strip() == COUNTY:
                raw = rec.get("raw")
                if isinstance(raw, dict):      # the same row iter_board_rows() would yield
                    for k in LAZY_DETAIL_KEYS:
                        raw.pop(k, None)
                yield lid, key, rec
    else:
        for rec in iter_board_rows(docs_dir / "listings.json.gz"):
            if (rec.get("county") or "").strip() == COUNTY:
                yield None, None, rec


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--allow-large", action="store_true")
    ap.add_argument("--max-rows", type=int, default=0,
                    help="process at most this many never-queried rows this run "
                         "(0 = all); lets a long run be chunked into safe, "
                         "independently-patched batches")
    ap.add_argument("--rest-hours", type=float, default=6.0,
                    help="after a capped pass that found no never-queried row, later runs "
                         "exit at once for this many hours (0 = never rest)")
    args = ap.parse_args()

    from foreclosure_scraper.patch_identity import mark_idle, resting
    idle_marker = REPO / "logs" / "backfill_mecklenburg_gis_attrs.idle"
    if not args.dry_run and args.rest_hours > 0 and resting(idle_marker, args.rest_hours):
        print(f"resting: the last pass saved nothing ({idle_marker.name})")
        return 0

    docs_dir = REPO / "docs"
    if not args.dry_run:
        size_state = board_patch_size_state(docs_dir)
        if not size_state["ok"] and not args.allow_large:
            print(f"REFUSING: {size_state['reason']}. Re-run with --allow-large.")
            return 1
        if args.allow_large:
            os.environ["BOARD_PATCH_ALLOW_LARGE"] = "1"

    # FIXED 2026-11-23 (found live, board-wide's sibling backfill_gis_attrs_boardwide.py was
    # frozen at an identical "N more left" count for 43 hours/112 cycles straight -- the same
    # enrich_gis_attrs() code this script calls silently skips a fallback-point/geocode-imprecise
    # row without ever stamping it queried=True, so it stays "never-queried" and gets re-selected
    # forever unless the CALLER excludes it from selection ahead of time). This script had NO
    # such pre-filter at all (unlike board-wide's, which had one but an incomplete one) -- every
    # cycle's "30323 more never-queried rows left", flat for 168+ consecutive cycles, is very
    # likely the exact same mechanism. Mirrors board-wide's fix: one cheap first pass to find
    # locally-shared fallback points, then exclude any no-parcel_id row imprecise_point() would
    # refuse anyway, so it never eats the --max-rows selection budget in the first place.
    from foreclosure_scraper.patch_identity import UnreachedRows, save_by_key_or_id
    routed = board_db.routes(docs_dir)
    # A lookup with no match leaves the row unstamped, so the same rows filled every batch
    # and the rest were never reached (VM1 2026-12-28: 2,980 rows loaded, 2 changed, 1,700
    # waiting). A row looked up twice with no answer now rests a week, then longer.
    unreached = UnreachedRows(REPO / "var" / "meck_gis_attrs_unreached.json",
                              limit=2, rest_hours=168)

    print("pass 1: finding Mecklenburg-shared fallback points (lat,lng only, cheap)...")
    point_counts: Counter = Counter()
    for rec in iter_board_rows(docs_dir / "listings.json.gz"):
        if (rec.get("county") or "").strip() != COUNTY:
            continue
        lat, lng = rec.get("latitude"), rec.get("longitude")
        try:
            point_counts[(round(float(lat), 5), round(float(lng), 5))] += 1
        except (TypeError, ValueError):
            continue
    shared_points = {p for p, c in point_counts.items() if c >= FALLBACK_POINT_MIN_ROWS}
    print(f"  {len(shared_points):,} points shared by >={FALLBACK_POINT_MIN_ROWS} rows")

    print(f"pass 2: streaming board for {COUNTY} rows (full raw, county-scoped)...")
    keyed: dict[str, Listing] = {}
    before: dict[str, dict] = {}
    never_queried_count = 0
    already_queried_skipped = 0
    structurally_unresolvable = 0
    saved_as: dict[str, tuple] = {}        # keyed's key -> (row id, stored key)
    rested = 0
    for lid, stored_key, rec in _county_rows(docs_dir):
        raw = rec.get("raw") if isinstance(rec.get("raw"), dict) else {}
        never_queried = not (raw.get("gis") or {}).get("queried")
        if args.max_rows and not never_queried:
            # Already queried by an earlier batch: nothing left for a capped catch-up run to
            # do with it (same rule as backfill_gis_attrs_boardwide.py). Loaded anyway, as
            # they were until 2026-12-21, all 47,206 county rows went through the enricher
            # on every pass, long after the last never-queried row was done.
            continue
        if args.max_rows and never_queried:
            if not rec.get("parcel_id") and imprecise_point(rec, shared_points):
                structurally_unresolvable += 1
                continue
            if lid is not None and unreached.resting(f"{lid}:{stored_key}"):
                rested += 1
                continue
            if never_queried_count >= args.max_rows:
                already_queried_skipped += 1
                continue
            never_queried_count += 1
        li = Listing.model_validate(rec)
        if lid is not None:
            key = f"{lid}:{stored_key}"       # one entry per row: a key may name several
            saved_as[key] = (lid, stored_key)
        else:
            try:
                key = li.dedupe_key()
            except Exception:  # noqa: BLE001
                continue
        keyed[key] = li
        # deepcopy: enrich_gis_attrs() mutates raw['gis'] IN PLACE when it already
        # exists (li.raw.setdefault("gis", {})["queried"] = True) rather than
        # replacing it. A shallow snapshot would hold the SAME dict object, so
        # it "sees" the mutation too and the diff below wrongly reports no
        # change -- found live 2026-10-23 (see backfill_gis_attrs_boardwide.py),
        # affecting any row whose raw['gis'] pre-existed from another source.
        before[key] = {**{f: getattr(li, f, None) for f in _TOP_FIELDS},
                       **{k: copy.deepcopy(li.raw.get(k)) if isinstance(li.raw, dict) else None
                          for k in _RAW_WATCH_KEYS}}

    print(f"{COUNTY} rows loaded this run: {len(keyed):,}"
          + (f" (capped at {args.max_rows} never-queried, {already_queried_skipped} "
             f"more never-queried rows left for a future batch, {structurally_unresolvable:,} "
             f"skipped -- fallback-point/geocode-imprecise with no parcel_id, enrich_gis_attrs() "
             f"would just skip them anyway)" if args.max_rows else ""))
    if args.max_rows and not args.dry_run:
        mark_idle(idle_marker, idle=not keyed)
    if args.max_rows and not keyed:
        print("no never-queried row left.")
        return 0
    print("running enrich_gis_attrs()...")

    async def run():
        return await enrich_gis_attrs(list(keyed.values()))

    stats = asyncio.run(run())
    print(f"enrich stats: {stats}")

    patches: dict[str, dict] = {}
    for key, li in keyed.items():
        after = {**{f: getattr(li, f, None) for f in _TOP_FIELDS},
                 **{k: li.raw.get(k) if isinstance(li.raw, dict) else None
                    for k in _RAW_WATCH_KEYS}}
        if after == before[key]:
            continue
        patch: dict = {}
        for f in _TOP_FIELDS:
            if after[f] != before[key][f]:
                patch[f] = after[f]
        raw_patch = {k: after[k] for k in _RAW_WATCH_KEYS if after[k] != before[key][k]}
        if raw_patch:
            patch["raw"] = raw_patch
        if patch:
            patches[key] = patch

    print(f"rows changed: {len(patches):,}" + (f" | resting, no answer twice: {rested:,}" if rested else ""))
    if args.max_rows and routed and not args.dry_run:
        for key, li in keyed.items():
            queried = bool(((li.raw or {}).get("gis") or {}).get("queried"))
            unreached.record(key, queried)
        unreached.save()
    legal_gained = sum(1 for p in patches.values()
                       if isinstance(p.get("raw", {}).get("gis_attrs_full"), dict)
                       and any(str(k).lower().startswith(("legal", "txt_legaldesc"))
                               for k in p["raw"]["gis_attrs_full"]))
    print(f"  of those, gained a gis_attrs_full with a legal-description-shaped key: {legal_gained:,}")
    if args.dry_run:
        print("DRY RUN -- nothing written.")
        for key, p in list(patches.items())[:3]:
            print("  ", key, {k: v for k, v in p.items() if k != "raw"},
                  "raw_keys_changed=", list(p.get("raw", {}).keys()))
        return 0
    if not patches:
        # The rows loaded were looked up and none changed (a lookup with no match leaves a
        # row unstamped, so the same rows would be looked up again on every pass: 2,908
        # per pass on VM1, 2026-12-22). Rest instead.
        # On a database board the unanswered rows rest one by one, so the next pass moves
        # on to the rows behind them; a file board has no row ids, so the whole lane rests.
        if args.max_rows and not routed:
            mark_idle(idle_marker, idle=True)
        print("nothing to patch.")
        return 0

    # Already scoped to just this write (confirmed by the 2026-11-11 investigation of the
    # backfill_mecklenburg_tax.py lock-contention incident -- this script was a victim of that
    # script's over-wide lock, not a cause of any contention of its own). Adding the try/except
    # BoardLockBusy this codebase's other 25+ board-writing scripts already have (e.g.
    # patch_vision_gemini.py, recompute_geo_imprecise_confidence.py), so a concurrent writer
    # still holding the lock past `wait` exits cleanly instead of an unhandled traceback.
    try:
        with board_lock(REPO, owner="backfill_mecklenburg_gis_attrs", wait=3600, poll=10):
            note = {"backfill_mecklenburg_gis_attrs": len(patches)}
            if routed:
                pstats = save_by_key_or_id(
                    [(*saved_as[k], p) for k, p in patches.items()], note, docs_dir)
            else:
                pstats = patch_existing_rows(patches, note, docs_dir=docs_dir)
    except BoardLockBusy as exc:
        print(f"{exc} -- refusing to write ({len(patches):,} patches from this "
              f"invocation's enrichment pass are lost; re-run to redo them and retry).")
        return 1
    print(f"saved: {pstats}")
    if args.max_rows and not pstats.get("applied") and not routed:
        # every patch was refused (rows that share a weak key): the next pass would redo it
        mark_idle(idle_marker, idle=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
