#!/usr/bin/env python3
"""Bedrooms and bathrooms from county assessor cards, for the counties whose card is a plain
public page (no login, no browser, no challenge of any kind).

WHY (2026-12-22). The card readers in src/foreclosure_scraper/assessor_cards/ only run inside
the full pipeline, which has not finished a run since October, so rows added since have no
bedroom or bathroom count even where the county publishes one. This is the standing lane: it
calls the SAME readers, unchanged, one parcel at a time.

COUNTIES. Only the six readers that return bedrooms over plain HTTP: Alamance, Cleveland,
Gaston, Lincoln, Rutherford (NC) and Florence (SC). The readers that drive a browser or have
to get past a Cloudflare / Turnstile check (Buncombe, Cherokee, York, the qPublic counties) are
NOT in the list and cannot be added from the command line. FORECLOSURE_NO_CF_SOLVE=1 is set
here as a second guard.

HOW IT RUNS
  * Streams the board once (bounded memory): keeps only the rows it will look up this run.
  * A row is a target when it is in one of the counties, has a parcel id, is not land or
    commercial, lacks bedrooms or bathrooms, and has no recent raw['assessor_card_check'].
  * One request chain at a time, at least --interval seconds apart, counties taken in turn so
    no one site gets the whole run.
  * Every looked-up row gets raw['assessor_card_check'] = {checked_at, found, beds_baths}: a
    row whose card has no bedroom count is not looked up again for 180 days, a row whose
    lookup failed or found no card for 30 days.
  * Saves in batches with patch_existing_rows(); the board lock is held only around each
    save. Rows whose save would be refused (a weak key shared with another row) are left out
    before any lookup.
  * After a run that found no target it writes logs/backfill_assessor_card_beds.idle and later
    runs exit at once for --rest-hours.

    python scripts/backfill_assessor_card_beds.py --sample 200      # look up 200, write nothing
    python scripts/backfill_assessor_card_beds.py --max-rows 800 --allow-large
"""
from __future__ import annotations

import argparse
import asyncio
import importlib
import os
import sys
import time
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

os.environ["FORECLOSURE_NO_CF_SOLVE"] = "1"

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))

from foreclosure_scraper.board_stream import iter_board_rows  # noqa: E402
from foreclosure_scraper.models import Listing  # noqa: E402
from foreclosure_scraper.patch_identity import (  # noqa: E402
    _APPEND_SIG_FIELDS, mark_idle, resting, unpatchable_keys,
)
from foreclosure_scraper.web_artifact import (  # noqa: E402
    BoardLockBusy, board_lock, board_patch_size_state, patch_existing_rows,
)

#: (state, county) -> reader module. Plain-HTTP readers that return bedrooms, nothing else.
READERS = {
    ("NC", "Alamance"): "alamance_nc",
    ("NC", "Cleveland"): "cleveland_nc",
    ("NC", "Gaston"): "gaston_nc",
    ("NC", "Lincoln"): "lincoln_nc",
    ("NC", "Rutherford"): "rutherford_nc",
    ("SC", "Florence"): "florence_sc",
}
CHECK_KEY = "assessor_card_check"
RECHECK_DAYS_ANSWERED = 180      # the card was read and has no bedroom / bathroom count
RECHECK_DAYS_MISSED = 30         # no card found, or the lookup failed
_NOT_BUILT = ("land", "commercial")


def county_key(rec: dict) -> tuple[str, str]:
    return (str(rec.get("state") or "").strip().upper(),
            str(rec.get("county") or "").replace(" County", "").strip().title())


def _age_days(stamp, now: datetime) -> float | None:
    try:
        at = datetime.fromisoformat(str((stamp or {}).get("checked_at")).replace("Z", "+00:00"))
    except ValueError:
        return None
    if at.tzinfo is None:
        at = at.replace(tzinfo=timezone.utc)
    return (now - at).total_seconds() / 86400


