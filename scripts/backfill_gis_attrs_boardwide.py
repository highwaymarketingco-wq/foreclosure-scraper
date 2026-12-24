#!/usr/bin/env python3
"""BOARD-WIDE catch-up for enrichment_gis_attrs.py.

FOUND 2026-10-23: after landing scripts/backfill_mecklenburg_gis_attrs.py (confirmed
enrich_gis_attrs() had never run against a single Mecklenburg row), checked the WHOLE
board: of 472,777 rows, only 36 carry raw['gis']['queried'] -- the 36 my own Mecklenburg
batches just stamped tonight. This enricher (fills legal_description, assessed_value,
market_value, living_sqft, year_built, acreage, land_use, owner_name, all at once) has
essentially NEVER run against the historical board, for ANY county, despite being wired
into main.py's regular run() (line 1975-1977) and merge_today_sources.py. This is the
single biggest dormant-producer finding of the night.

TRIMMED RAW KEYS, board scale. Unlike backfill_mecklenburg_gis_attrs.py (which safely
loaded one county's full raw dicts -- ~39,861 rows, ~1.2GB), the full board is 472,777
rows; a full-raw-dict load at that scale is the SAME 14-16GB OOM class the shared
run_pending_signal_enrichers.py and the first backfill_incarceration.py attempt both
hit. Traced every raw sub-key enrich_gis_attrs() actually reads/writes (including its
_bag_binds()/tax_binding.row_ids()/block_binding.imprecise_point() dependencies):
  gis, gis_attrs, gis_attrs_full      -- this module's own read/write keys
  owner_name_as_of                    -- owner_freshness staleness stamp
  geo_imprecise, geocoded_by_name     -- block_binding.imprecise_point()'s fallback-point check
  parcel_id_nulled, parcel_id_alias   -- tax_binding.row_ids()'s id-collision guard
Not trimmed: tax_binding.row_ids()'s per-SOURCE alias long-id lookup (_ALIAS_LONG_IDS,
currently only lincoln_vacant) -- omitting it only makes _bag_binds() slightly MORE
lenient on that one source (the function's own designed fallback when ids are
unreadable: "not evidence either way" -> binds=True), never less safe.

PACING. parcel_cache hits are local/free; only rows needing a LIVE query are throttled
by http_client.py's global per-hostname delay (~1.15s/request, confirmed 2026-10-23).
Mecklenburg's ratio (71.5% cache hit, 28.5% live-query) suggests a full board-wide run
would need many hours just for the live-query tail -- --max-rows chunks this into
independently-patched batches, same as the Mecklenburg version.

    python scripts/backfill_gis_attrs_boardwide.py --dry-run --max-rows 3000
    BOARD_PATCH_ALLOW_LARGE=1 python scripts/backfill_gis_attrs_boardwide.py --allow-large --max-rows 3000
"""
from __future__ import annotations

import argparse
import asyncio
import copy
import os
import sys
from collections import Counter
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))

from foreclosure_scraper.block_binding import FALLBACK_POINT_MIN_ROWS, imprecise_point  # noqa: E402
from foreclosure_scraper.board_stream import iter_board_rows  # noqa: E402
from foreclosure_scraper.enrichment_gis_attrs import enrich_gis_attrs  # noqa: E402
from foreclosure_scraper.models import Listing  # noqa: E402
from foreclosure_scraper.patch_identity import (  # noqa: E402
    UnreachedRows, in_shard, load_key_file, machine_shard,
)
from foreclosure_scraper.web_artifact import (  # noqa: E402
    _APPEND_SIG_FIELDS, BoardLockBusy, board_lock, board_patch_size_state, patch_existing_rows,
)

_LIGHT_FIELDS = _APPEND_SIG_FIELDS + ("raw", "latitude", "longitude", "owner_name",
                                      "market_value", "tax_value", "living_sqft",
                                      "year_built", "acreage", "assessed_value",
                                      "land_use")
