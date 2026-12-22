#!/usr/bin/env python3
"""Add the record's county (and middle name, birth year, age) to the prison matches already
stored on the board, by asking the two state sites again for each stored name.

WHY. Owner decision 2026-12-22: a prison or jail name match scores only when the record's
county (county of conviction for NC DAC, the offense county for SC DOC) is the property's
county or the county of the owner's mailing address. Stored matches kept the name only, so
until this has run every one of them is held and scores nothing
(signal_freshness.incarceration_held_reason). Federal (BOP) matches are not asked: that
source returns no county.

WHAT IT DOES. For every distinct (state, stored matched name) whose block has no
county_checked_at: the same lookup the enricher runs (enrichment_incarceration._dac_lookup /
_scdc_lookup), which now also reads the offender page or detail PDF. Still exactly one
match: the new fields are merged into every row carrying that name's block, by row id.
No longer exactly one match, or no answer: the row is left as it is (still held) and counted.
One request at a time, INCARCERATION_BACKFILL_DELAY seconds apart (default 1.0), stops on a
block or after 8 failures in a row for a state. Re-running skips what is already done.

  scripts/incarceration_county_backfill.py                 # dry run: counts only, 20 names asked
  scripts/incarceration_county_backfill.py --apply [--max-names N] [--state NC|SC]
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))

import httpx  # noqa: E402

from foreclosure_scraper import board_db  # noqa: E402
from foreclosure_scraper import enrichment_incarceration as inc  # noqa: E402
from foreclosure_scraper.signal_freshness import incarceration_held_reason  # noqa: E402
from foreclosure_scraper.web_artifact import board_lock, patch_rows_by_id  # noqa: E402

UNDO_DIR = REPO / "data" / "undo"
NEW_FIELDS = ("county", "counties", "middle_name", "birth_year", "age", "inmate_status", "county_checked_at")
SOURCES = {inc.DAC_SOURCE: "NC", inc.SCDC_SOURCE: "SC"}


def stored(conn):
    """{(state, matched name): [(id, key, block, property county, property state, mailing)]} for
    blocks with no county_checked_at."""
    out = defaultdict(list)
    done = 0
    for lid, key, co, st, blk, om in conn.execute(
            "SELECT id, dedupe_key, county, state, json_extract(doc,'$.raw.incarceration'),"
            " json_extract(doc,'$.raw.owner_mailing') FROM listings"
            " WHERE json_extract(doc,'$.raw.incarceration.source') IN (?, ?)", tuple(SOURCES)):
        b = json.loads(blk)
        if b.get("county_checked_at"):
            done += 1
            continue
        name = str(b.get("matched_name") or "").strip().upper()
        if " " not in name:
            continue
        try:
            om = json.loads(om) if om else None
        except (TypeError, ValueError):
            pass
        out[(SOURCES[b["source"]], name)].append((lid, key, b, co, st, om))
    return out, done


async def main_async(args) -> int:
    conn = board_db.connect()
    todo, done = stored(conn)
    if args.state:
        todo = {k: v for k, v in todo.items() if k[0] == args.state}
    names = sorted(todo, key=lambda k: (k[1], k[0]))          # alphabetical: the two states interleave
    c = Counter({"rows already carrying a checked county": done,
                 "names to ask": len(names), "rows waiting on them": sum(len(v) for v in todo.values())})
    limit = args.max_names or (len(names) if args.apply else 20)
    delay = float(os.environ.get("INCARCERATION_BACKFILL_DELAY", "1.0"))
    strikes, tripped = Counter(), set()
    undo_path = UNDO_DIR / f"incarceration_county_backfill_{time.strftime('%Y%m%dT%H%M%S')}.jsonl"
    patches, undo = {}, []

    def flush():
        if not (args.apply and patches):
            patches.clear(), undo.clear()
            return
        UNDO_DIR.mkdir(parents=True, exist_ok=True)
        with open(undo_path, "a") as fh:
            for u in undo:
                fh.write(json.dumps(u, default=str) + "\n")
        with board_lock(REPO, owner="incarceration_county_backfill", wait=1800, poll=10):
            res = patch_rows_by_id(dict(patches), {"incarceration_county_backfill": f"{len(patches)} ids"},
                                   docs_dir=REPO / "docs")
        c["rows written"] += int(res.get("applied") or 0)
        c["rows not written (stale or missing id)"] += int(res.get("stale") or 0) + int(res.get("not_found") or 0)
        patches.clear(), undo.clear()

    async with httpx.AsyncClient(timeout=httpx.Timeout(45.0), follow_redirects=True,
                                 verify=inc._ssl_context()) as http:
        for state, name in names[:limit]:
            if state in tripped:
                c[f"{state}: not asked, the site stopped answering this run"] += 1
                continue
            first, last = name.split(" ", 1)
            res = await (inc._scdc_lookup if state == "SC" else inc._dac_lookup)(http, last, first)
            c["names asked"] += 1
            await asyncio.sleep(delay)
            if res.blocked:
                tripped.add(state)
                print(f"{state}: blocked or challenged; no more {state} requests this run.", flush=True)
                continue
            if not res.answered:
                strikes[state] += 1
                c[f"{state}: no answer"] += 1
                if strikes[state] >= 8:
                    tripped.add(state)
                continue
            strikes[state] = 0
            if not res.match:
                c[f"{state}: no longer exactly one match (left held)"] += 1
                continue
            new = {k: res.match[k] for k in NEW_FIELDS if k in res.match}
            if not new.get("county"):
                c[f"{state}: matched, but the record page gave no county (left held)"] += 1
                if not new:
                    continue
            else:
                c[f"{state}: county read"] += 1
            for lid, key, blk, co, st, om in todo[(state, name)]:
                merged = {**blk, **new}
                patches[lid] = {"_expect_key": key, "raw": {"incarceration": merged}}
                undo.append({"id": lid, "key": key, "raw": {"incarceration": blk}})
                if new.get("county"):
                    why = incarceration_held_reason(merged, None, co, st, om)
                    c["rows: county is the property's or the owner's (will score)" if why is None
                      else "rows: another county (stay held)"] += 1
            if len(patches) >= 200:
                flush()
            if c["names asked"] % 500 == 0:
                print(f"  {c['names asked']:,} names asked, {c['rows written']:,} rows written", flush=True)
    flush()
    print(f"{'APPLIED' if args.apply else 'DRY RUN: nothing written'}. Asked {min(limit, len(names)):,} of {len(names):,} names.")
    for k in sorted(c):
        print(f"  {k}: {c[k]:,}")
    if args.apply and c["rows written"]:
        print(f"undo file: {undo_path}")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--max-names", type=int, default=0)
    ap.add_argument("--state", choices=("NC", "SC"))
    return asyncio.run(main_async(ap.parse_args(argv)))


if __name__ == "__main__":
    raise SystemExit(main())
