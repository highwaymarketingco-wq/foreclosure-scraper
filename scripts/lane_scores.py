#!/usr/bin/env python3
"""Two lane scores (foreclosure_scraper/lane_scores.py, burndown R11): side by side with the
current summed score, and, only on request, written to the board database.

    python scripts/lane_scores.py --db /path/board.db                 # dry run: counts only
    LANE_SCORES=1 python scripts/lane_scores.py --db /path/board.db --docs-dir /path/docs --apply
    python scripts/lane_scores.py --db ... --docs-dir ... --restore data/undo/lane_scores_X.jsonl [--apply]

The dry run opens the database read-only and prints counts, no names or addresses. Rows are
read one at a time and kept as small fact records; the board is never loaded. --apply needs
LANE_SCORES=1, writes raw['lane_scores'] by row id (dedupe_key checked) under the board lock,
and appends each row's old value to an undo file first. distress_stack is not touched.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import sqlite3
import sys
import time
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))
sys.path.insert(0, str(REPO / "scripts"))

from foreclosure_scraper import board_db, lane_scores  # noqa: E402
from foreclosure_scraper.lead_settings import value as setting  # noqa: E402
from score_board_streaming import check_ids, hydrate, plan, rss_mb  # noqa: E402

UNDO_DIR = REPO / "data" / "undo"
CHUNK = 5000
_TIER = {"HOT": 3, "WARM": 2, "COLD": 1, None: 0}


def open_ro() -> sqlite3.Connection:
    path = board_db.db_path()
    # a WAL database with no -wal file cannot be opened mode=ro; with none there is no writer
    extra = "" if Path(f"{path}-wal").exists() else "&immutable=1"
    return sqlite3.connect(f"file:{path}?mode=ro{extra}", uri=True)


def compute(conn, today: date):
    """(members: parcel -> [(row id, key, old lane_scores)], ranked, current: parcel ->
    (county, tier, summed score), counts)."""
    groups, key_of, _per_key, _susp = plan(conn)
    ties: dict = {}
    parcel_of = {lid: i for i, ids in enumerate(groups) for lid in ids}
    facts, members, current, c = defaultdict(list), defaultdict(list), {}, Counter()
    for lid, doc in conn.execute("SELECT id, doc FROM listings"):
        d = json.loads(doc)
        c["rows"] += 1
        pid = parcel_of.get(lid)
        li = hydrate(d)
        if li is None or pid is None:
            c["rows not readable"] += 1
            continue
        old = li.raw.get(lane_scores.RAW_KEY)
        ds = li.raw.get("distress_stack") or {}
        f = lane_scores.row_facts(li, today)
        if f is None:
            c["rows in neither lane by category (sold, unscored, footprint)"] += 1
            if old is not None:
                members[pid].append((lid, key_of[lid], old, False))
            continue
        facts[pid].append(f)
        ties[pid] = min(f["tie"], ties.get(pid, f["tie"]))
        members[pid].append((lid, key_of[lid], old, True))
        tier, score = ds.get("tier"), ds.get("score") or 0
        was = current.get(pid)
        current[pid] = (f["county"], tier if was is None or _TIER.get(tier, 0) > _TIER.get(was[1], 0) else was[1],
                        max(score, was[2]) if was else score)
    parcels = [(pid, rows[0]["county"], lane_scores.parcel_lanes(rows)) for pid, rows in facts.items()]
    return members, lane_scores.rank(parcels), current, c, ties


def summed_top(current: dict, ranked: dict, short: set, ties: dict) -> set:
    """The side-by-side yardstick: in each county, as many in-lane parcels as the lane shortlists
    hold, ordered on today's summed score."""
    want = Counter(current[p][0] for p in short)
    pools = defaultdict(list)
    for pid, (county, _tier, score) in current.items():
        if ranked.get(pid):
            pools[county].append((-score, ties[pid], pid))
    return {pid for county, pool in pools.items() for _s, _t, pid in sorted(pool)[:want[county]]}