_TOP_FIELDS = ("assessed_value", "market_value", "tax_value", "living_sqft",
               "year_built", "acreage", "land_use", "owner_name", "street_address",
               # 2026-11-15: bedrooms/bathrooms were missing here even though
               # parcel_cache_join.apply_hit() sets li.bedrooms/li.bathrooms (real top-level
               # Listing scalars, models.py) whenever a cache hit carries them -- every prior
               # batch of this backfill computed real bedroom/bathroom fills in memory
               # (visible in enrich_gis_attrs's own "filled bedrooms"/"filled bathrooms"
               # cache_join stats) and then silently DROPPED them from the patch sent to
               # patch_existing_rows, because this tuple -- which both the before/after
               # snapshot AND the per-field patch loop key off -- never carried those two
               # names. (`stories` is NOT a bug of this kind: apply_hit() writes it into
               # raw['gis']['stories'], not a Listing attribute, and raw['gis'] is already
               # covered by _RAW_WATCH_KEYS below -- it was never dropped.) Live-confirmed on
               # Lexington SC (gap_matrix's biggest 'sourced-not-built' beds_baths gap): a dry
               # run of the Lexington-scoped sibling (backfill_lexington_gis_attrs.py) showed
               # cache_join="filled bedrooms": 25,609 while the resulting patch carried zero
               # bedroom changes, matching the published board's independent 0-of-31,402 fill
               # rate despite 10+ batches of this exact script having already "landed"
               # board-wide (see project_gis_attrs_boardwide_dormant_2026-10-23). Every county
               # this script has NOT yet reached (raw['gis']['queried'] still unset) gets
               # correct bedroom/bathroom fills from this fix with no other change needed.
               # NOT fixed by this alone: the ~10,691 rows the 10+ prior batches already
               # stamped raw['gis']['queried']=True while this bug was live -- the candidate-
               # selection loop above treats that stamp as "already done" and keeps skipping
               # them, so they need a dedicated one-time re-pass (ignore the queried stamp,
               # re-run enrich_gis_attrs, patch again) to pick up what this fix now lets
               # through; not attempted here.
               "bedrooms", "bathrooms")
_RAW_WATCH_KEYS = ("gis", "gis_attrs", "gis_attrs_full", "owner_name_as_of")
_NEEDED_RAW_KEYS = ("gis", "gis_attrs", "gis_attrs_full", "owner_name_as_of",
                    "geo_imprecise", "geocoded_by_name", "parcel_id_nulled",
                    "parcel_id_alias")


def takes_row(key: str, shard, done_elsewhere) -> bool:
    """True when this machine should query the row: it is in this machine's shard and no
    other machine has queried it already."""
    return in_shard(key, shard) and key not in done_elsewhere


