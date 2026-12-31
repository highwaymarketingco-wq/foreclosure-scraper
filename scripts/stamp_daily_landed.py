#!/usr/bin/env python3
"""Mark rows the daily API refresh already added, so scripts/enrich_landed.py picks them up.

    BOARD_DB=/path/board.db python scripts/stamp_daily_landed.py                    dry run
    BOARD_DB=/path/board.db python scripts/stamp_daily_landed.py --retype --apply
    BOARD_DB=/path/board.db python scripts/stamp_daily_landed.py --undo F [--apply]

Stamps raw.landed_by on rows of the daily refresh's sources first seen since --since that carry
neither that mark nor an enrichment record. Not stamped: court-index rows, and a row whose listing
link is already on an earlier row (a second copy). --retype also sets listing_type "distressed" on
rows typed from listing wording that is history, not an event: "estate sale" (was lis_pendens) and
"acquired through a tax sale" (was tax_sale).
"""
from __future__ import annotations

import argparse
import contextlib
import json
import re
import sqlite3
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))

from foreclosure_scraper import board_db  # noqa: E402

SOURCES = ("national.fannie_homepath", "national.foreclosure_dot_com", "national.freddie_homesteps",
           "national.homeharvest", "national.distressed", "national.irs_treasury",
           "national.realtor_foreclosures", "national.tranzon", "national.williams",
           "reo.treasury_seized", "reo.usda_rd", "reo.vrm_va_reo")
MARK = "scripts/daily_api_refresh.py"
PAST_TAX_SALE = re.compile(r"(acquired|purchased|bought)[^.]{0,60}\b(through|from|at)\s+(a\s+)?tax\s+sale", re.I)


def history_wording(rec: dict) -> bool:
    """The row's event type comes only from wording that reports no pending event."""
    block = (rec.get("raw") or {}).get("distressed")
    words = set((block.get("matched_keywords") if isinstance(block, dict) else None) or [])
    kind = rec.get("listing_type")
    if kind == "lis_pendens":
        return "estate sale" in words and not words & {"pre-foreclosure", "tax sale", "tax deed"}
    if kind == "tax_sale":
        return bool(PAST_TAX_SALE.search(str(rec.get("description") or "")))
    return False


def plan(ro, since: str, retype: bool, counts: Counter) -> list[dict]:
    out, seen = [], {}
    q = ("select id,dedupe_key,source,doc from listings where source in (%s) order by id"
         % ",".join("?" * len(SOURCES)))
    for lid, key, source, doc in ro.execute(q, SOURCES):
        d = json.loads(doc)
        url = str(d.get("source_url") or "").strip()
        first = seen.setdefault((source, url), lid) if url else lid
        raw = d.get("raw") or {}
        if str(d.get("first_seen") or "")[:10] < since or raw.get("landed_enrich"):
            continue
        entry = {"id": lid, "key": key, "old": {}, "new": {}}
        if first != lid:
            counts["not stamped: second copy of an earlier row's listing"] += 1
        elif not raw.get("landed_by"):
            entry["old"]["landed_by"], entry["new"]["landed_by"] = None, MARK
            counts["stamp"] += 1
        if retype and source == "national.distressed" and history_wording(d):
            entry["old"]["listing_type"] = d["listing_type"]
            entry["new"]["listing_type"] = "distressed"
            counts["retype " + d["listing_type"] + " -> distressed"] += 1
        if entry["new"]:
            out.append(entry)
    return out


def to_patch(key: str, values: dict) -> dict:
    patch: dict = {"_expect_key": key}
    if "listing_type" in values:
        patch["listing_type"] = values["listing_type"]
    if "landed_by" in values:
        v = values["landed_by"]
        patch["raw"] = {"landed_by": board_db.DELETE_RAW_FIELD if v is None else v}
    return patch


def current(ro, lid: int):
    got = ro.execute("select dedupe_key,doc from listings where id=?", (lid,)).fetchone()
    if not got:
        return None, {}
    d = json.loads(got[1])
    return got[0], {"listing_type": d.get("listing_type"), "landed_by": (d.get("raw") or {}).get("landed_by")}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--since", default="2026-12-29")
    ap.add_argument("--retype", action="store_true")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--undo", default="")
    a = ap.parse_args(argv)
    db = board_db.db_path()
    if not db or not Path(db).exists():
        print("REFUSED: set BOARD_DB to the board database")
        return 2
    root = Path(db).resolve().parent
    docs = str(root / "docs")
    if a.apply and not board_db.routes(docs):
        print("REFUSED: docs/ beside BOARD_DB is not routed to it")
        return 2
    from foreclosure_scraper.web_artifact import board_lock, patch_rows_by_id
    lock = board_lock(root, owner="stamp_daily_landed", exclusive=True) if a.apply else contextlib.nullcontext()
    counts: Counter = Counter()
    with lock:
        ro = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=60)
        if a.undo:
            patches = {}
            for line in open(a.undo):
                e = json.loads(line)
                key, now = current(ro, e["id"])
                back = {k: v for k, v in e["old"].items() if now.get(k) == e["new"][k]}
                if key != e["key"] or not back:
                    counts["left: row changed since the apply"] += 1
                    continue
                patches[e["id"]] = to_patch(key, back)
        else:
            entries = plan(ro, a.since, a.retype, counts)
            patches = {e["id"]: to_patch(e["key"], e["new"]) for e in entries}
        counts["rows to write"] = len(patches)
        if a.apply and patches:
            if not a.undo:
                undo = root / "data" / "undo" / f"stamp_daily_landed_{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}.jsonl"
                undo.parent.mkdir(parents=True, exist_ok=True)
                undo.write_text("".join(json.dumps(e) + "\n" for e in entries))
                print("undo file:", undo)
            res = patch_rows_by_id(patches, {"notes": "stamp_daily_landed"}, docs)
            counts.update({k: int(res.get(k) or 0) for k in ("applied", "stale", "not_found")})
    print(json.dumps(dict(counts), indent=1))
    if not a.apply:
        print("dry run: nothing written (add --apply)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