def report(ranked: dict, current: dict, c: Counter, pct: float, ties: dict) -> dict:
    out: dict = {"shortlist_pct": pct, **c, "parcels": len(current)}
    tiers = Counter(t for _co, t, _s in current.values())
    out["current tier, parcels"] = dict(tiers)
    in_lane = Counter()
    for pid in current:
        lanes = ranked.get(pid, {})
        in_lane["both" if len(lanes) == 2 else next(iter(lanes), "neither")] += 1
    out["parcels by lane"] = dict(in_lane)
    lists = {}
    for lane in lane_scores.LANES:
        blocks = {pid: b[lane] for pid, b in ranked.items() if lane in b}
        short = {pid for pid, b in blocks.items() if b["shortlist"]}
        lists[lane] = short
        out[lane] = {
            "parcels": len(blocks),
            "ranked": sum(b["rank"] is not None for b in blocks.values()),
            "held back by reason": dict(Counter(b["exit"] for b in blocks.values() if b["rank"] is None)),
            "shortlist": len(short),
            "shortlist by current tier": dict(Counter(current[p][1] for p in short)),
            "shortlist tied with a parcel left off (same key)": _ties(blocks, current),
            "shortlist facts": _facts(blocks, short),
        }
    either = lists["dpa"] | lists["foreclosure"]
    hot = {p for p, v in current.items() if v[1] == "HOT"}
    warm = {p for p, v in current.items() if v[1] == "WARM"}
    top = summed_top(current, ranked, either, ties)
    out["side by side"] = {
        "on a shortlist (either lane)": len(either),
        "current HOT parcels": len(hot), "current HOT on a shortlist": len(hot & either),
        "current HOT in neither lane": sum(1 for p in hot if not ranked.get(p)),
        "current WARM parcels": len(warm), "current WARM on a shortlist": len(warm & either),
        "shortlisted but currently COLD": sum(1 for p in either if current[p][1] == "COLD"),
        "same count per county picked by summed score": len(top), "of those on a lane shortlist": len(top & either),
    }
    per = defaultdict(Counter)
    for pid, (county, tier, _s) in current.items():
        per[county]["parcels"] += 1
        per[county]["hot"] += tier == "HOT"
        per[county]["dpa_short"] += pid in lists["dpa"]
        per[county]["fc_short"] += pid in lists["foreclosure"]
    out["counties"] = {k: dict(v) for k, v in sorted(per.items())}
    return out


def _ties(blocks: dict, current: dict) -> int:
    edge = defaultdict(set)
    for pid, b in blocks.items():
        if b["rank"] is not None and not b["shortlist"]:
            edge[current[pid][0]].add(b["rank"])
    return sum(1 for pid, b in blocks.items() if b["shortlist"] and b["rank"] in edge[current[pid][0]])


def _facts(blocks: dict, short: set) -> dict:
    n = Counter()
    for pid in short:
        f = blocks[pid]["facts"]
        for k in ("debt", "tax", "vacant", "absentee", "pre_foreclosure", "senior_debt_risk", "stayed"):
            n[k] += bool(f.get(k))
        if "title_fact" in f:
            n["title fact " + f["title_fact"]] += 1
        n["value unknown"] += f.get("as_is") is None
        n["equity unknown"] += f.get("equity") is None
        n["under value floor"] += f.get("as_is") is not None and f["as_is"] < setting("value_floor_as_is")
        if "days_to_sale" in f:
            n["sale dated ahead"] += f["days_to_sale"] is not None
        if "years_since_death" in f:
            n["date of death known"] += f["years_since_death"] is not None
    return dict(n)


def patches_for(members: dict, ranked: dict, today: date):
    """(patches by id, undo records): only rows whose stored value changes (scored_on aside)."""
    patches, undo = {}, []
    strip = lambda v: {k: x for k, x in v.items() if k != "scored_on"} if isinstance(v, dict) else v  # noqa: E731
    for pid, rows in members.items():
        lanes = ranked.get(pid)
        new = lane_scores.block(lanes, today) if lanes else None
        for lid, key, old, in_lane in rows:
            mine = new if in_lane else None
            if strip(old) == strip(mine):
                continue
            patches[lid] = {"_expect_key": key,
                            "raw": {lane_scores.RAW_KEY: board_db.DELETE_RAW_FIELD if mine is None else mine}}
            undo.append({"id": lid, "key": key, "old": old})
    return patches, undo


def only_parcels(members: dict, ids: set) -> dict:
    """The parcels holding one of `ids`, each with all its rows."""
    return {pid: rows for pid, rows in members.items() if any(r[0] in ids for r in rows)}


