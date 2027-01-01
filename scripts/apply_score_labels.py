#!/usr/bin/env python3
"""Stored fields that a later rule left behind (R18, R21, R41, R43). Dry run unless --apply.

  R21  raw.call_ready was stamped before lien-filing phones were relabelled: recompute it where the
       stored phone link differs from what call_ready.phone_fact reads on the row now.
  R41  raw.calc with a rehab figure and no rehab_basis (computed before the basis was recorded):
       record "observed:<source>" only where a sourced condition gives the stored tier, else
       "assumed:<why>". HOT and WARM rows; --all-tiers for the rest. No figure is changed.
  R43  a row with no county and no reason: raw.county_unknown says why.
  R18  nothing is written here. The ids of WARM Charlotte rows whose case the city shows closed go
       to --r18-ids, for: scripts/score_board_streaming.py --only-ids FILE [--apply]

Rows are streamed from the board database; writes go by row id, checked against the key read
beside it, under the board lock, after the old values are appended to an undo file.

  python scripts/apply_score_labels.py [--only r21,r41,r43] [--r18-ids FILE]
  python scripts/apply_score_labels.py --apply
  python scripts/apply_score_labels.py --restore UNDO.jsonl [--apply]
"""
from __future__ import annotations

import argparse
import copy
import json
import sys
import time
from collections import Counter
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import score_board_streaming as S  # noqa: E402  (puts this checkout's src on the path)

from foreclosure_scraper import board_db  # noqa: E402
from foreclosure_scraper.call_ready import call_ready, phone_fact  # noqa: E402
from foreclosure_scraper.valuation.calc import _condition_to_tier  # noqa: E402
from foreclosure_scraper.web_artifact import board_lock, patch_rows_by_id  # noqa: E402

CHARLOTTE = "city_websites.charlotte_open_data"
ITEMS = ("r21", "r41", "r43")


def rehab_basis(rec: dict, calc: dict) -> str:
    """The basis to record for a stored rehab figure that has none."""
    if any(str(n).startswith("Rehab from Vision photos") for n in calc.get("notes") or []):
        return "observed:vision"
    li = S.hydrate(rec)
    if li is None:
        return "assumed:earlier-run"
    tier, basis = _condition_to_tier(li)
    # a basis read today explains the stored figure only if it gives the stored tier
    return basis if tier == calc.get("rehab_tier") else "assumed:earlier-run"


def changes(rec: dict, today: date, items: set, all_tiers: bool) -> tuple[dict, dict, list]:
    """(raw update, old values, what) for one row."""
    raw = rec.get("raw") if isinstance(rec.get("raw"), dict) else {}
    upd, old, what = {}, {}, []
    tier = (raw.get("distress_stack") or {}).get("tier")
    cr = raw.get("call_ready")
    if "r21" in items and isinstance(cr, dict) and cr.get("phone"):
        if phone_fact(rec).get("link") != cr.get("phone"):
            new = call_ready(rec, today)
            if "error" not in new:
                upd["call_ready"], old["call_ready"] = new, cr
                what.append(f"R21 call_ready: phone {cr.get('phone')} -> {new.get('phone')}, "
                            f"tier {cr.get('tier')} -> {new.get('tier')}")
    calc = raw.get("calc")
    if ("r41" in items and isinstance(calc, dict) and calc.get("rehab_expected")
            and not calc.get("rehab_basis") and (all_tiers or tier in ("HOT", "WARM"))):
        basis = rehab_basis(copy.deepcopy(rec), calc)
        upd["calc"], old["calc"] = {**calc, "rehab_basis": basis}, calc
        what.append(f"R41 rehab_basis: {basis}")
    county = str(rec.get("county") or "").strip()
    if "r43" in items and not county and not raw.get("county_unknown"):
        upd["county_unknown"] = "unknown: the source states no county and no field on the row gives one"
        old["county_unknown"] = None
        what.append("R43 county_unknown")
    return upd, old, what


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--only", default=",".join(ITEMS))
    ap.add_argument("--all-tiers", action="store_true")
    ap.add_argument("--r18-ids", default="")
    ap.add_argument("--docs-dir", default="", help="the docs/ directory the board database was imported from")
    ap.add_argument("--restore", default="")
    args = ap.parse_args(argv)
    docs = Path(args.docs_dir).resolve() if args.docs_dir else S.REPO / "docs"
    if args.restore:
        return S.restore(args.restore, docs, args.apply)
    if not board_db.enabled():
        print("REFUSED: set BOARD_DB to the board database.")
        return 2
    if args.apply and not board_db.routes(docs):
        print(f"REFUSED: the board database is not the one imported from {docs}; pass --docs-dir.")
        return 2
    items = {x.strip() for x in args.only.split(",") if x.strip()}
    today = date.today()
    conn = S.open_board(False)
    shared = board_db._Shared(conn)
    c, r18 = Counter(), []
    patches, undo = {}, []
    last = 0
    while True:
        rows = conn.execute("SELECT id, dedupe_key, doc, shared_refs FROM listings WHERE id > ? "
                            "ORDER BY id LIMIT 2000", (last,)).fetchall()
        if not rows:
            break
        last = rows[-1][0]
        for lid, key, doc, refs in rows:
            rec = shared.inflate(json.loads(doc), refs)
            raw = rec.get("raw") if isinstance(rec.get("raw"), dict) else {}
            if (rec.get("source") == CHARLOTTE and (raw.get("distress_stack") or {}).get("tier") == "WARM"
                    and any(v.get("verifier") == "code_enforcement_charlotte" and v.get("verdict") in ("stale", "refuted")
                            for v in raw.get("verification") or [] if isinstance(v, dict))):
                r18.append(lid)
            upd, old, what = changes(rec, today, items, args.all_tiers)
            if upd:
                c.update(what)
                patches[lid] = {"_expect_key": key, "raw": upd}
                undo.append({"id": lid, "key": key, "raw": old})
    conn.close()
    c["R18 WARM rows with a closed or missing Charlotte case (ids for the scorer)"] = len(r18)
    for k in sorted(c):
        print(f"  {k}: {c[k]:,}")
    if args.r18_ids:
        Path(args.r18_ids).write_text(json.dumps(r18))
    print(f"rows to write: {len(patches):,}")
    if not args.apply:
        print("checked:", dict(S.check_ids(patches)))
        print("DRY RUN: nothing written.")
        return 0
    if not patches:
        return 0
    S.UNDO_DIR.mkdir(parents=True, exist_ok=True)
    undo_path = S.UNDO_DIR / f"apply_score_labels_{time.strftime('%Y%m%dT%H%M%S')}.jsonl"
    with open(undo_path, "w") as fh:
        for u in undo:
            fh.write(json.dumps(u, default=str) + "\n")
    with board_lock(docs.parent, owner="apply_score_labels", wait=1800, poll=10, exclusive=True):
        res = patch_rows_by_id(patches, {"apply_score_labels": f"{len(patches)} ids"}, docs_dir=docs)
    print("written:", {k: res.get(k) for k in ("applied", "stale", "not_found")})
    print(f"undo file: {undo_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
