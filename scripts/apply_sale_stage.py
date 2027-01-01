"""raw.foreclosure_stage and raw.sale_followup from facts already on each row (sale_stage.py).

Additive: no score, tier or identity field changes. No court or county request.

  scripts/apply_sale_stage.py                 # dry run: counts; plan and follow-up queue in data/
  scripts/apply_sale_stage.py --apply         # board lock, undo file first, write by row id
  scripts/apply_sale_stage.py --undo FILE
  scripts/apply_sale_stage.py --sample 25     # print lis pendens samples for a hand check

Re-run before each publish: only rows whose block changed (as_of alone is not a change) are
written, and a block that no longer applies is removed."""
from __future__ import annotations

import argparse
import json
import random
import re
import sqlite3
from collections import Counter
from datetime import date, datetime

from _data_items import ROOT, ro

from foreclosure_scraper import board_db, sale_stage as S

KEYS = ("foreclosure_stage", "sale_followup")


def _same(a, b) -> bool:
    if a is None or b is None:
        return a is b
    return {k: v for k, v in a.items() if k != "as_of"} == {k: v for k, v in b.items() if k != "as_of"}


def build(con, today: date):
    plan, counts, queue, lis, unsupported = {}, Counter(), [], [], []
    for lid, key, county, doc in con.execute("select id,dedupe_key,county,doc from listings"):
        row = json.loads(doc)
        row.setdefault("county", county)
        raw = row.get("raw") if isinstance(row.get("raw"), dict) else {}
        stage = S.stage_of(row, today)
        follow = S.followup_of(row, today, stage)
        new = {"foreclosure_stage": stage, "sale_followup": follow}
        if stage and stage["stage"] and S.is_aggregator(row) and not S.aggregator_evidence(row, today):
            raise AssertionError(f"stage without evidence on aggregator row id={lid}")
        if S.county_flag(row) is False:
            unsupported.append({"id": lid, "dedupe_key": key, "county": county,
                                "source": row.get("source")})
        if not follow and row.get("state") == "SC" and S.paid_before_sale_dropped(row, today, stage):
            counts["followup dropped: SC tax paid before the sale"] += 1
        if stage:
            counts[f"stage: {stage['stage'] or 'none (' + stage.get('reason', '') + ')'}"] += 1
            counts["pre-foreclosure labelled"] += stage["pre_foreclosure"]
            counts["stage with a date" if stage["date"] else "stage block without a date"] += 1
            if row.get("listing_type") == "lis_pendens":
                counts[f"lis pendens suit_kind: {stage['suit_kind']}"] += 1
                lis.append((lid, row, stage))
        if follow:
            counts[f"followup: {follow['status']} | {follow['why']}"] += 1
            queue.append({"id": lid, "dedupe_key": key, "state": row.get("state"),
                          "county": county, "source": row.get("source"), **follow})
        if any(not _same(raw.get(k), new[k]) for k in KEYS):
            plan[lid] = {"key": key,
                         "raw": {k: new[k] for k in KEYS if not _same(raw.get(k), new[k])},
                         "old": {k: raw.get(k) for k in KEYS if not _same(raw.get(k), new[k])}}
    return plan, counts, queue, lis, unsupported


def _write(patches, note):
    from foreclosure_scraper.web_artifact import patch_rows_by_id
    print(patch_rows_by_id(patches, {"notes": note}, str(ROOT / "docs")))


def apply(plan, undo_path):
    from foreclosure_scraper.web_artifact import board_lock
    with board_lock(str(ROOT), owner="sale_stage", wait=2400, poll=10, exclusive=True), open(undo_path, "x") as u:
        for lid, p in plan.items():
            u.write(json.dumps({"id": lid, "key": p["key"], "old": p["old"]}) + "\n")
        u.flush()
        _write({i: {"_expect_key": p["key"],
                    "raw": {k: board_db.DELETE_RAW_FIELD if v is None else v
                            for k, v in p["raw"].items()}} for i, p in plan.items()}, "sale_stage")


def undo(path):
    from foreclosure_scraper.web_artifact import board_lock
    with board_lock(str(ROOT), owner="sale_stage_undo", wait=2400, poll=10, exclusive=True):
        con, patches = ro(), {}
        for line in open(path):
            e = json.loads(line)
            r = con.execute("select dedupe_key from listings where id=?", (e["id"],)).fetchone()
            if r and r[0] == e["key"]:
                patches[e["id"]] = {"_expect_key": r[0], "raw": {
                    k: board_db.DELETE_RAW_FIELD if v is None else v for k, v in e["old"].items()}}
        _write(patches, "sale_stage undo")


def show_sample(lis, n):
    """Printed, never stored: row text can name people and the repo is public."""
    random.seed(7)
    by = {}
    for item in lis:
        by.setdefault(item[2]["suit_kind"], []).append(item)
    for kind, items in sorted(by.items()):
        for lid, row, st in random.sample(items, min(len(items), max(2, n * len(items) // len(lis)))):
            text = re.sub(r"\s+", " ", S._text(row, row.get("raw") or {}))[:220]
            print(f"[{kind} | {st['stage']} | {st['suit_basis']}] id={lid} "
                  f"pl={str(row.get('plaintiff'))[:50]!r} {text}")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--undo", metavar="FILE")
    ap.add_argument("--sample", type=int, default=0)
    ap.add_argument("--today", help="YYYY-MM-DD (default today)")
    ap.add_argument("--db", help="read another board.db (dry run only)")
    a = ap.parse_args()
    if a.db and (a.apply or a.undo):
        ap.error("--db is for a dry run only")
    if a.undo:
        undo(a.undo)
        return 0
    today = date.fromisoformat(a.today) if a.today else date.today()
    con = sqlite3.connect(f"file:{a.db}?mode=ro", uri=True, timeout=60) if a.db else ro()
    plan, counts, queue, lis, unsupported = build(con, today)
    if a.sample:
        show_sample(lis, a.sample)
    for k, v in sorted(counts.items()):
        print(f"{v:>8,}  {k}")
    print(f"{len(plan):,} rows would be written; {len(queue):,} rows in the follow-up queue")
    (ROOT / "data").mkdir(exist_ok=True)
    qpath = ROOT / "data" / f"sale_followup_queue_{today}.jsonl"
    qpath.write_text("".join(json.dumps(q) + "\n" for q in sorted(queue, key=lambda q: q["sale_date"],
                                                                  reverse=True)))
    print("follow-up queue:", qpath)
    upath = ROOT / "data" / f"sale_stage_unsupported_flags_{today}.jsonl"
    upath.write_text("".join(json.dumps(u) + "\n" for u in unsupported))
    print(f"{len(unsupported):,} rows carry a county foreclosure flag their own county block does "
          f"not back (not counted): {upath}")
    for k, v in Counter(str(u["source"]) for u in unsupported).most_common():
        print(f"{v:>8,}  unsupported flag: {k}")
    if a.apply:
        (ROOT / "data" / "undo").mkdir(exist_ok=True)
        path = ROOT / "data" / "undo" / f"sale_stage_{datetime.now():%Y%m%dT%H%M%S}.jsonl"
        apply(plan, path)
        print("undo file:", path)
    else:
        print("dry run: board not written")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