def finished_rows(keyed: dict, not_saved=()) -> dict:
    """{key: finished} for the rows loaded this pass: queried, and not refused by the save."""
    out = {}
    for key, li in keyed.items():
        g = li.raw.get("gis") if isinstance(li.raw, dict) else None
        out[key] = bool(isinstance(g, dict) and g.get("queried")) and key not in not_saved
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--allow-large", action="store_true")
    ap.add_argument("--max-rows", type=int, default=0,
                    help="process at most this many never-queried rows this run "
                         "(0 = all); chunks a long run into safe, independently-"
                         "patched batches")
    ap.add_argument("--shard", default=None,
                    help="'i/n': work only the rows whose key hashes to i modulo n, so copies "
                         "of this lane on other machines (each with its own board) never look "
                         "up the same row. Default: $BOARD_SHARD, else the file var/board_shard.gis_attrs, "
                         "else every row. Applies to --max-rows runs.")
    ap.add_argument("--done-elsewhere", default=str(REPO / "var" / "gis_attrs_done_elsewhere.txt"),
                    help="file of dedupe keys, one per line, that another machine has already "
                         "queried; they are skipped here. Missing file = none.")
    ap.add_argument("--rest-hours", type=float, default=6.0,
                    help="after a capped pass that loaded no row, later runs exit at once "
                         "for this many hours (0 = never rest)")
    args = ap.parse_args()

    from foreclosure_scraper.patch_identity import mark_idle, resting
    idle_marker = REPO / "logs" / "backfill_gis_attrs_boardwide.idle"
    if (args.max_rows and not args.dry_run and args.rest_hours > 0
            and resting(idle_marker, args.rest_hours)):
        print(f"resting: the last pass loaded no row ({idle_marker.name})")
        return 0

    shard = machine_shard(REPO, args.shard, lane="gis_attrs")
    done_elsewhere = load_key_file(args.done_elsewhere)
    # Rows loaded three passes running without ending up stamped rest for a day, so a host
    # that errors for this machine cannot keep the lane on the same rows (VM3, 2026-12-21:
    # 2,921 rows loaded per pass, 114 stamped, the other 2,800 loaded again the next pass).
    unreached = UnreachedRows(REPO / "var" / "gis_attrs_unreached.json")
    print(f"shard: {'%d/%d' % shard if shard else 'none (every row)'}; "
          f"rows another machine already queried: {len(done_elsewhere):,}")

    docs_dir = REPO / "docs"
    if not args.dry_run:
        size_state = board_patch_size_state(docs_dir)
        if not size_state["ok"] and not args.allow_large:
            print(f"REFUSING: {size_state['reason']}. Re-run with --allow-large.")
            return 1
        if args.allow_large:
            os.environ["BOARD_PATCH_ALLOW_LARGE"] = "1"

    print("pass 1: finding globally-shared fallback points (lat,lng only, cheap)...")
    point_counts: Counter = Counter()
    for rec in iter_board_rows(docs_dir / "listings.json.gz"):
        lat, lng = rec.get("latitude"), rec.get("longitude")
        try:
            point_counts[(round(float(lat), 5), round(float(lng), 5))] += 1
        except (TypeError, ValueError):
            continue
    shared_points = {p for p, c in point_counts.items() if c >= FALLBACK_POINT_MIN_ROWS}
    print(f"  {len(shared_points):,} points shared by >={FALLBACK_POINT_MIN_ROWS} rows "
          f"(same threshold enrich_gis_attrs() itself uses -- a row with no parcel_id "
          f"AT one of these is a fallback/county-seat centroid, not its own location, "
          f"and the function always refuses to live-query it; computed GLOBALLY here "
          f"so a --max-rows batch can skip these ahead of time instead of burning a "
          f"whole batch's cap loading rows the function will just skip anyway)")

    print("pass 2: streaming board (trimmed raw, all counties)...")
    keyed: dict[str, Listing] = {}
    before: dict[str, dict] = {}
    never_queried_count = 0
    already_queried_skipped = 0
    structurally_unresolvable = 0
    other_machine = 0
    resting_rows = 0
    for rec in iter_board_rows(docs_dir / "listings.json.gz"):
        full_raw = rec.get("raw") if isinstance(rec.get("raw"), dict) else {}
        never_queried = not (full_raw.get("gis") or {}).get("queried")
        if args.max_rows:
            if not never_queried:
                # Already processed by an earlier batch -- nothing left for this
                # function to do here (idempotent skip inside enrich_gis_attrs
                # confirms this; found live 2026-10-23 that omitting this check
                # let already-done rows ride along "for free" each batch,
                # wasting load time without being capped).
                continue
            if not (rec.get("parcel_id") or (rec.get("latitude") and rec.get("longitude"))):
                # enrich_gis_attrs() needs a parcel_id OR lat/lng to do ANYTHING
                # (parcel_cache lookup requires parcel_id; both live-query paths
                # require one or the other) -- a row with neither never reaches
                # the 'queried' stamp and will keep re-appearing as a candidate
                # forever. Found live 2026-10-23: 63,115 of 471,672 never-queried
                # rows are like this (liensnc/nc_ecourts/tax-list filing sources
                # with no property-record geocode) -- batches 4-5 landed on a
                # long contiguous run of them in file order and cratered to
                # near-zero yield. Excluded from the candidate pool entirely
                # rather than just deprioritized, since this function can never
                # act on them.
                structurally_unresolvable += 1
                continue
            if not rec.get("parcel_id") and imprecise_point(rec, shared_points):
                # No parcel_id and block_binding.imprecise_point() says this row's coordinate
                # isn't its own location -- enrich_gis_attrs() always refuses to live-query it
                # (-> skipped_fallback_point, never reaches the 'queried' stamp). Found live
                # 2026-10-23: batches 4-6 kept landing on a 100K+-row cluster of exactly this
                # shape (environmental/registry/filing sources sharing a county centroid).
                #
                # FIXED 2026-11-23 (found live, board-wide frozen at "356661 more left" for 43
                # hours/112 cycles straight): this used to replicate only ONE of imprecise_point()'s
                # three conditions -- `pt in shared_points`, a crude global recount at
                # FALLBACK_POINT_MIN_ROWS -- missing imprecise_point_flag(raw) (an explicit
                # per-row flag set at geocode time) and is_county_seat_point() (a curated list,
                # not a live recount). A row caught by either of those TWO slipped past this
                # pre-filter, got selected into the batch anyway, then got silently skipped
                # inside enrich_gis_attrs() by the SAME imprecise_point() call this now calls
                # directly -- re-selected forever, crowding out rows that could make real
                # progress. Confirmed this is the dominant cause of the board-wide freeze: the
                # same ~299-row dead-weight slice recurred every single cycle regardless of
                # max_rows. Calling the identical function used internally, instead of
                # re-deriving a narrower approximation of it, is what keeps the two in sync.
                structurally_unresolvable += 1
                continue
        li = Listing.model_construct(**{k: rec.get(k) for k in _LIGHT_FIELDS})
        li.raw = {k: full_raw[k] for k in _NEEDED_RAW_KEYS if k in full_raw}
        try:
            key = li.dedupe_key()
        except Exception:  # noqa: BLE001
            continue
        if args.max_rows:
            if not takes_row(key, shard, done_elsewhere):
                # Another machine's copy of this lane owns this row, or has already queried
                # it. Left out before the cap, so the batch fills with this machine's rows.
                other_machine += 1
                continue
            if unreached.resting(key):
                resting_rows += 1
                continue
            if never_queried_count >= args.max_rows:
                already_queried_skipped += 1
                continue
            never_queried_count += 1
        keyed[key] = li
        # deepcopy the raw-dict values: enrich_gis_attrs() MUTATES raw['gis'] in
        # place (li.raw.setdefault("gis", {})["queried"] = True) when it already
        # exists, rather than replacing it -- a shallow snapshot would hold the
        # SAME dict object, so it would "see" the mutation too and the diff below
        # would wrongly report no change. Found live 2026-10-23: 224,446 of
        # 472,777 rows already carry a raw['gis'] dict from another source, and
        # every one of them was silently falling through this exact trap --
        # their 'queried' stamp (and any gis.owner/mailing fill) never reached
        # the patch, so they looked "never queried" again on the next batch.
        before[key] = {**{f: getattr(li, f, None) for f in _TOP_FIELDS},
                       **{k: copy.deepcopy(li.raw.get(k)) for k in _RAW_WATCH_KEYS}}

    print(f"rows loaded this run: {len(keyed):,}"
          + (f" (capped at {args.max_rows} resolvable never-queried, {already_queried_skipped} "
             f"more left for a future batch, {structurally_unresolvable:,} skipped -- no "
             f"parcel_id and no lat/lng, this function can never act on them; "
             f"{other_machine:,} left to another machine; {resting_rows:,} resting after "
             f"three passes that could not finish them)"
             if args.max_rows else ""))

    if args.max_rows and not args.dry_run:
        mark_idle(idle_marker, idle=not keyed)
        if not keyed:
            print("no row to load: resting.")
            return 0

    async def run():
        return await enrich_gis_attrs(list(keyed.values()))

    stats = asyncio.run(run())
    print(f"enrich stats: {stats}")

    def note_unreached(not_saved=()) -> None:
        """A row is finished when it was queried AND its result reached the board. A key
        several rows hold is refused by the save (unsafe_identity_skipped); counting such a
        row as finished loaded it again every pass (VM1 and VM3, 2026-12-24: the same ~60
        rows "changed", 0 applied, about 150 passes running)."""
        if not args.max_rows or args.dry_run:
            return
        for key, fin in finished_rows(keyed, not_saved).items():
            unreached.record(key, finished=fin)
        unreached.save()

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

    print(f"rows changed: {len(patches):,}")
    legal_gained = sum(1 for p in patches.values()
                       if isinstance(p.get("raw", {}).get("gis_attrs_full"), dict)
                       and any(str(k).lower().startswith(("legal", "txt_legaldesc"))
                               for k in p["raw"]["gis_attrs_full"]))
    print(f"  of those, gained a gis_attrs_full with a legal-description-shaped key: {legal_gained:,}")
    if args.dry_run:
        print("DRY RUN -- nothing written.")
        for key, p in list(patches.items())[:5]:
            print("  ", key, {k: v for k, v in p.items() if k != "raw"},
                  "raw_keys_changed=", list(p.get("raw", {}).keys()))
        return 0
    if not patches:
        print("nothing to patch.")
        note_unreached()
        return 0

    # Already scoped to just this write (confirmed by the 2026-11-11 investigation of the
    # backfill_mecklenburg_tax.py lock-contention incident -- this script was a victim of that
    # script's over-wide lock, not a cause of any contention of its own). Adding the try/except
    # BoardLockBusy this codebase's other 25+ board-writing scripts already have (e.g.
    # patch_vision_gemini.py, recompute_geo_imprecise_confidence.py), so a concurrent writer
    # still holding the lock past `wait` exits cleanly instead of an unhandled traceback.
    try:
        with board_lock(REPO, owner="backfill_gis_attrs_boardwide", wait=3600, poll=10):
            pstats = patch_existing_rows(
                patches, {"backfill_gis_attrs_boardwide": len(patches)}, docs_dir=docs_dir)
    except BoardLockBusy as exc:
        print(f"{exc} -- refusing to write ({len(patches):,} patches from this "
              f"invocation's enrichment pass are lost; re-run to redo them and retry).")
        return 1
    print(f"patch_existing_rows: {pstats}")
    refused = set(pstats.get("unsafe_identity_skipped") or [])
    note_unreached(not_saved={k for k in patches if k in refused})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