def is_target(rec: dict, now: datetime, counties=READERS) -> bool:
    if county_key(rec) not in counties:
        return False
    if not str(rec.get("parcel_id") or "").strip():
        return False
    raw = rec.get("raw") if isinstance(rec.get("raw"), dict) else {}
    if rec.get("property_kind") in _NOT_BUILT or raw.get("vacant_lot"):
        return False
    if rec.get("bedrooms") and rec.get("bathrooms"):
        return False
    stamp = raw.get(CHECK_KEY)
    if isinstance(stamp, dict):
        age = _age_days(stamp, now)
        limit = RECHECK_DAYS_ANSWERED if stamp.get("found") else RECHECK_DAYS_MISSED
        if age is not None and age < limit:
            return False
    return True


def select(rows, now: datetime, max_rows: int, counties=READERS) -> tuple[dict, Counter]:
    """{dedupe key: Listing} for this run, counties in turn, and why rows were left out."""
    why: Counter = Counter()
    counts: Counter = Counter()
    by_county: dict[tuple, list] = defaultdict(list)
    for rec in rows:
        if not isinstance(rec, dict):
            continue
        try:        # keys are counted over every row (the save counts matches board-wide); light build
            key = Listing.model_construct(**{k: rec.get(k) for k in _APPEND_SIG_FIELDS}).dedupe_key()
        except Exception:  # noqa: BLE001 - a row that cannot be keyed cannot be patched
            if county_key(rec) in counties:
                why["could not be keyed"] += 1
            continue
        counts[key] += 1
        if not is_target(rec, now, counties):
            continue
        try:
            li = Listing.model_validate(rec)
        except Exception:  # noqa: BLE001
            why["could not be read"] += 1
            continue
        why["targets"] += 1
        by_county[county_key(rec)].append((key, li))
    bad = unpatchable_keys(counts)
    out: dict = {}
    queues = {k: [x for x in v if x[0] not in bad] for k, v in by_county.items()}
    why["left out: key shared with another row"] = sum(len(v) for v in by_county.values()) - sum(
        len(v) for v in queues.values())
    while len(out) < max_rows and any(queues.values()):
        for k in sorted(queues):
            if queues[k] and len(out) < max_rows:
                key, li = queues[k].pop(0)
                out.setdefault(key, li)
    why["left for a later run"] = sum(len(v) for v in queues.values())
    return out, why


def patch_for(li: Listing, res, now: datetime) -> dict:
    """The patch for one looked-up row. Only fills what the row lacks; never overwrites."""
    patch: dict = {}
    got_bb = False
    if res is not None:
        if res.bedrooms and not li.bedrooms:
            patch["bedrooms"] = res.bedrooms
        if res.bathrooms and not li.bathrooms:
            patch["bathrooms"] = res.bathrooms
        if res.year_built and not li.year_built:
            patch["year_built"] = res.year_built
        if res.living_sqft and li.living_sqft is None:
            patch["living_sqft"] = res.living_sqft
        got_bb = bool((li.bedrooms or patch.get("bedrooms")) and (li.bathrooms or patch.get("bathrooms")))
    patch["raw"] = {CHECK_KEY: {"checked_at": now.replace(microsecond=0).isoformat(),
                                "found": res is not None, "beds_baths": got_bb,
                                "source_url": getattr(res, "source_url", None)}}
    return patch


def _fetchers(counties) -> dict:
    out = {}
    for k, name in counties.items():
        out[k] = importlib.import_module(f"foreclosure_scraper.assessor_cards.{name}").fetch
    return out


