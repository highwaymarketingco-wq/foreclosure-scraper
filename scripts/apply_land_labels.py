"""Write the land_labels.py facts onto the board (burndown R14, R29, R33, R24). No network.

  scripts/apply_land_labels.py                       # dry run: counts, plan saved to data/
  scripts/apply_land_labels.py --db PATH --data-dir DIR   # dry run from a worktree
  scripts/apply_land_labels.py --apply --plan FILE   # board lock, undo file first, by row id
  scripts/apply_land_labels.py --undo FILE

Only the raw keys in land_labels (and the landlocked caution) change; no identity field, score
or tier. A row whose dedupe_key no longer matches the plan is skipped. The plan and undo files
hold internal values (person cautions): data/ only, never published or committed.
Road-frontage answers from scripts/road_frontage.py (data/road_frontage.jsonl) are folded in.
Also writes data/deed_out_search_queue_<date>.jsonl: HOT/WARM rows with no register search.
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from collections import Counter
from datetime import date, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
from foreclosure_scraper import land_labels as L  # noqa: E402
from foreclosure_scraper import parcel_cache  # noqa: E402
from _dq_common import norm_county  # noqa: E402
import apply_deed_out_records as R24  # noqa: E402

BATCH = 10_000
TODAY = date.today()


def ro(db):
    return sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=60)


def rows(con):
    last = 0
    while True:
        got = con.execute("select id,dedupe_key,doc from listings where id>? order by id limit ?",
                          (last, BATCH)).fetchall()
        if not got:
            return
        yield from got
        last = got[-1][0]


def load_frontage(path: Path) -> dict:
    out = {}
    if path.is_file():
        for line in open(path):
            e = json.loads(line)
            out[(e["county"], e["parcel_id"])] = e
    return out


def cutoffs_of(con) -> dict:
    bal: dict = {}
    for _lid, _key, doc in rows(con):
        rec = json.loads(doc)
        v = L.tax_balance(rec.get("raw") or {})
        if v:
            bal.setdefault((rec.get("state"), rec.get("county")), []).append(v)
    return L.arrears_cutoffs(bal)


def cache_row(rec: dict) -> dict | None:
    county, pid = rec.get("county"), rec.get("parcel_id")
    if not county or not pid:
        return None
    try:
        return parcel_cache.lookup(county, pid, rec.get("state"))
    except (ValueError, sqlite3.Error):
        return None


def layer_key(rec: dict) -> tuple:
    return (rec.get("state"), norm_county(rec.get("county") or ""),
            parcel_cache._norm_id(rec.get("parcel_id") or ""))


def tally(counts: Counter, rec: dict, patch: dict) -> None:
    raw = rec.get("raw") or {}
    hw = L.hot_warm(raw)
    for k, v in patch.items():
        counts[f"{k}: rows"] += 1
        counts[f"{k}: HOT/WARM rows"] += hw
    v = patch.get("value_split")
    if v:
        counts["value_split: both halves"] += v["land_value"] is not None and v["building_value"] is not None
        counts[f"value_split source: {v['source']}"] += 1
    for k, f in (("road_access", "access"), ("deed_out", "status"), ("county_size", "tier")):
        if patch.get(k):
            counts[f"{k} = {patch[k][f]}"] += 1
    c = patch.get("code_problems")
    if c:
        counts["code_problems: " + ("unknown" if c["open"] is None else
                                    "0 open" if c["open"] == 0 else "open")] += 1
    for name in (patch.get("competition_labels") or {}).get("reasons") or ():
        counts["competition: " + name.split(" (")[0]] += 1
    for name in (patch.get("person_cautions") or {}).get("cautions") or ():
        counts[f"person caution: {name}"] += 1


def build(a) -> int:
    data = Path(a.data_dir)
    parcel_cache.CACHE_DIR = data / "parcel_cache"
    bands = L.load_county_bands(data / "census" / "nc_sc_county_population_2024.csv")
    frontage = load_frontage(data / "road_frontage.jsonl")
    layers = L.layer_totals(data / "parcel_points.jsonl")
    con = ro(a.db)
    cutoffs = cutoffs_of(con)
    sales = R24.sales_index(con)          # county sale records that name both parties (R24)
    out = Path(a.plan or ROOT / "data" / f"land_labels_plan_{TODAY}.jsonl")
    queue = out.with_name(f"deed_out_search_queue_{TODAY}.jsonl")
    out.parent.mkdir(parents=True, exist_ok=True)
    counts: Counter = Counter()
    n = total = 0
    with open(out, "w") as f, open(queue, "w") as q:
        for lid, key, doc in rows(con):
            total += 1
            rec = json.loads(doc)
            county = R24.county_record(rec)
            patch = L.row_patch(rec, bands=bands, cutoffs=cutoffs, today=TODAY,
                                cache=cache_row(rec), totals=(layers.get(layer_key(rec)),),
                                county=county[0], county_as_of=county[1],
                                sales=sales.get(R24.parcel_key(rec.get("county"), rec.get("parcel_id"),
                                                               rec.get("state"))),
                                frontage=frontage.get((rec.get("county"), rec.get("parcel_id"))))
            dead = patch.get("deed_out") or (rec.get("raw") or {}).get("deed_out") or {}
            if L.hot_warm(rec.get("raw") or {}) and dead.get("status") == "unknown":
                q.write(json.dumps({"id": lid, "key": key, "state": rec.get("state"),
                                    "county": rec.get("county")}) + "\n")
                counts["deed_out: queued for a register search (HOT/WARM)"] += 1
            if not patch:
                continue
            n += 1
            tally(counts, rec, patch)
            line = {"id": lid, "key": key, "raw": patch}
            if "deed_out" in patch:              # the apply skips it if the row's has changed since
                line["seen_deed_out"] = (rec.get("raw") or {}).get("deed_out")
            f.write(json.dumps(line) + "\n")
    for k, v in sorted(counts.items()):
        print(f"{v:>9,}  {k}")
    print(f"{n:,} of {total:,} rows would be written (dry run); plan: {out}")
    return 0


def plan_batches(path):
    batch = []
    with open(path) as fh:
        for line in fh:
            batch.append(json.loads(line))
            if len(batch) >= BATCH:
                yield batch
                batch = []
    if batch:
        yield batch


def _write(patches: dict, note: str) -> Counter:
    from foreclosure_scraper.web_artifact import patch_rows_by_id
    res = patch_rows_by_id(patches, {"notes": note}, str(ROOT / "docs"))
    return Counter({k: int(res.get(k) or 0) for k in ("applied", "stale", "not_found")})


def apply(a) -> int:
    from foreclosure_scraper.web_artifact import board_lock
    if not a.plan:
        raise SystemExit("--apply needs --plan FILE (run the dry run first)")
    (ROOT / "data" / "undo").mkdir(parents=True, exist_ok=True)
    undo_path = ROOT / "data" / "undo" / f"land_labels_{datetime.now():%Y%m%dT%H%M%S}.jsonl"
    total: Counter = Counter()
    with board_lock(str(ROOT), owner="land_labels", wait=2400, poll=10,
                    exclusive=True), open(undo_path, "x") as u:
        con = ro(ROOT / "board.db")
        for batch in plan_batches(a.plan):
            patches = {}
            for e in batch:
                r = con.execute("select dedupe_key,doc from listings where id=?",
                                (e["id"],)).fetchone()
                if not r or r[0] != e["key"]:
                    total["stale or gone"] += 1
                    continue
                raw = json.loads(r[1]).get("raw") or {}
                new = dict(e["raw"])
                if raw.get("value_split") and new.pop("value_split", None) is not None:
                    total["value_split kept: the row has one now"] += 1
                if "seen_deed_out" in e and raw.get("deed_out") != e["seen_deed_out"] \
                        and new.pop("deed_out", None) is not None:
                    total["deed_out kept: changed since the plan"] += 1
                if not new:
                    continue
                u.write(json.dumps({"id": e["id"], "key": e["key"], "new": new,
                                    "old": {k: raw.get(k) for k in new}}) + "\n")
                patches[e["id"]] = {"_expect_key": e["key"], "raw": new}
            u.flush()
            if patches:
                total += _write(patches, "land_labels")
    print(dict(total))
    print("undo file:", undo_path)
    return 0


def undo(a) -> int:
    from foreclosure_scraper.board_db import DELETE_RAW_FIELD
    from foreclosure_scraper.web_artifact import board_lock
    total: Counter = Counter()
    with board_lock(str(ROOT), owner="land_labels_undo", wait=2400, poll=10,
                    exclusive=True):
        con = ro(ROOT / "board.db")
        for batch in plan_batches(a.undo):
            patches = {}
            for e in batch:
                r = con.execute("select dedupe_key,doc from listings where id=?", (e["id"],)).fetchone()
                if not r or r[0] != e["key"]:
                    total["left: row gone or key changed"] += 1
                    continue
                raw = json.loads(r[1]).get("raw") or {}
                # only a key that still holds what the apply wrote is put back
                back = {k: DELETE_RAW_FIELD if v is None else v
                        for k, v in e["old"].items() if "new" not in e or raw.get(k) == e["new"].get(k)}
                if len(back) < len(e["old"]):
                    total["left: value changed since the apply"] += 1
                if back:
                    patches[e["id"]] = {"_expect_key": e["key"], "raw": back}
            if patches:
                total += _write(patches, "land_labels undo")
    print(dict(total))
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--plan", help="plan file to write (dry run) or apply")
    ap.add_argument("--undo", metavar="FILE")
    ap.add_argument("--db", default=str(ROOT / "board.db"), help="board to read (dry run only)")
    ap.add_argument("--data-dir", default=str(ROOT / "data"))
    a = ap.parse_args()
    if (a.apply or a.undo) and Path(a.db).resolve() != (ROOT / "board.db").resolve():
        ap.error("--db is for a dry run only")
    if a.undo:
        return undo(a)
    return apply(a) if a.apply else build(a)


if __name__ == "__main__":
    raise SystemExit(main())
