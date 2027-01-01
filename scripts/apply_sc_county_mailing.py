#!/usr/bin/env python3
"""Owner mailing for named SC counties from their own open county layers, without
loading the whole board.

  --plan OUT.json [SC:Hampton SC:Chester]  DRY RUN: board.db read-only, county rows only,
                                           queries the county layer, writes the plan.
  --apply PLAN.json                        undo file first, then patch by row id.
  --undo UNDO.jsonl [--write]              put back what --apply wrote.

--root is the checkout that owns board.db and docs/ (default: this script's checkout).
The statewide SCDOT fallback is switched off: that host asks for a token.
A row is rewritten only if its dedupe_key still matches, and a field only if it still
holds the value the plan was built against. Plan and undo files hold names and
addresses: they live under data/ (untracked). Printed output is counts only.
"""
from __future__ import annotations

import argparse
import asyncio
import copy
import json
import os
import sqlite3
import sys
from collections import Counter
from datetime import date, datetime
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE / "src"))
sys.path.insert(0, str(HERE / "scripts"))

RAW_KEYS = ("owner_mailing", "owner_mailing_candidates", "parcel_record_owner",
            "owner_of_record_differs", "cama", "distressed")
STACK = "distress_stack"
SCALARS = ("tax_value", "market_value", "assessed_value", "living_sqft",
           "year_built", "bedrooms", "bathrooms")
COUNTIES = ("SC:Hampton", "SC:Chester")


def ro(db: Path):
    return sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=60)


def tier(raw):
    return ((raw or {}).get(STACK) or {}).get("tier")


def build(db: Path, counties) -> tuple[list, dict]:
    from county_gap_mailing_dryrun import hydrate

    from foreclosure_scraper import enrichment_owner_mailing as eom
    from foreclosure_scraper.distress_score import score_board
    from owner_mailing_refresh import withhold_unconfirmed_situs_matches

    eom.scdot_walled = lambda: True

    def score(rows):
        score_board(rows, previous_path=Path("/nonexistent"), today=date.today(),
                    leave_scored_sources=())

    changes, report = [], {}
    conn = ro(db)
    for spec in counties:
        state, county = spec.split(":", 1)
        rows, meta = [], []
        for lid, key, doc in conn.execute(
                "select id, dedupe_key, doc from listings where state=? and county=? order by id",
                (state, county)):
            d = json.loads(doc)
            li = hydrate(d)
            if li is None:
                continue
            li.raw = copy.deepcopy(d.get("raw") or {})
            rows.append(li)
            meta.append((lid, key, d))
        n = Counter(rows=len(rows))
        n["mailing before"] = sum(1 for li in rows if eom.has_mailing(li))

        base = [li.model_copy(deep=True) for li in rows]
        score(base)

        targets = [li for li in rows if eom.is_target(li)]
        n["targets"] = len(targets)
        stats = asyncio.run(eom.enrich_owner_mailing(targets, max_concurrency=2))
        n["resolved"] = stats.get("resolved", 0)
        n["situs-only matches withheld"] = withhold_unconfirmed_situs_matches(targets)

        dumps = [li.model_dump(mode="json") for li in rows]
        after = [li.model_copy(deep=True) for li in rows]
        score(after)

        for dump, (lid, key, d), b, a in zip(dumps, meta, base, after):
            old, new = d.get("raw") or {}, dump.get("raw") or {}
            raw_set = {k: new[k] for k in RAW_KEYS if k in new and new[k] != old.get(k)}
            fields = {f: dump[f] for f in SCALARS if dump.get(f) and not d.get(f)}
            if not raw_set and not fields:
                continue
            if "owner_mailing" in raw_set:
                om = raw_set["owner_mailing"]
                n["gain mailing"] += bool(om.get("mailing"))
                n["absentee"] += bool(om.get("absentee"))
                n["out of state"] += bool(om.get("out_of_state"))
            # carry the tier over only where the mailing is what moves it and the stored
            # tier agrees with a rescore without the mailing
            tb, ta = tier(b.raw), tier(a.raw)
            if ta != tb:
                if tier(old) == tb:
                    raw_set[STACK] = json.loads(json.dumps(a.raw[STACK], default=str))
                    n[f"tier {tb} -> {ta}"] += 1
                else:
                    n["tier left alone: stored tier differs from rescore"] += 1
            for f in fields:
                n[f"fill {f}"] += 1
            changes.append({"id": lid, "key": key, "raw": raw_set, "fields": fields,
                            "before_raw": {k: old[k] for k in raw_set if k in old},
                            "before_fields": {f: d.get(f) for f in fields}})
        n["rows to write"] = len(changes) - sum(r.get("rows to write", 0) for r in report.values())
        report[spec] = dict(n)
    conn.close()
    return changes, report


