#!/usr/bin/env python3
"""Take back tax-bill land values that may be agricultural use value (burndown R29).

raw.value_split read from an SC tax bill (qpaybill_roll.detail) on 2+ acres, or unknown acreage,
goes to unknown: land_value is cleared, a building value above zero stays, else the block goes.
Kept when the county confirms it:
  Spartanburg and Barnwell layers publish market land value: kept when it is within 5% of the bill.
  Elsewhere: kept when the county's own total is within 5% of the bill's appraisal and the land is
  at least $500 an acre (a use value is far below that).
Only those two layers are asked, for these parcel numbers, paced; answers append to
data/sc_farm_land_layer.jsonl.

    python scripts/plan_farm_land_removal.py --board board.db --data data --plan data/p.json
    BOARD_DB=board.db python scripts/plan_farm_land_removal.py --plan data/p.json --apply
    BOARD_DB=board.db python scripts/plan_farm_land_removal.py --undo FILE --apply
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import time
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

import httpx

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))
sys.path.insert(0, str(REPO / "scripts"))

import fetch_parcel_points as fpp  # noqa: E402
import plan_sc_value_split as sv  # noqa: E402
from foreclosure_scraper import board_db, land_labels as L, parcel_cache as pc  # noqa: E402
from foreclosure_scraper.web_artifact import board_lock, patch_rows_by_id  # noqa: E402

SOURCE = "qpaybill_roll.detail"
#: the layer fields whose sum is the county's market land value
LAND_FIELDS = {"Spartanburg": ["CurrentAppraisedLandValue"],
               "Barnwell": ["Tot_Market_Acres", "Tot_Market_Lots"]}
AGREE = 0.05
MIN_PER_ACRE = 500.0
ANSWERS = "sc_farm_land_layer.jsonl"
REASON = "the tax bill's land figure may be agricultural use value; not confirmed by the county"


def close(a, b) -> bool:
    return bool(a and b and abs(a - b) <= AGREE * b)


def layer_land(feats: list[dict], county: str) -> float | None:
    """The county's market land value; None when its features disagree or it publishes none."""
    got = {sum(sv.num(f.get(x)) or 0 for x in LAND_FIELDS[county]) for f in feats}
    return got.pop() or None if len(got) == 1 else None


def fetch(todo: dict[str, list[str]], path: Path, client=None) -> int:
    done = set()
    if path.is_file():
        done = {(e["county"], e["id"]) for e in map(json.loads, open(path))}
    today = datetime.now(timezone.utc).date().isoformat()
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a") as out, (client or httpx.Client(headers=fpp.UA)) as c:
        src = fpp.Source(c)
        for county, pids in sorted(todo.items()):
            cfg = pc.resolve_layer_cfg(county, "SC") or {}
            ids = sorted({p for p in pids if (county, pc._norm_id(p)) not in done})  # noqa: SLF001
            try:
                for i in range(0, len(ids), sv.BATCH):
                    part = ids[i:i + sv.BATCH]
                    quoted = ",".join(f"'{s}'" for s in sorted({s for p in part for s in sv.spellings(p)}))
                    body = src.query(cfg["url"], {
                        "where": " OR ".join(f"{f} IN ({quoted})" for f in cfg["id_fields"]),
                        "outFields": ",".join([*cfg["id_fields"], *LAND_FIELDS[county]]),
                        "returnGeometry": "false"})
                    if "features" not in body or body.get("exceededTransferLimit"):
                        continue
                    got = defaultdict(list)
                    for f in body["features"]:
                        a = f.get("attributes") or {}
                        for k in {pc._norm_id(a.get(x)) for x in cfg["id_fields"]} - {""}:  # noqa: SLF001
                            got[k].append(a)
                    for p in part:
                        feats = [a for k in sv.wanted_keys(p) for a in got.get(k, [])]
                        out.write(json.dumps({"county": county, "id": pc._norm_id(p),  # noqa: SLF001
                                              "land": layer_land(feats, county), "found": bool(feats),
                                              "at": today}) + "\n")
                    out.flush()
            except fpp.Rest as exc:
                print(f"SC {county}: {exc}", flush=True)
        return src.requests


def confirmed(row: dict, answer: dict | None, total: float | None) -> str | None:
    """How the county confirms the stored land value, or None."""
    raw = row.get("raw") or {}
    bill = (raw.get("qpaybill_roll") or {}).get("detail") or {}
    land = sv.num((raw.get("value_split") or {}).get("land_value"))
    county = row.get("county")
    if county in LAND_FIELDS:
        return "county layer land value agrees" if close(land, (answer or {}).get("land")) else None
    acres = sv.num(bill.get("acres")) or sv.num(row.get("acreage"))
    if land and acres and land / acres >= MIN_PER_ACRE and close(sv.num(bill.get("appraised_value")), total):
        return "county total agrees"
    return None


def taken_back(split: dict):
    """The block with the land value unknown, or None when nothing is left to keep."""
    if sv.num(split.get("building_value")):
        return dict(split, land_value=None, land_unknown_reason=REASON)
    return None


