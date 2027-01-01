#!/usr/bin/env python3
"""Rule 57: run the second checks on every name-only match and record the outcome
(raw['name_check'], src/foreclosure_scraper/name_checks.py). The scorer drops what was not
confirmed at the next re-score; nothing is deleted and no score is written here.

  scripts/apply_name_checks.py                    # dry run: counts, tier effect, plan in data/
  scripts/apply_name_checks.py --apply --plan F   # board lock, undo file first, write by row id
  scripts/apply_name_checks.py --undo FILE

--out DIR writes the dry-run plan there instead of data/.

--root DIR reads board.db and data/parcel_cache from another checkout (dry run only)."""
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

from foreclosure_scraper import board_db, name_checks, parcel_cache  # noqa: E402
from foreclosure_scraper.distress_score import _collect, _score_group  # noqa: E402
from foreclosure_scraper.models import Listing  # noqa: E402

#: only a row carrying one of these can hold a name-based signal (distress_score evidence rules)
PREFILTER = ("resolved_from_name", "lis_pendens_resolution", '"probate"', '"obituary',
             '"bankruptcy"', '"divorce"', "nc_ecourts", "estate_lead", "lien_claim",
             "divorce_notice", '"name_check"')


def name_signals(li: Listing, today: date) -> list[str]:
    col = _collect(li, None, today)
    return sorted({n for n, _c, _w, e in (*col.signals, *col.year_gated)
                   if e in ("name_joined", "name_only") or n in col.name_matched})


def _same(a, b) -> bool:
    if a is None or b is None:
        return a is b
    return {k: v for k, v in a.items() if k != "as_of"} == {k: v for k, v in b.items() if k != "as_of"}


def _ro(root: Path):
    return sqlite3.connect(f"file:{root / 'board.db'}?mode=ro", uri=True, timeout=60)


def build(con, today: date):
    plan, counts, moves = [], Counter(), Counter()
    q = "select id,dedupe_key,doc from listings where " + " or ".join("instr(doc,?)>0" for _ in PREFILTER)
    for lid, key, doc in con.execute(q, PREFILTER):
        row = json.loads(doc)
        raw = row.get("raw") if isinstance(row.get("raw"), dict) else {}
        old = raw.pop("name_check", None)
        row["raw"] = raw
        try:
            li = Listing.model_validate(row)
            sigs = name_signals(li, today)
        except Exception:  # noqa: BLE001
            counts["rows the scorer could not read"] += 1
            continue
        parcel = None
        if sigs and row.get("parcel_id") and row.get("county"):
            parcel = parcel_cache.lookup(row["county"], row["parcel_id"], row.get("state"))
        new = name_checks.check(row, sigs, parcel, today)
        if new:
            ds = raw.get("distress_stack") or {}
            stored = ds.get("tier") if ds.get("tier") in ("HOT", "WARM") else "other"
            counts["rows with a name-only match"] += 1
            counts[f"rows with a name-only match, {stored} now"] += 1
            no = new.get("not_confirmed") or []
            counts["rows: every match confirmed" if not no else
                   "rows: not confirmed" if not new.get("confirmed") else "rows: partly confirmed"] += 1
            for s, how in (new.get("confirmed") or {}).items():
                counts[f"confirmed | {s} | {how}"] += 1
            for s in no:
                counts[f"not confirmed | {s} | {'no property on the row' if new.get('why') else 'checks failed'}"] += 1
            if no:
                before = _score_group([li], {}, today)
                after = _score_group([Listing.model_validate(dict(row, raw=dict(raw, name_check=new)))],
                                     {}, today)
                if before.get("tier") != after.get("tier"):
                    moves[f"tier {before.get('tier')} -> {after.get('tier')}"] += 1
                    moves[f"stored {stored}: {before.get('tier')} -> {after.get('tier')}"] += 1
                if (before.get("score") or 0) > 0 and not (after.get("score") or 0):
                    moves["scored -> unscored"] += 1
        if not _same(old, new):
            plan.append({"id": lid, "key": key, "new": new, "old": old})
    return plan, counts, moves


def _write(entries, field: str, root: Path, note: str) -> None:
    from foreclosure_scraper.web_artifact import patch_rows_by_id
    patches = {e["id"]: {"_expect_key": e["key"], "raw": {
        "name_check": board_db.DELETE_RAW_FIELD if e[field] is None else e[field]}} for e in entries}
    print(patch_rows_by_id(patches, {"notes": note}, str(root / "docs")))


def _current(entries) -> list:
    """Entries whose row id still carries the dedupe_key the plan was built on."""
    con, out = _ro(ROOT), []
    for e in entries:
        r = con.execute("select dedupe_key from listings where id=?", (e["id"],)).fetchone()
        if r and r[0] == e["key"]:
            out.append(e)
    print(f"{len(entries) - len(out):,} plan rows skipped: id no longer holds the same row")
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--plan", metavar="FILE")
    ap.add_argument("--undo", metavar="FILE")
    ap.add_argument("--root", default=str(ROOT))
    ap.add_argument("--out", metavar="DIR", default=str(ROOT / "data"),
                    help="where the dry run writes its plan")
    ap.add_argument("--today", help="YYYY-MM-DD (default today)")
    a = ap.parse_args()
    root = Path(a.root)
    if (a.apply or a.undo) and root != ROOT:
        ap.error("--root is for a dry run only")
    if a.apply or a.undo:
        if a.apply and not a.plan:
            ap.error("--apply needs --plan FILE (written by the dry run)")
        from foreclosure_scraper.web_artifact import board_lock
        with board_lock(str(ROOT), owner="name_checks", wait=2400, poll=10, exclusive=True):
            if a.undo:
                _write(_current([json.loads(x) for x in open(a.undo)]), "old", ROOT, "name_check undo")
                return 0
            entries = _current([json.loads(x) for x in open(a.plan)])
            (ROOT / "data" / "undo").mkdir(parents=True, exist_ok=True)
            path = ROOT / "data" / "undo" / f"name_check_{datetime.now():%Y%m%dT%H%M%S}.jsonl"
            with open(path, "x") as u:
                u.writelines(json.dumps({"id": e["id"], "key": e["key"], "old": e["old"]}) + "\n"
                             for e in entries)
            _write(entries, "new", ROOT, "name_check")
            print(f"{len(entries):,} rows written; undo file: {path}")
        return 0
    today = date.fromisoformat(a.today) if a.today else date.today()
    parcel_cache.CACHE_DIR = root / "data" / "parcel_cache"
    plan, counts, moves = build(_ro(root), today)
    for k, v in sorted(counts.items()) + sorted(moves.items()):
        print(f"{v:>8,}  {k}")
    Path(a.out).mkdir(parents=True, exist_ok=True)
    path = Path(a.out) / f"name_check_plan_{today}.jsonl"
    path.write_text("".join(json.dumps(e) + "\n" for e in plan))
    print(f"{len(plan):,} rows in the plan: {path}")
    print("dry run: board not written")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
