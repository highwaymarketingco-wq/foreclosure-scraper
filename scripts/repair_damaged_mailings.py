#!/usr/bin/env python3
"""Rebuild the damaged Anson and Lee owner mailings already on board rows (mailing_repair). No network.

Changes raw.owner_mailing.mailing, raw.gis.mailing and raw.heir_estate.mailing on NC rows of the
two counties. A line that cannot be rebuilt into a deliverable address is removed. The old blocks'
values are kept on the row in raw.mailing_repair (internal, never published). Where the owner
mailing changes, its absentee / mail_state / out_of_state flags are worked out again.

    BOARD_DB=board.db python scripts/repair_damaged_mailings.py                 dry run, saves the plan
    BOARD_DB=board.db python scripts/repair_damaged_mailings.py --apply
    BOARD_DB=board.db python scripts/repair_damaged_mailings.py --undo FILE [--apply]

The plan holds row ids and a hash of each row's key, nothing else.
"""
from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import sqlite3
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))
sys.path.insert(0, str(REPO / "scripts"))

import enrich_landed as el  # noqa: E402
from fill_from_county_caches import street_of  # noqa: E402
from fill_address_from_parcel import has_house_number  # noqa: E402
from foreclosure_scraper import board_db, mailing_repair, parcel_cache as pc  # noqa: E402
from foreclosure_scraper.absentee_rule import line_state  # noqa: E402
from foreclosure_scraper.enrichment_owner_mailing import _is_absentee  # noqa: E402

NAME = "repair_damaged_mailings"
COUNTIES = ("Anson", "Lee")
BLOCKS = ("owner_mailing", "gis", "heir_estate")
FLAGS = ("absentee", "mail_state", "out_of_state")


def key_hash(key: str) -> str:
    return hashlib.sha1(key.encode()).hexdigest()[:16]


def situs_of(rec: dict, county: str) -> str | None:
    """The address the mailing is compared with: the county's own, else the row's street."""
    hit = pc.lookup(county, rec.get("parcel_id"), "NC") if rec.get("parcel_id") else None
    situs = (hit or {}).get("address")
    if county == "Anson":                       # its layer appends the township
        situs = street_of(situs) if situs else None
        rec = dict(rec, street_address=street_of(rec.get("street_address")) or None)
    if situs and has_house_number(situs):
        return situs
    return rec.get("street_address")


def reflag(block: dict, rec: dict, county: str) -> None:
    """Flags derived from the old line, worked out from the new one (only those the block had)."""
    had = [f for f in FLAGS if f in block]
    for f in FLAGS:
        block.pop(f, None)
    mailing = block.get("mailing")
    if not mailing or not had:
        return
    situs = situs_of(rec, county)
    block["absentee"] = _is_absentee(situs, mailing, rec.get("city"), rec.get("zip_code"), rec.get("state"))
    st = line_state(mailing, rec.get("state"), situs)
    if st:
        block["mail_state"] = st
        block["out_of_state"] = st != rec.get("state")


def change(rec: dict, counts: Counter, cities: dict, today: str) -> dict | None:
    """{raw, raw_before} for one row as it stands, or None."""
    county = str(rec.get("county") or "").replace(" County", "").strip()
    if str(rec.get("state") or "").upper() != "NC" or county not in COUNTIES:
        return None
    raw = rec.get("raw") or {}
    new, kept = {}, {}
    for name in BLOCKS:
        block = raw.get(name)
        if not isinstance(block, dict) or not isinstance(block.get("mailing"), str):
            continue
        old = block["mailing"]
        fixed = mailing_repair.repair(old, county, "NC", cities)
        if fixed == old:
            continue
        b = dict(block)
        kept[name] = {k: block[k] for k in ("mailing", *FLAGS) if k in block}
        if fixed:
            b["mailing"] = fixed
            counts[f"{county} {name}: rebuilt"] += 1
        else:
            del b["mailing"]
            counts[f"{county} {name}: removed, cannot be rebuilt"] += 1
        if name == "owner_mailing":
            reflag(b, rec, county)
            if "absentee" in kept[name] and kept[name]["absentee"] != b.get("absentee"):
                counts[f"absentee {kept[name]['absentee']} -> {b.get('absentee')}"] += 1
        new[name] = b
    if not new:
        return None
    prior = raw.get("mailing_repair") if isinstance(raw.get("mailing_repair"), dict) else {}
    new["mailing_repair"] = {**kept, **prior, "on": prior.get("on") or today}
    return {"raw": new, "raw_before": {k: raw[k] for k in new if k in raw}}


def candidate_ids(ro) -> list[int]:
    names = [*COUNTIES, *(c + " County" for c in COUNTIES)]
    q = "SELECT id FROM listings WHERE state='NC' AND county IN (%s) ORDER BY id"
    return [i for (i,) in ro.execute(q % ",".join("?" * len(names)), names)]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--plan", default=str(REPO / "data" / f"{NAME}_plan.json"))
    ap.add_argument("--undo", default="", help="an undo file to put back")
    a = ap.parse_args(argv)
    db = board_db.db_path()
    if not db or not Path(db).exists():
        print("REFUSED: set BOARD_DB to the board database")
        return 2
    root = Path(db).resolve().parent
    docs = root / "docs"
    if a.apply and not board_db.routes(docs):      # routes() opens read-write; a dry run must not
        print(f"REFUSED: {db} is not the database of {docs}")
        return 2
    pc.CACHE_DIR = root / "data" / "parcel_cache"
    ro = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=60)
    from foreclosure_scraper.web_artifact import board_lock
    lock = board_lock(root, owner=NAME) if a.apply else contextlib.nullcontext()

    if a.undo:
        with lock:
            print(dict(el.run_undo(Path(a.undo), ro, docs, a.apply)))
        return 0

    cities = mailing_repair.lee_cities()
    if not cities:                      # without them every Lee line would be removed
        print("REFUSED: the Lee parcel cache is missing or names no cities")
        return 2
    counts: Counter = Counter()
    now = datetime.now(timezone.utc)
    stamp = now.strftime("%Y%m%dT%H%M%SZ")
    undo = root / "data" / "undo" / f"{NAME}_{stamp}.jsonl"
    planned: dict = {}
    if a.apply:
        planned = dict(json.loads(Path(a.plan).read_text())["rows"])
    rows_out = []
    with lock:
        ids = sorted(planned) if a.apply else candidate_ids(ro)
        for off in range(0, len(ids), 2000):
            entries = []
            for lid, key, rec in el.load_chunk(ro, ids[off:off + 2000]):
                if a.apply and planned[lid] != key_hash(key):
                    counts["skipped: row changed key since the plan"] += 1
                    continue
                c = change(rec, counts, cities, now.date().isoformat())
                if c:
                    entries.append({"id": lid, "key": key, "source_url": rec.get("source_url"),
                                    "identity": {}, "fields": {}, "before": {}, **c})
                    rows_out.append([lid, key_hash(key)])
            if a.apply and entries:
                undo.parent.mkdir(parents=True, exist_ok=True)
                with open(undo, "a") as u:
                    u.writelines(el.undo_line(e) + "\n" for e in entries)
                counts.update(el.write_plans(entries, docs, ro))

    counts["rows with a change"] = len(rows_out)
    print("APPLIED" if a.apply else "DRY RUN, nothing written",
          json.dumps(dict(sorted(counts.items())), indent=1))
    if a.apply:
        print("undo file:", undo)
    else:
        Path(a.plan).parent.mkdir(parents=True, exist_ok=True)
        Path(a.plan).write_text(json.dumps({"made": stamp, "rows": rows_out}))
        print("plan:", a.plan)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