def plan_patches(db: Path, entries, undo: bool):
    """(patches by id, entries actually patched, counts) against the board as it is now."""
    from foreclosure_scraper.board_db import DELETE_RAW_FIELD

    conn = ro(db)
    patches, used, n = {}, [], Counter()
    for e in entries:
        r = conn.execute("select dedupe_key, doc from listings where id=?", (e["id"],)).fetchone()
        if not r or r[0] != e["key"]:
            n["left: row gone or re-keyed"] += 1
            continue
        d = json.loads(r[1])
        raw = d.get("raw") or {}
        if undo:
            expect_raw, expect_fields = e["raw"], e["fields"]
        else:
            expect_raw, expect_fields = e["before_raw"], e["before_fields"]
        if any(raw.get(k) != expect_raw.get(k) for k in e["raw"]) or \
                any(d.get(f) != expect_fields.get(f) for f in e["fields"]):
            n["left: changed since the plan"] += 1
            continue
        if undo:
            p = {"raw": {k: e["before_raw"].get(k, DELETE_RAW_FIELD) for k in e["raw"]},
                 **{f: e["before_fields"].get(f) for f in e["fields"]}}
        else:
            p = {"raw": e["raw"], **e["fields"]}
        p["_expect_key"] = e["key"]
        patches[e["id"]] = p
        used.append(e)
        n["to write"] += 1
    conn.close()
    return patches, used, dict(n)


def write(root: Path, db: Path, patches, label: str) -> int:
    from foreclosure_scraper.web_artifact import board_lock, patch_rows_by_id

    with board_lock(root, owner="apply_sc_county_mailing", wait=600, exclusive=True):
        res = patch_rows_by_id(patches, {"notes": label}, docs_dir=root / "docs")
    print("patched:", {k: res.get(k) for k in ("applied", "stale", "not_found")})
    return 0 if res.get("applied") == len(patches) else 3


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("counties", nargs="*", default=list(COUNTIES))
    ap.add_argument("--root", default=str(HERE))
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--plan")
    g.add_argument("--apply", dest="apply_plan")
    g.add_argument("--undo")
    ap.add_argument("--write", action="store_true", help="with --undo: actually write")
    args = ap.parse_args(argv)
    root = Path(args.root).resolve()
    os.environ.setdefault("BOARD_DB", str(root / "board.db"))
    db = Path(os.environ["BOARD_DB"])

    if args.plan:
        changes, report = build(db, args.counties or list(COUNTIES))
        out = Path(args.plan)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(changes, default=str))
        print("DRY RUN, nothing written to the board")
        for k, v in report.items():
            print(k, v)
        print("plan rows:", len(changes), "->", out)
        return 0

    if args.apply_plan:
        entries = json.loads(Path(args.apply_plan).read_text())
        patches, used, n = plan_patches(db, entries, undo=False)
        print("APPLY", n)
        if not patches:
            return 0
        up = root / "data" / "undo" / f"sc_county_mailing_undo_{datetime.now():%Y%m%dT%H%M%S}.jsonl"
        up.parent.mkdir(parents=True, exist_ok=True)
        with open(up, "x") as fh:
            for e in used:
                fh.write(json.dumps(e, default=str) + "\n")
        print("undo written:", up, "| lines", len(used))
        return write(root, db, patches, f"sc county mailing: {len(patches)} rows")

    entries = [json.loads(line) for line in open(args.undo)]
    patches, _, n = plan_patches(db, entries, undo=True)
    print("UNDO" if args.write else "UNDO DRY RUN (add --write)", n)
    if not args.write or not patches:
        return 0
    return write(root, db, patches, f"undo sc county mailing: {len(patches)} rows")


if __name__ == "__main__":
    raise SystemExit(main())
