#!/usr/bin/env python3
"""Merge the extra copies of one Realtor.com distressed listing into one row (dry run by default).

The daily refresh added the same listing again on many days. Rows of national.distressed with the
same source_url are copies. A group is HELD, untouched, when its rows disagree on state, county,
city, zip, parcel number, house number, owner or case number. A value the kept row dropped
stays dropped, and a sale date or auction status never comes from an older copy.

The row kept is the one with a parcel number, then a numbered street, then the most raw blocks,
then the latest last_seen. It takes price, type, description and listing facts from the copy seen
last, first_seen from the earliest, and any value or raw block it lacks from the others.

  python scripts/merge_listing_copies.py              # dry run, board opened read only
  python scripts/merge_listing_copies.py --apply
  python scripts/merge_listing_copies.py --undo data/undo/merge_listing_copies_<ts>.jsonl [--apply]
"""
from __future__ import annotations

import argparse
import copy
import json
import os
import re
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))

from foreclosure_scraper import board_db  # noqa: E402

SOURCE = "national.distressed"
#: what the listing itself says, taken from the copy seen last
LATEST_FIELDS = ("last_seen", "opening_bid", "market_value", "listing_type", "description")
LATEST_BLOCKS = ("distressed", "zillow")
_STATUS = ("listing_status", "delisted_since")
#: an event's date and state: an older copy's is history, not a gap to fill
_NEVER_FILLED = ("sale_date", "auction_status")


def _norm(v) -> str:
    return re.sub(r"[^A-Z0-9]", "", str(v or "").upper())


def _house_number(rec: dict) -> str:
    m = re.match(r"\s*(\d+)\b", str(rec.get("street_address") or ""))
    return "" if not m or set(m.group(1)) == {"9"} else m.group(1)


def conflicts(rows: list[dict]) -> list[str]:
    out = []
    checks = {f: (lambda r, f=f: _norm(r.get(f))) for f in
              ("state", "county", "city", "parcel_id", "owner_name", "case_number")}
    checks["zip_code"] = lambda r: str(r.get("zip_code") or "").strip()[:5]
    checks["house number"] = _house_number
    for name, get in checks.items():
        if len({get(r) for r in rows} - {""}) > 1:
            out.append(name)
    return out


def merge(rows: list[tuple[int, dict]]) -> tuple[int, dict]:
    """(id kept, merged record) for copies that do not conflict."""
    def best(item):
        lid, r = item
        return (bool(r.get("parcel_id")), bool(_house_number(r)), len(r.get("raw") or {}),
                str(r.get("last_seen") or ""), -lid)

    keep_id, keep = max(rows, key=best)
    by_seen = [r for _, r in sorted(rows, key=lambda i: (str(i[1].get("last_seen") or ""), i[0]),
                                    reverse=True)]
    latest = by_seen[0]
    out = copy.deepcopy(keep)
    raw = out["raw"] = out.get("raw") if isinstance(out.get("raw"), dict) else {}
    for field in LATEST_FIELDS:
        if latest.get(field) not in (None, ""):
            out[field] = latest[field]
    for block in LATEST_BLOCKS:
        v = (latest.get("raw") or {}).get(block)
        if v:
            raw[block] = copy.deepcopy(v)
    for other in by_seen:
        for field, v in other.items():
            if field not in ("raw", *_NEVER_FILLED) and out.get(field) in (None, "", [], {}) and v not in (None, "", [], {}):
                out[field] = copy.deepcopy(v)
        for k, v in (other.get("raw") or {}).items():
            if k.endswith("_removed") and k[:-8] in raw:
                continue  # the kept row has the value: another copy's removal is not its own
            if f"{k}_removed" in raw:
                continue
            if k not in _STATUS and raw.get(k) in (None, "", [], {}) and v not in (None, "", [], {}):
                raw[k] = copy.deepcopy(v)
    first = [r["first_seen"] for r in by_seen if r.get("first_seen")]
    if first:
        out["first_seen"] = min(first)
    raws = [r.get("raw") or {} for r in by_seen]
    for k, pick in (("last_refresh_seen", max), ("refresh_tracking_started", min),
                    ("refresh_misses", min)):
        vals = [r[k] for r in raws if r.get(k) not in (None, "")]
        if vals:
            raw[k] = pick(vals)
    for k in _STATUS:  # delisted only if the copy seen last says so
        v = (latest.get("raw") or {}).get(k)
        if v:
            raw[k] = v
        else:
            raw.pop(k, None)
    return keep_id, out


def plan(conn, inflate, counts: Counter, held: list) -> list[dict]:
    groups: dict = {}
    for lid, refs, doc in conn.execute(
            "select id,shared_refs,doc from listings where source=? order by id", (SOURCE,)):
        rec = inflate(json.loads(doc), refs)
        url = str(rec.get("source_url") or "").strip()
        if url and re.search(r"/realestateandhomes-detail/.", url):
            groups.setdefault(url, []).append((lid, rec))
    out = []
    for url, rows in groups.items():
        if len(rows) < 2:
            continue
        why = conflicts([r for _, r in rows])
        if why:
            counts["held groups"] += 1
            counts["held extra copies"] += len(rows) - 1
            for w in why:
                counts["held: " + w + " differs"] += 1
            held.append({"ids": [i for i, _ in rows], "why": why})
            continue
        keep, record = merge(rows)
        counts["groups to merge"] += 1
        counts["rows to remove"] += len(rows) - 1
        out.append({"keep": keep, "record": record, "remove": [i for i, _ in rows if i != keep]})
    return out


def _lock():
    from foreclosure_scraper.web_artifact import board_lock
    return board_lock(REPO, owner="merge_listing_copies.py", wait=600.0, exclusive=True)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--undo", default="")
    args = ap.parse_args(argv)
    if not os.environ.get(board_db.ENV):
        print(f"set {board_db.ENV}", file=sys.stderr)
        return 2
    if args.apply and not board_db.routes(REPO / "docs"):
        print("docs/ is not bound to this database; run from the main checkout", file=sys.stderr)
        return 2
    if args.undo:
        entries = [json.loads(line) for line in Path(args.undo).read_text().splitlines() if line]
        with _lock():
            got = board_db.restore_merged_copies(entries, dry_run=not args.apply)
        print(json.dumps(got) + ("" if args.apply else " (dry run)"))
        return 0

    counts: Counter = Counter()
    held: list = []
    if not args.apply:
        ro = board_db.connect_ro()
        shared = board_db._Shared(ro)
        out = plan(ro, shared.inflate, counts, held)
        ro.close()
        path = REPO / "data" / "merge_listing_copies_plan.json"
        path.parent.mkdir(exist_ok=True)
        path.write_text(json.dumps({"held": held, "merge": [
            {"keep": g["keep"], "remove": g["remove"]} for g in out]}, indent=1))
        for k, n in sorted(counts.items()):
            print(f"{n:6d}  {k}")
        print(f"dry run; plan in {path}")
        return 0

    stamp = datetime.now().strftime("%Y%m%dT%H%M%S")
    undo = REPO / "data" / "undo" / f"merge_listing_copies_{stamp}.jsonl"
    undo.parent.mkdir(parents=True, exist_ok=True)

    def save(entries):
        with undo.open("x") as fh:
            for e in entries:
                fh.write(json.dumps(e, default=str) + "\n")
            fh.flush()
            os.fsync(fh.fileno())

    with _lock():
        got = board_db.merge_copies_by_id(
            lambda conn, shared: plan(conn, shared.inflate, counts, held), before_commit=save)
    print(json.dumps(got) + (f"\nundo: {undo}" if got["groups"] else ""))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