def write(patches: dict, undo: list, docs: Path, undo_path: Path | None) -> Counter:
    from foreclosure_scraper.web_artifact import board_lock, patch_rows_by_id
    old = {u["id"]: u for u in undo}
    ids, total = list(patches), Counter()
    for i in range(0, len(ids), CHUNK):
        part = {lid: patches[lid] for lid in ids[i:i + CHUNK]}
        with board_lock(docs.parent, owner="lane_scores", wait=1800, poll=10):
            if undo_path:                  # old values on disk before the write
                with open(undo_path, "a") as fh:
                    for lid in part:
                        fh.write(json.dumps(old[lid]) + "\n")
            res = patch_rows_by_id(part, {"lane_scores": f"{len(part)} ids"}, docs_dir=docs)
        total.update({k: res.get(k) or 0 for k in ("applied", "stale", "not_found")})
    return total


def restore_patches(path: str) -> dict:
    first: dict = {}
    for line in open(path):
        u = json.loads(line)
        first.setdefault(u["id"], u)       # the first line for an id is its value before the run
    return {lid: {"_expect_key": u["key"], "raw": {lane_scores.RAW_KEY:
            board_db.DELETE_RAW_FIELD if u["old"] is None else u["old"]}} for lid, u in first.items()}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", default="", help="board database (else BOARD_DB or the checkout marker)")
    ap.add_argument("--docs-dir", default="", help="the docs/ directory the database was imported from")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--restore", default="")
    ap.add_argument("--only-ids", default="", help="JSON list of row ids: write only their parcels")
    ap.add_argument("--pct", type=float, default=None, help="shortlist share (default: the setting)")
    ap.add_argument("--json", default="", help="also write the report to this file")
    a = ap.parse_args(argv)
    if a.db:
        os.environ["BOARD_DB"] = a.db
    if not board_db.db_path() or not Path(board_db.db_path()).exists():
        ap.error("no board database: pass --db")
    docs = Path(a.docs_dir) if a.docs_dir else REPO / "docs"
    if a.apply and not a.restore and not lane_scores.enabled():
        ap.error(f"--apply needs {lane_scores.FLAG}=1")
    if a.apply and not board_db.routes(docs):
        ap.error("the database was not imported from this docs directory: pass --docs-dir")

    if a.restore:
        patches = restore_patches(a.restore)
        conn = open_ro()
        print("rows in the undo file:", len(patches), "| checked:", dict(check_ids(patches, conn)))
        conn.close()
        if a.apply:
            print("restored:", dict(write(patches, [], docs, None)))
        else:
            print("DRY RUN: nothing written.")
        return 0

    pct = setting("shortlist_pct") if a.pct is None else a.pct
    if a.pct is not None and a.apply:
        ap.error("--pct is for the dry run; change the setting to write another share")
    today, t0 = date.today(), time.time()
    conn = open_ro()
    members, ranked, current, c, ties = compute(conn, today)
    conn.close()
    if a.pct is not None:                  # re-cut the same order at another share
        for pid_blocks in _recut(ranked, current, pct, ties):
            pid_blocks[0]["shortlist"] = pid_blocks[1]
    out = report(ranked, current, c, pct, ties)
    counties = out.pop("counties")
    if a.only_ids:          # ranks still come from the whole county; only the write narrows
        members = only_parcels(members, {int(x) for x in json.loads(Path(a.only_ids).read_text())})
    patches, undo = patches_for(members, ranked, today)
    out["rows that would be written"] = len(patches)
    print(json.dumps(out, indent=1, default=str))
    print(f"counties: {len(counties)}; {time.time() - t0:.0f}s; peak memory {rss_mb():,.0f} MB")
    if a.json:
        Path(a.json).write_text(json.dumps({**out, "counties": counties}, indent=1, default=str))
    if not a.apply:
        print("DRY RUN: nothing written.")
        return 0
    UNDO_DIR.mkdir(parents=True, exist_ok=True)
    undo_path = UNDO_DIR / f"lane_scores_{time.strftime('%Y%m%dT%H%M%S')}.jsonl"
    print("written:", dict(write(patches, undo, docs, undo_path)), "| undo:", undo_path)
    return 0


def _recut(ranked: dict, current: dict, pct: float, ties: dict):
    pools = defaultdict(list)
    for pid, blocks in ranked.items():
        for lane, b in blocks.items():
            if b["rank"] is not None:
                pools[(lane, current[pid][0])].append((b["rank"], ties[pid], b))
    for pool in pools.values():
        pool.sort(key=lambda t: (t[0], t[1]))
        cut = math.ceil(len(pool) * pct)
        for i, (_r, _t, b) in enumerate(pool):
            yield b, i < cut


if __name__ == "__main__":
    raise SystemExit(main())
