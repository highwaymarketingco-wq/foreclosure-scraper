#!/usr/bin/env python3
"""--county/--state-scoped runner for gis_fill.enrich_gis_fill() -- the 2026-12-14/15
bulk-import-backlog follow-up's atty_legal_description / atty_deed_ref piece for
Greenville/York/Lexington SC (Spartanburg deliberately excluded -- see below).

WHY THIS ONE, AND WHY NOT SPARTANBURG
    gis_fill.py reads each county's own free, open ArcGIS REST parcel layer (the SAME
    endpoints parcel_cache.PARCEL_LAYERS uses for Greenville/York -- already confirmed
    responsive and cached as of 2026-12-13) and writes raw['county_deed_ref']
    (book+page -- satisfies gap_matrix.py's deed_ref_present()) and raw['county_legal']
    (a short legal description -- satisfies legal_description_present()). It is a plain,
    batched (40 parcels/request), parcel-id-keyed HTTP GET against an open government
    REST endpoint: no login, no key, no CAPTCHA, no WAF challenge. Verified by reading
    gis_fill.py's own SC_FILL dict: Greenville, York and Lexington each have a real entry
    there (confirmed book/page/legal field names). Spartanburg has NO entry in SC_FILL --
    the module's own comments tie Spartanburg's deed/legal data (for THIS specific path)
    to a DIFFERENT mechanism entirely: qpublic_render._render with
    StealthyFetcher(solve_cloudflare=True), i.e. a Cloudflare-challenge bypass. That is a
    bot-detection bypass, which this session does not invoke under any circumstances --
    so Spartanburg is excluded from this script's scope on principle, the same way
    Greenwood was excluded from the gis_attrs round for its own (different) blocker.

NOT THE SAME TWO-PASS SHAPE AS gis_attrs/deed_chain
    Unlike those two, gis_fill.needs() has no lat/lng/shared-point dependency at all --
    it is purely parcel_id-keyed (needs() requires a usable parcel_id and nothing else
    board-wide). So there is no whole-board "pass 1"; this is a single streamed pass,
    filtered to --county/--state, in bounded batches, each batch run through the real
    async enrich_gis_fill() (budget_s set generously high per batch since a batch is
    already small -- the function's own budget is a safety net, not the primary control).

BOARD I/O: board_stream.iter_board_rows() (never load_board()), light
Listing.model_construct() carrying raw + the fields gis_fill/apply_one touch (parcel_id,
assessed_value, market_value, acreage, lot_size_sqft, street_address) plus the identity
fields dedupe_key() needs, patches keyed by dedupe_key() via patch_existing_rows(),
BOARD_PATCH_ALLOW_LARGE=1 / --allow-large gate (board_patch_size_state()).

    python scripts/backfill_sc_county_gis_fill.py --dry-run --county Greenville --state SC
    python scripts/backfill_sc_county_gis_fill.py --allow-large --county Greenville --state SC
"""
from __future__ import annotations

import argparse
import asyncio
import copy
import json
import os
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))

from foreclosure_scraper.board_stream import iter_board_rows  # noqa: E402
from foreclosure_scraper.gis_fill import enrich_gis_fill  # noqa: E402
from foreclosure_scraper.models import Listing  # noqa: E402
from foreclosure_scraper.web_artifact import (  # noqa: E402
    _APPEND_SIG_FIELDS, board_lock, board_patch_size_state, patch_existing_rows,
)

_BOARD_FILE = "listings.json"  # this Mac has no listings.json.gz

_LIGHT_FIELDS = _APPEND_SIG_FIELDS + ("raw", "parcel_id", "assessed_value", "market_value",
                                      "acreage", "lot_size_sqft", "street_address")
_TOP_FIELDS = ("assessed_value", "market_value", "acreage", "lot_size_sqft", "street_address")
_RAW_WATCH_KEYS = ("county_deed_ref", "county_legal", "gis_fill")


def _resume_file(state: str | None, county: str | None) -> Path:
    tag = re.sub(r"[^A-Za-z0-9]+", "_", f"{state or 'any'}_{county or 'any'}").strip("_").lower()
    return REPO / "logs" / f"sc_county_gis_fill_resume_{tag}.json"


def _load_resume_skip(path: Path) -> int:
    try:
        return max(0, int(json.loads(path.read_text())["skip_rows"]))
    except (OSError, ValueError, KeyError, TypeError):
        return 0