def affected(conn):
    """(id, key, row) for every stored bill split on a farm-sized or unsized parcel."""
    q = ("select id, dedupe_key, doc from listings where state='SC' and "
         "json_extract(doc,'$.raw.value_split.source')=?")
    for lid, key, doc in conn.execute(q, (SOURCE,)):
        row = json.loads(doc)
        raw = row.get("raw") or {}
        bill = (raw.get("qpaybill_roll") or {}).get("detail") or {}
        if (raw.get("value_split") or {}).get("land_value") and L.farm_use_possible(row, bill):
            yield lid, key, row


def write(patches: dict, note: str) -> int:
    root = Path(board_db.db_path()).resolve().parent
    patches = {lid: {"_expect_key": p["_expect_key"],
                     "raw": {k: (board_db.DELETE_RAW_FIELD if v is None else v)
                             for k, v in p["raw"].items()}} for lid, p in patches.items()}
    with board_lock(root, owner="plan_farm_land_removal", wait=1800, poll=10):
        res = patch_rows_by_id(patches, {"notes": note}, docs_dir=root / "docs")
    return int(res.get("applied") or 0)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--undo", default="")
    ap.add_argument("--plan", default=str(REPO / "data" / "farm_land_removal_plan.json"))
    ap.add_argument("--board", default=str(REPO / "board.db"))
    ap.add_argument("--data", default=str(REPO / "data"))
    ap.add_argument("--offline", action="store_true")
    a = ap.parse_args(argv)
    if (a.apply or a.undo) and not board_db.db_path():
        print("REFUSED: set BOARD_DB to the board database")
        return 2
    if a.undo:
        patches = {u["id"]: {"_expect_key": u["key"], "raw": {"value_split": u["old"]}}
                   for u in map(json.loads, open(a.undo))}
        print(f"RESTORED: {write(patches, 'undo'):,}" if a.apply else f"DRY RUN: {len(patches):,} rows.")
        return 0
    if a.apply:
        plan = {int(k): v for k, v in json.loads(Path(a.plan).read_text()).items()}
        conn = sqlite3.connect(f"file:{board_db.db_path()}?mode=ro", uri=True)
        patches, undo, skipped = {}, [], 0
        for lid, key, row in affected(conn):
            p = plan.get(lid)
            if not p:
                continue
            if key != p["key"] or row["raw"].get("value_split") != p["old"]:
                skipped += 1
                continue
            patches[lid] = {"_expect_key": key, "raw": {"value_split": p["new"]}}
            undo.append({"id": lid, "key": key, "old": p["old"]})
        path = Path(board_db.db_path()).resolve().parent / "data" / "undo" / \
            f"farm_land_removal_{time.strftime('%Y%m%dT%H%M%S')}.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(json.dumps(u) + "\n" for u in undo))
        print(f"undo file: {path}\nskipped (row moved since the plan): {skipped}\n"
              f"APPLIED: {write(patches, 'farm land removal'):,} rows.")
        return 0
    data = Path(a.data)
    pc.CACHE_DIR = data / "parcel_cache"
    conn = sqlite3.connect(f"file:{a.board}?mode=ro", uri=True)
    rows = list(affected(conn))
    todo: dict[str, list[str]] = defaultdict(list)
    for _lid, _key, row in rows:
        if row.get("county") in LAND_FIELDS and row.get("parcel_id"):
            todo[row["county"]].append(str(row["parcel_id"]).strip())
    path = data / ANSWERS
    if not a.offline:
        print(f"layer requests: {fetch(todo, path):,}", flush=True)
    answers = {}
    if path.is_file():
        answers = {(e["county"], e["id"]): e for e in map(json.loads, open(path))}
    plan, n = {}, Counter()
    for lid, key, row in rows:
        county = row.get("county")
        try:
            hit = pc.lookup(county, row.get("parcel_id"), "SC") or {}
        except Exception:  # noqa: BLE001 - one bad cache must not stop the run
            hit = {}
        ans = answers.get((county, pc._norm_id(row.get("parcel_id") or "")))  # noqa: SLF001
        how = confirmed(row, ans, sv.num(hit.get("market_value")))
        tier = ((row["raw"].get("distress_stack") or {}).get("tier")) in ("HOT", "WARM")
        if how:
            n[f"kept: {how}"] += 1
            continue
        old = row["raw"]["value_split"]
        new = taken_back(old)
        plan[lid] = {"key": key, "old": old, "new": new}
        n["land to unknown"] += 1
        n["land to unknown, HOT/WARM"] += tier
        n["building value kept" if new else "block removed"] += 1
        if county in LAND_FIELDS and ans and ans.get("land"):
            n["county layer publishes a different land figure"] += 1
    Path(a.plan).parent.mkdir(parents=True, exist_ok=True)
    Path(a.plan).write_text(json.dumps(plan))
    print(f"{len(rows):,} bill splits on farm-sized parcels: {dict(sorted(n.items()))}\n"
          f"plan: {a.plan}\nDRY RUN: nothing written.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
