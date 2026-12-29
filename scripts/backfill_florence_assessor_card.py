#!/usr/bin/env python3
"""Florence County SC property cards: value, size, year built and sales for the board's rows.

Two steps, both safe to repeat:

  1. Fetch. One card per parcel from the county's public CGI, one request at a time with a pause
     between, cached in data/florence_cards_cache.jsonl (private, gitignored). Stops on a 403 / 429 /
     503 or three connection failures in a row.
  2. Plan. From the cache and the board as it is now (board.db read only). Only empty fields are
     filled; an existing raw.assessor_card is left alone.

Default is a dry run. --apply takes the board lock, writes the undo file first, then writes by row
id with the row's dedupe_key checked. --undo FILE reverses it.

    python scripts/backfill_florence_assessor_card.py --fetch --limit 20     # small sample
    python scripts/backfill_florence_assessor_card.py --fetch                # all, resumable
    python scripts/backfill_florence_assessor_card.py                        # dry run from cache
    python scripts/backfill_florence_assessor_card.py --apply
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from collections import Counter
from datetime import date, datetime
from pathlib import Path

import httpx

HERE = Path(__file__).resolve().parent
# The checkout that holds board.db. Set FLORENCE_BOARD_ROOT when running from a worktree.
BOARD_ROOT = Path(os.environ.get("FLORENCE_BOARD_ROOT") or HERE.parent).resolve()
sys.path[:0] = [str(BOARD_ROOT / "src"), str(HERE)]
import foreclosure_scraper  # noqa: E402,F401  (bind the package to the board's checkout first)
import _data_items  # noqa: E402

_data_items.ROOT = ROOT = BOARD_ROOT
ro = _data_items.ro

from foreclosure_scraper.assessor_cards import florence_sc as F  # noqa: E402
from foreclosure_scraper.scrapers.counties_nc.nc_ptscloud_delinquent_tax import _owners_agree  # noqa: E402

NAME = "florence_card"
# Plain http: the county host does not answer on 443 (2026-12-29); the tax inquiry uses http too.
URL = "http://web.florenceco.org/cgi-bin/ta/tax-pr.cgi"
CACHE = ROOT / "data" / "florence_cards_cache.jsonl"
# Sources whose parcel id comes from the county's own roll, so the card is that row's parcel
# even when the card's billing name has changed since.
COUNTY_ROLL_SOURCES = {"counties_sc.florence_delinquent_tax", "counties_sc.sc_heir_estate_parcel_cache"}
FILL = ("living_sqft", "year_built", "bedrooms", "bathrooms", "market_value")
BUILDING = ("living_sqft", "year_built", "bedrooms", "bathrooms")


class _Parcel:
    def __init__(self, pid):
        self.parcel_id = pid


def key_of(pid) -> str | None:
    k = F.mbp(_Parcel(pid))
    return "-".join(k) if k else None


def rows():
    con = ro()
    out = con.execute("select id,dedupe_key,parcel_id,doc from listings where state='SC' and "
                      "county in ('Florence','Florence County') order by id").fetchall()
    con.close()
    return [(i, k, p, json.loads(d)) for i, k, p, d in out]


def missing(doc) -> bool:
    raw = doc.get("raw") or {}
    return (not raw.get("assessor_card") or not doc.get("market_value")
            or not doc.get("living_sqft") or not doc.get("year_built"))


def _tier(doc) -> int:
    raw = doc.get("raw") or {}
    t = str((raw.get("distress_stack") or {}).get("tier") or "").upper()
    return {"HOT": 0, "WARM": 1}.get(t, 2)


def load_cache() -> dict:
    out = {}
    if CACHE.exists():
        for line in CACHE.read_text().splitlines():
            try:
                e = json.loads(line)
                out[e["mbp"]] = e
            except (ValueError, KeyError):
                continue
    return out


def parse(html: str, mbp: str) -> dict:
    """Card page -> cache entry. The card header must name the parcel that was asked for."""
    text = re.sub(r"<[^>]*>", "", html or "").replace("&nbsp;", " ")
    if f"MBP: {mbp}" not in text:
        return {"mbp": mbp, "status": "no_card"}
    res = F.parse_card(html)
    if not res:
        return {"mbp": mbp, "status": "nothing_to_fill"}
    name = None
    block = re.search(r"BILLING NAME/ADDRESS ===[^\n]*\n([^\n]*)", text)
    if block:
        name = block.group(1)[70:].strip() or None
    e = {"mbp": mbp, "status": "card", "owner": name,
         "residential": "Total Living Area:" in text,
         "sales": [s.as_dict() for s in res.sales[:8]], "sale_price": res.best_sale_price()}
    e.update({k: getattr(res, k) for k in FILL})
    return e


def fetch(args) -> None:
    cache = load_cache()
    want = {}
    for _, _, pid, doc in sorted(rows(), key=lambda r: (_tier(r[3]), r[0])):
        k = key_of(pid)
        if k and k not in cache and missing(doc):
            want.setdefault(k, None)
    todo = list(want)[: args.limit or None]
    print(f"{len(want):,} parcels not yet cached; fetching {len(todo):,}", flush=True)
    CACHE.parent.mkdir(parents=True, exist_ok=True)
    counts, fails, start = Counter(), 0, time.monotonic()
    with httpx.Client(timeout=30.0, headers=F._UA) as c, CACHE.open("a") as out:
        for n, k in enumerate(todo, 1):
            if args.max_seconds and time.monotonic() - start > args.max_seconds:
                print("time budget reached")
                break
            m, b, p = k.split("-")
            try:
                r = c.get(URL, params={"step": "2", "map": m, "block": b, "parcel": p})
            except (httpx.TransportError, httpx.TimeoutException) as exc:
                fails += 1
                counts["connection failure"] += 1
                if fails >= 3:
                    print(f"stopped: 3 connection failures in a row ({type(exc).__name__})")
                    break
                time.sleep(args.delay * 5)
                continue
            if r.status_code in (403, 429, 503):
                print(f"stopped: the county answered {r.status_code}")
                break
            if r.status_code != 200 or "Property Card Record for MBP" not in r.text \
                    and "No Property Info Found" not in r.text:
                fails += 1
                counts[f"unexpected answer {r.status_code}"] += 1
                if fails >= 3:
                    print("stopped: 3 unexpected answers in a row")
                    break
            else:
                fails = 0
                e = parse(r.text, k)
                e["fetched"] = date.today().isoformat()
                out.write(json.dumps(e) + "\n")
                out.flush()
                counts[e["status"]] += 1
            if n % 100 == 0:
                print(f"  {n:,}/{len(todo):,} {dict(counts)}", flush=True)
            time.sleep(args.delay)
    print("fetch:", dict(counts))


def build() -> tuple[dict, Counter]:
    cache, plan, counts = load_cache(), {}, Counter()
    for rid, dkey, pid, doc in rows():
        counts["rows"] += 1
        k = key_of(pid)
        if not k:
            counts["held: no usable parcel id"] += 1
            continue
        e = cache.get(k)
        if not e:
            counts["not fetched yet" if missing(doc) else "nothing missing"] += 1
            continue
        if e["status"] != "card":
            counts[f"county: {e['status']}"] += 1
            continue
        owner, agrees = doc.get("owner_name"), None
        if owner and e.get("owner"):
            agrees = bool(_owners_agree(owner, e["owner"]))
        if agrees is False and doc.get("source") not in COUNTY_ROLL_SOURCES:
            counts["held: card owner differs, parcel id not from the county roll"] += 1
            continue
        land = doc.get("property_kind") == "land"
        setf = {}
        for f in FILL:
            v = e.get(f)
            if not v:
                continue
            if f in BUILDING and land:
                counts["held: building field on a land row"] += 1
                continue
            if f == "living_sqft":
                if not e.get("residential"):
                    counts["held: commercial building area is not living area"] += 1
                    continue
                if doc.get(f) and not doc.get("living_sqft_estimated"):
                    continue
                setf["living_sqft_estimated"] = False
            elif doc.get(f):
                continue
            setf[f] = v
        raw_add = {}
        if not (doc.get("raw") or {}).get("assessor_card"):
            m, b, p = k.split("-")
            card = {"source_url": f"{URL}?step=2&map={m}&block={b}&parcel={p}", "as_of": e["fetched"]}
            if e.get("sales"):
                card["sales"] = e["sales"]
            if e.get("sale_price"):
                card["sale_price"] = e["sale_price"]
            if agrees is not None:
                card["owner_matches_card"] = agrees
            raw_add["assessor_card"] = card
        if not setf and not raw_add:
            counts["nothing missing"] += 1
            continue
        for f in setf:
            if f != "living_sqft_estimated":
                counts[f"fill {f}"] += 1
        if raw_add.get("assessor_card", {}).get("sales"):
            counts["fill sales history"] += 1
        if raw_add.get("assessor_card", {}).get("sale_price"):
            counts["fill arms-length sale price"] += 1
        if agrees is False:
            counts["written, card owner differs (county roll parcel id)"] += 1
        plan[rid] = {"key": dkey, "set": setf, "raw": raw_add,
                     "old": {f: doc.get(f) for f in setf}}
    return plan, counts


def apply(plan, undo_path) -> None:
    from foreclosure_scraper.web_artifact import board_lock, patch_rows_by_id
    undo_path.parent.mkdir(parents=True, exist_ok=True)
    with board_lock(str(ROOT), owner=NAME, wait=2400, poll=10):
        # rebuilt under the lock, so "old" is what is on the row right now
        plan, _ = build()
        with open(undo_path, "x") as u:
            for lid, p in plan.items():
                u.write(json.dumps({"id": lid, "key": p["key"], "set": p["set"], "old": p["old"],
                                    "raw_added": sorted(p["raw"])}) + "\n")
        patches = {i: {"_expect_key": p["key"], **p["set"], "raw": p["raw"]} for i, p in plan.items()}
        print(patch_rows_by_id(patches, {"notes": NAME}, str(ROOT / "docs")))


def undo_patches(entries, current) -> dict:
    """Reverse only what is still as this script left it. current: {id: (dedupe_key, doc)}."""
    from foreclosure_scraper import board_db
    patches = {}
    for e in entries:
        now = current.get(e["id"])
        if not now or now[0] != e["key"]:
            continue
        doc = now[1]
        p = {f: e["old"].get(f) for f, v in e["set"].items() if doc.get(f) == v}
        raw = {k: board_db.DELETE_RAW_FIELD for k in e["raw_added"] if k in (doc.get("raw") or {})}
        if p or raw:
            patches[e["id"]] = {"_expect_key": e["key"], **p, "raw": raw}
    return patches


def undo(path) -> None:
    from foreclosure_scraper.web_artifact import board_lock, patch_rows_by_id
    entries = [json.loads(line) for line in open(path)]
    with board_lock(str(ROOT), owner=NAME + "_undo", wait=2400, poll=10):
        current = {i: (k, d) for i, k, _, d in rows()}
        print(patch_rows_by_id(undo_patches(entries, current), {"notes": NAME + " undo"},
                               str(ROOT / "docs")))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--fetch", action="store_true")
    ap.add_argument("--limit", type=int, default=0, help="most new parcels to fetch (0 = all)")
    ap.add_argument("--delay", type=float, default=1.5)
    ap.add_argument("--max-seconds", type=float, default=0)
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--undo", metavar="FILE")
    args = ap.parse_args()
    if args.undo:
        undo(args.undo)
        return 0
    if args.fetch:
        fetch(args)
    plan, counts = build()
    for k, v in sorted(counts.items()):
        print(f"{v:>8,}  {k}")
    print(f"{len(plan):,} rows would be written")
    (ROOT / "data" / f"{NAME}_plan.json").write_text(json.dumps(plan))
    if args.apply:
        path = ROOT / "data" / "undo" / f"{NAME}_{datetime.now():%Y%m%dT%H%M%S}.jsonl"
        apply(plan, path)
        print("undo file:", path)
    else:
        print("dry run: board not written")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