def _save_resume_skip(path: Path, n: int) -> None:
    from datetime import datetime, timezone
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(
            {"skip_rows": n, "updated_at": datetime.now(timezone.utc).isoformat()}))
    except OSError:
        pass


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--allow-large", action="store_true")
    ap.add_argument("--batch-size", type=int, default=10000)
    ap.add_argument("--state", default="SC")
    ap.add_argument("--county", required=True,
                    help="e.g. Greenville, York, Lexington -- NOT Spartanburg, see module docstring")
    ap.add_argument("--skip-rows", type=int, default=None)
    args = ap.parse_args()

    if args.county.strip().title() == "Spartanburg":
        print("REFUSING: Spartanburg's deed/legal fill in gis_fill.py routes through "
              "qpublic_render's Cloudflare-solve bypass, which this script will never invoke. "
              "See the module docstring.")
        return 1

    docs_dir = REPO / "docs"
    want_state = (args.state or "").strip().upper() or None
    want_county = (args.county or "").strip() or None
    resume_path = _resume_file(want_state, want_county)
    skip_rows = args.skip_rows if args.skip_rows is not None else _load_resume_skip(resume_path)
    if skip_rows:
        print(f"resuming: skipping {skip_rows:,} board rows already flushed by a prior run "
              f"({resume_path.name})")

    if not args.dry_run:
        size_state = board_patch_size_state(docs_dir)
        print(f"board_patch_size_state: {size_state}")
        if not size_state["ok"] and not args.allow_large:
            print(f"REFUSING: {size_state['reason']}. Re-run with --allow-large.")
            return 1
        if args.allow_large:
            os.environ["BOARD_PATCH_ALLOW_LARGE"] = "1"
    else:
        print(f"board_patch_size_state (informational, dry-run never calls patch_existing_rows): "
              f"{board_patch_size_state(docs_dir)}")

    total_rows = 0
    in_scope_rows = 0
    before_deed = before_legal = after_deed = after_legal = 0
    total_patched = 0
    gis_fill_stats_sum: dict = {}
    batch: list[tuple[str | None, Listing, dict]] = []

    def flush(batch: list[tuple[str | None, Listing, dict]]) -> None:
        nonlocal after_deed, after_legal, total_patched, gis_fill_stats_sum
        if not batch:
            return
        listings = [li for _, li, _ in batch]
        stats = asyncio.run(enrich_gis_fill(listings, budget_s=1800.0))
        for k, v in stats.items():
            if isinstance(v, (int, float)):
                gis_fill_stats_sum[k] = gis_fill_stats_sum.get(k, 0) + v
        patches: dict[str, dict] = {}
        for key, li, before in batch:
            if key is None:
                continue
            after = {f: getattr(li, f, None) for f in _TOP_FIELDS}
            after.update({k: li.raw.get(k) if isinstance(li.raw, dict) else None
                          for k in _RAW_WATCH_KEYS})
            if after.get("county_deed_ref"):
                after_deed += 1
            if after.get("county_legal"):
                after_legal += 1
            patch: dict = {}
            for f in _TOP_FIELDS:
                if after[f] != before[f]:
                    patch[f] = after[f]
            raw_patch = {k: after[k] for k in _RAW_WATCH_KEYS if after[k] != before[k]}
            if raw_patch:
                patch["raw"] = raw_patch
            if patch:
                patches[key] = patch
        if not patches or args.dry_run:
            return
        with board_lock(REPO, owner="sc_county_gis_fill_backfill", wait=3600, poll=10):
            pstats = patch_existing_rows(
                patches, {"backfill_sc_county_gis_fill_batch": len(patches)}, docs_dir=docs_dir)
        print(f"  patch_existing_rows: {pstats}")
        total_patched += pstats.get("applied", 0)

    print(f"streaming board, scoped to state={want_state} county={want_county}...")
    for rec in iter_board_rows(docs_dir / _BOARD_FILE):
        total_rows += 1
        if total_rows <= skip_rows:
            continue
        st = (rec.get("state") or "").strip().upper()
        co = (rec.get("county") or "").strip()
        if want_state and st != want_state:
            continue
        if want_county and co != want_county:
            continue
        in_scope_rows += 1
        raw = rec.get("raw") if isinstance(rec.get("raw"), dict) else {}
        before = {f: rec.get(f) for f in _TOP_FIELDS}
        before.update({k: raw.get(k) for k in _RAW_WATCH_KEYS})
        if before.get("county_deed_ref"):
            before_deed += 1
        if before.get("county_legal"):
            before_legal += 1
        li = Listing.model_construct(**{k: rec.get(k) for k in _LIGHT_FIELDS})
        li.raw = copy.deepcopy(li.raw) if isinstance(li.raw, dict) else {}
        try:
            key = li.dedupe_key()
        except Exception:  # noqa: BLE001
            key = None
        batch.append((key, li, before))
        if len(batch) >= args.batch_size:
            print(f"  batch at in-scope row {in_scope_rows:,} (board row {total_rows:,})...")
            flush(batch)
            batch = []
            if not args.dry_run:
                _save_resume_skip(resume_path, total_rows)
    flush(batch)
    if not args.dry_run:
        _save_resume_skip(resume_path, 0)

    print(f"\n=== RESULTS (state={want_state} county={want_county}) ===")
    print(f"board rows scanned: {total_rows:,}")
    print(f"in-scope rows: {in_scope_rows:,}")
    print(f"  county_deed_ref before: {before_deed:,} -> after: {after_deed:,} "
          f"(net {after_deed - before_deed:+,})")
    print(f"  county_legal before:    {before_legal:,} -> after: {after_legal:,} "
          f"(net {after_legal - before_legal:+,})")
    print(f"enrich_gis_fill cumulative stats: {gis_fill_stats_sum}")
    if args.dry_run:
        print("\nDRY RUN -- enrich_gis_fill() WAS called (real live ArcGIS queries against the "
              "open layer, same network cost as a real run) -- patch_existing_rows was NOT "
              "called. Nothing written.")
    else:
        print(f"\ntotal rows patched: {total_patched:,}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
