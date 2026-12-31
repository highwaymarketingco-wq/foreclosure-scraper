#!/usr/bin/env python3
"""Land and building value (R29) for HOT/WARM SC rows whose county layer publishes them apart but
whose held cache does not (Spartanburg, Sumter, Richland, Horry). Asks each open county layer only
for the board's own parcel numbers, serial and paced, a refusal rests the host; answers append to
data/sc_value_split_layer.jsonl so a second run asks only for what is missing. Never writes the
board: the plan is in location_fill's format.

    python scripts/plan_sc_value_split.py --board board.db --data data --out data/plan.jsonl
    BOARD_DB=board.db python scripts/location_fill.py apply --plan data/plan.jsonl [--apply]
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

import httpx

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))
sys.path.insert(0, str(REPO / "scripts"))

import fetch_parcel_points as fpp  # noqa: E402
import location_fill as lf  # noqa: E402
from foreclosure_scraper import parcel_cache as pc  # noqa: E402
from foreclosure_scraper.land_labels import value_split  # noqa: E402

FIELDS = {"Spartanburg": ("CurrentAppraisedLandValue", "CurrentAppraisedBuildingValue"),
          "Sumter": ("market_value_land", "market_value_building"),
          "Richland": ("Mkt_Val_Land", "Mkt_Val_Structure"),
          "Horry": ("MarketLand", "MarketImprv")}
#: Horry's PIN is numeric: a quoted list against it is a query error
QUERY_FIELDS = {"Horry": ["PINtext", "TMS"]}
BATCH = 40
ANSWERS = "sc_value_split_layer.jsonl"


def num(v) -> float | None:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def spellings(pid: str) -> set[str]:
    bare = "".join(c for c in pid if c.isalnum()).upper()
    out = {pid.strip(), bare}
    if len(bare) == 10 and bare[0] == "R" and bare[1:].isdigit():      # Richland: R18000-03-66
        out.add(f"{bare[:6]}-{bare[6:8]}-{bare[8:]}")
    return {s for s in out if s and "'" not in s}


def wanted_keys(pid: str) -> set[str]:
    return {k for k, _ in pc._lookup_candidates(pid)} | {pc._norm_id(pid)}


def land_bldg(feats: list[dict], county: str) -> tuple[float | None, float | None] | None:
    """One (land, building) from every feature of the parcel; None when they disagree or are blank."""
    lf_, bf = FIELDS[county]
    pairs = {(num(f.get(lf_)), num(f.get(bf))) for f in feats}
    pairs.discard((None, None))
    return pairs.pop() if len(pairs) == 1 else None


def fetch(todo: dict[str, list[str]], path: Path, client=None) -> int:
    """{county: [parcel id as the row spells it]}; appends one answer line per id asked."""
    done = set()
    if path.is_file():
        done = {(e["county"], e["id"]) for e in map(json.loads, open(path))}
    today = datetime.now(timezone.utc).date().isoformat()
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a") as out, (client or httpx.Client(headers=fpp.UA)) as c:
        src = fpp.Source(c)
        for county, pids in sorted(todo.items()):
            cfg = pc.resolve_layer_cfg(county, "SC") or {}
            ids = sorted({p for p in pids if (county, pc._norm_id(p)) not in done})
            if not ids or "/query" not in cfg.get("url", ""):
                continue
            try:
                for i in range(0, len(ids), BATCH):
                    part = ids[i:i + BATCH]
                    quoted = ",".join(f"'{s}'" for s in sorted({s for p in part for s in spellings(p)}))
                    body = src.query(cfg["url"], {
                        "where": " OR ".join(f"{f} IN ({quoted})"
                                             for f in QUERY_FIELDS.get(county, cfg["id_fields"])),
                        "outFields": ",".join([*cfg["id_fields"], *FIELDS[county]]),
                        "returnGeometry": "false"})
                    if "features" not in body or body.get("exceededTransferLimit"):
                        continue  # not asked: a later run asks again
                    got = defaultdict(list)
                    for f in body["features"]:
                        a = f.get("attributes") or {}
                        for k in {pc._norm_id(a.get(x)) for x in cfg["id_fields"]} - {""}:
                            got[k].append(a)
                    for p in part:
                        keys = wanted_keys(p)
                        feats = [a for k in keys for a in got.get(k, [])]
                        out.write(json.dumps({"county": county, "id": pc._norm_id(p),
                                              "pair": land_bldg(feats, county), "found": bool(feats),
                                              "at": today}) + "\n")
                    out.flush()
            except fpp.Rest as exc:
                print(f"SC {county}: {exc}", flush=True)
        return src.requests


def entry(r: dict, ans: dict, total: float | None) -> tuple[dict | None, str]:
    """(plan line, outcome) for one row and its layer answer."""
    if not ans.get("found"):
        return None, "parcel not in the county layer"
    if not ans.get("pair"):
        return None, "layer publishes no single land/building pair"
    land, bldg = ans["pair"]
    rec = {"property_kind": r.get("property_kind"), "market_value": r.get("market_value"),
           "year_built": r.get("year_built")}
    split = value_split(rec, cache={"land_value": land, "improvement_value": bldg, "market_value": total},
                        totals=())
    if not split:
        return None, "layer figures blank or not reconciled with the county total"
    source = f"{r['county'].title()} County parcel layer"
    return ({"id": r["id"], "key": r["dedupe_key"], "owner": r["owner_name"],
             "fills": {"value_split": dict(split, source=source)}, "src": {}, "why": {}}, "planned")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--board", default=str(REPO / "board.db"))
    ap.add_argument("--data", default=str(REPO / "data"))
    ap.add_argument("--out", required=True)
    ap.add_argument("--offline", action="store_true")
    a = ap.parse_args(argv)
    data = Path(a.data)
    pc.CACHE_DIR = data / "parcel_cache"
    ro = sqlite3.connect(f"file:{a.board}?mode=ro", uri=True)
    rows = lf.read_rows(ro)
    susp = lf.suspicious_keys(ro)
    by_county = {c.lower(): c for c in FIELDS}
    mine = []
    for r in rows:
        county = by_county.get(r["county"].lower())
        if r["state"] != "SC" or r["tier"] == "other" or not county or lf.parcel_block(r, susp):
            continue
        has = ro.execute("select json_extract(doc,'$.raw.value_split') from listings where id=?",
                         (r["id"],)).fetchone()[0]
        if not has:
            mine.append((county, r))
    todo: dict[str, list[str]] = defaultdict(list)
    for county, r in mine:
        todo[county].append(str(r["parcel_id"]).strip())
    answers_file = data / ANSWERS
    if not a.offline:
        print(f"layer requests: {fetch(todo, answers_file):,}", flush=True)
    answers = {}
    if answers_file.is_file():
        answers = {(e["county"], e["id"]): e for e in map(json.loads, open(answers_file))}
    n: Counter = Counter()
    with open(a.out, "w") as f:
        for county, r in mine:
            ans = answers.get((county, pc._norm_id(r["parcel_id"])))
            if ans is None:
                n[f"{county}: not asked"] += 1
                continue
            try:
                held = pc.lookup(county, r["parcel_id"], "SC") or {}
            except Exception:  # noqa: BLE001 - one bad cache must not stop the run
                held = {}
            line, outcome = entry(r, ans, held.get("market_value"))
            n[f"{county}: {outcome}"] += 1
            if line:
                f.write(json.dumps(line) + "\n")
    print(json.dumps(dict(sorted(n.items())), indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