async def look_up(targets: dict, interval: float, fetchers: dict, on_batch, batch: int) -> Counter:
    stats: Counter = Counter()
    pending: dict = {}
    last = 0.0
    for key, li in targets.items():
        wait = interval - (time.monotonic() - last)
        if wait > 0:
            await asyncio.sleep(wait)
        last = time.monotonic()
        ck = (li.state, (li.county or "").replace(" County", "").strip().title())
        try:
            res = await asyncio.wait_for(fetchers[ck](li), timeout=90)
        except Exception:  # noqa: BLE001 - one parcel's failure is a miss, not a crash
            res = None
            stats["lookup errors"] += 1
        now = datetime.now(timezone.utc)
        p = patch_for(li, res, now)
        stats["looked up"] += 1
        stats[f"{ck[1]}: looked up"] += 1
        if res is not None:
            stats["card found"] += 1
            stats[f"{ck[1]}: card found"] += 1
        if p["raw"][CHECK_KEY]["beds_baths"]:
            stats["bedrooms and bathrooms now present"] += 1
            stats[f"{ck[1]}: bedrooms and bathrooms"] += 1
        pending[key] = p
        if len(pending) >= batch:
            on_batch(pending)
            pending = {}
    if pending:
        on_batch(pending)
    return stats


def main(argv=None) -> int:
    sys.stdout.reconfigure(line_buffering=True)      # progress visible in a redirected log
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--max-rows", type=int, default=800, help="rows looked up this run")
    ap.add_argument("--sample", type=int, default=0, help="look up this many rows and write nothing")
    ap.add_argument("--counties", default="", help="comma list out of: " + ", ".join(c for _s, c in READERS))
    ap.add_argument("--interval", type=float, default=1.5, help="seconds between lookups")
    ap.add_argument("--batch", type=int, default=100, help="rows per save")
    ap.add_argument("--rest-hours", type=float, default=12.0)
    ap.add_argument("--allow-large", action="store_true")
    args = ap.parse_args(argv)

    counties = dict(READERS)
    if args.counties:
        want = {c.strip().title() for c in args.counties.split(",") if c.strip()}
        unknown = want - {c for _s, c in READERS}
        if unknown:
            print(f"not a plain-HTTP bedroom reader county: {sorted(unknown)}")
            return 2
        counties = {k: v for k, v in READERS.items() if k[1] in want}

    marker = REPO / "logs" / "backfill_assessor_card_beds.idle"
    if not args.sample and args.rest_hours > 0 and resting(marker, args.rest_hours):
        print(f"resting: the last run found no row to look up ({marker.name})")
        return 0
    docs = REPO / "docs"
    if not args.sample:
        size = board_patch_size_state(docs)
        if not size["ok"] and not args.allow_large:
            print(f"REFUSING: {size['reason']}. Re-run with --allow-large.")
            return 1
        if args.allow_large:
            os.environ["BOARD_PATCH_ALLOW_LARGE"] = "1"

    now = datetime.now(timezone.utc)
    targets, why = select(iter_board_rows(docs / "listings.json.gz"), now, args.sample or args.max_rows, counties)
    print(f"selection: {dict(why)}; this run: {len(targets):,}")
    if not args.sample:
        mark_idle(marker, idle=not targets)
    if not targets:
        return 0

    totals: Counter = Counter()

    def save(patches: dict) -> None:
        if args.sample:
            return
        try:
            with board_lock(REPO, owner="backfill_assessor_card_beds", wait=1800, poll=10):
                r = patch_existing_rows(patches, {"backfill_assessor_card_beds": len(patches)}, docs_dir=docs)
        except BoardLockBusy as exc:
            print(f"  save skipped, lock busy ({exc}); these {len(patches)} rows are looked up again next run")
            totals["rows not saved (lock busy)"] += len(patches)
            return
        totals["rows saved"] += r.get("applied", 0)
        print(f"  saved {r.get('applied', 0)} of {len(patches)}")

    stats = asyncio.run(look_up(targets, args.interval, _fetchers(counties), save, args.batch))
    n = stats["looked up"] or 1
    print(f"result: {dict(stats)} | {dict(totals)} | hit rate {100 * stats['bedrooms and bathrooms now present'] / n:.1f}% "
          f"({'SAMPLE, nothing written' if args.sample else 'written'})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
