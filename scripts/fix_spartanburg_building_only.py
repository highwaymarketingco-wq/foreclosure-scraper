#!/usr/bin/env python3
"""Spartanburg rows whose market value is the building alone (burndown R29, R12).

The county cache once mapped market_value to CurrentAppraisedBuildingValue; it has since been
rebuilt with land plus building, the board rows were not. A row is changed only when its market
value equals the building figure, a land figure is held, and the current cache states their sum.
market_value (and a building-only tax_value) are replaced, and calc, grade, strategy_fit, fullmer
and equity recomputed. No network. Scores are not recomputed: rescore the ids afterwards.

    python scripts/fix_spartanburg_building_only.py --board board.db --data data --plan data/p.json
    BOARD_DB=board.db python scripts/fix_spartanburg_building_only.py --plan data/p.json --apply
    BOARD_DB=board.db python scripts/fix_spartanburg_building_only.py --undo FILE --apply
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import time
from collections import Counter
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))
sys.path.insert(0, str(REPO / "scripts"))

import fix_sc_assessed_values as fx  # noqa: E402
from foreclosure_scraper import board_db, parcel_cache  # noqa: E402
from foreclosure_scraper.web_artifact import board_lock, patch_rows_by_id  # noqa: E402

COUNTY = "Spartanburg"


def pair_of(row: dict, answers: dict) -> tuple[float | None, float | None]:
    """(land, building) from the county layer's answer for this parcel, else the stored split."""
    ans = answers.get(parcel_cache._norm_id(row.get("parcel_id") or ""))  # noqa: SLF001
    if ans and ans.get("pair"):
        return ans["pair"][0], ans["pair"][1]
    split = (row.get("raw") or {}).get("value_split") or {}
    return split.get("land_value"), split.get("building_value")


def new_fields(row: dict, land, bldg, hit: dict) -> dict:
    """The value fields to change, or {} when the row is not provably building-only."""
    mv, total = fx._num(row.get("market_value")), fx._num(hit.get("market_value"))  # noqa: SLF001
    land, bldg = fx._num(land), fx._num(bldg)  # noqa: SLF001
    if not (mv and total and land and bldg) or abs(mv - bldg) > 1 or abs(total - land - bldg) > 1:
        return {}
    out = {"market_value": total}
    taxable, held = fx._num(hit.get("tax_value")), fx._num(row.get("tax_value"))  # noqa: SLF001
    if taxable and held and held <= mv + 1 and taxable > held + 1:
        out["tax_value"] = taxable
    return out


def load_answers(data: Path) -> dict:
    path = data / "sc_value_split_layer.jsonl"
    if not path.is_file():
        return {}
    return {e["id"]: e for e in map(json.loads, open(path)) if e["county"] == COUNTY}


def write(patches: dict, note: str) -> int:
    patches = {lid: fx.ready(p) for lid, p in patches.items()}
    root = Path(board_db.db_path()).resolve().parent
    with board_lock(root, owner="fix_spartanburg_building_only", wait=1800, poll=10, exclusive=True):
        res = patch_rows_by_id(patches, {"notes": note}, docs_dir=root / "docs")
    return int(res.get("applied") or 0)


def rows(conn, tiers: bool):
    shared = board_db._Shared(conn)  # noqa: SLF001
    q = "select id, dedupe_key, doc, shared_refs from listings where state='SC' and county=?"
    if tiers:
        q += " and json_extract(doc,'$.raw.distress_stack.tier') in ('HOT','WARM')"
    for lid, key, doc, refs in conn.execute(q, (COUNTY,)):
        yield lid, key, shared.inflate(json.loads(doc), refs)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--undo", default="")
    ap.add_argument("--plan", default=str(REPO / "data" / "spartanburg_building_only_plan.json"))
    ap.add_argument("--board", default=str(REPO / "board.db"))
    ap.add_argument("--data", default=str(REPO / "data"))
    ap.add_argument("--ids-out", default="")
    ap.add_argument("--all-tiers", action="store_true")
    a = ap.parse_args(argv)
    if a.apply and not board_db.db_path():
        print("REFUSED: set BOARD_DB to the board database")
        return 2
    if a.undo:
        patches = {u["id"]: {**u["old"], "_expect_key": u["key"]}
                   for u in map(json.loads, open(a.undo))}
        print(f"RESTORED: {write(patches, 'undo'):,}" if a.apply else f"DRY RUN: {len(patches):,} rows.")
        return 0
    if a.apply:
        plan = {int(k): v for k, v in json.loads(Path(a.plan).read_text()).items()}
        conn = sqlite3.connect(f"file:{board_db.db_path()}?mode=ro", uri=True)
        patches, undo, skipped = {}, [], 0
        for lid, key, row in rows(conn, False):
            p = plan.get(lid)
            if not p:
                continue
            if key != p["key"] or any(row.get(f) != v for f, v in p["old"].items() if f != "raw"):
                skipped += 1
                continue
            patches[lid] = {**p["patch"], "_expect_key": key}
            undo.append({"id": lid, "key": key, "old": p["old"]})
        path = Path(board_db.db_path()).resolve().parent / "data" / "undo" / \
            f"fix_spartanburg_building_only_{time.strftime('%Y%m%dT%H%M%S')}.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(json.dumps(u, default=str) + "\n" for u in undo))
        print(f"undo file: {path}\nskipped (row moved since the plan): {skipped}\n"
              f"APPLIED: {write(patches, 'spartanburg building only'):,} rows.")
        return 0
    data = Path(a.data)
    parcel_cache.CACHE_DIR = data / "parcel_cache"
    conn = sqlite3.connect(f"file:{a.board}?mode=ro", uri=True)
    answers = load_answers(data)
    plan, n = {}, Counter()
    for lid, key, row in rows(conn, not a.all_tiers):
        hit = parcel_cache.lookup(COUNTY, row.get("parcel_id"), "SC") or {}
        fields = new_fields(row, *pair_of(row, answers), hit)
        if not fields:
            continue
        patch, before = fx.rebuild(row, fields)
        plan[lid] = {"key": key, "patch": patch, "old": before}
        tier = ((row.get("raw") or {}).get("distress_stack") or {}).get("tier")
        n["rows"] += 1
        n[f"tier {tier}"] += 1
        n["tax_value too"] += "tax_value" in fields
        was = ((row.get("raw") or {}).get("equity") or {}).get("value_as_is")
        now = (patch["raw"].get("equity") or {}).get("value_as_is") if "equity" in patch["raw"] else was
        n["as-is equity changed"] += was != now
    Path(a.plan).parent.mkdir(parents=True, exist_ok=True)
    Path(a.plan).write_text(json.dumps(plan, default=str))
    if a.ids_out:
        Path(a.ids_out).write_text(json.dumps(sorted(plan)))
    print(f"{dict(n)}\nplan: {a.plan}\nDRY RUN: nothing written.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
