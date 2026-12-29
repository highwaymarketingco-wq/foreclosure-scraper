#!/usr/bin/env python3
"""Recompute calc, grade and strategy_fit for rows whose comps or condition_tier changed,
without loading the whole board or running the full pipeline.

WHY: comps/condition_tier reach a VM by a targeted push (push_mac_to_vm_key.py +
apply_mac_patch_on_vm.py), but calc (reads comps for ARV), grade (reads calc) and
strategy_fit (reads condition_tier) are derived from those fields at scrape time and are
never recomputed by a push. A pushed board shows fresher comps next to a stale grade until
this runs. distress_score's own market_velocity.moi dependency is NOT touched here --
scripts/score_board_streaming.py already re-scores distress_stack board-wide or on a
targeted sample and should be run for that side separately.

HOW (board database only; the board is never loaded):
  1. one light SQL pass collects the id of every row carrying a non-empty raw['comps'] or
     raw['condition_tier'] (the two fields this script's callers push) -- or, with
     --ids-file, exactly the ids named there, one id per line;
  2. ids are read back in batches of --batch-rows, hydrated into real Listing objects
     (same hydrate() as score_board_streaming.py), and re-run through
     valuation.calc.compute + valuation.grading.grade + enrichment_strategy_fit.enrich_strategy_fit;
  3. a row whose calc, grade or strategy_fit actually changed is patched by database id
     (web_artifact.patch_rows_by_id) -- never by dedupe_key, since two rows sharing a
     parcel/address key can still have their own comps and their own grade. Old values are
     appended to an undo file before any write.

Always a dry run unless --apply. Prints a grade-letter distribution (before vs after) and,
with --sample-rows, writes a JSON array of up to 20 {id, before, after} examples to
--hand-check-out for a human sanity check before the first --apply.

    python scripts/recompute_valuation_streaming.py --sample-rows 500 --hand-check-out /tmp/hc.json
    python scripts/recompute_valuation_streaming.py --apply
"""
from __future__ import annotations

import argparse
import json
import random
import shutil
import sys
import time
from collections import Counter
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))

from foreclosure_scraper import board_db  # noqa: E402
from foreclosure_scraper.enrichment_strategy_fit import enrich_strategy_fit  # noqa: E402
from foreclosure_scraper.models import Listing  # noqa: E402
from foreclosure_scraper.valuation import calc as valuation_calc  # noqa: E402
from foreclosure_scraper.valuation import grading as valuation_grading  # noqa: E402
from foreclosure_scraper.web_artifact import BoardLockBusy, board_lock, patch_rows_by_id  # noqa: E402
# Reuse score_board_streaming.py's own hydrate()/read_batch() rather than duplicating them --
# read_batch in particular has to go through board_db._Shared.inflate() for fields stored as
# shared refs, which a naive "SELECT id, doc" would silently miss.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from score_board_streaming import hydrate, read_batch  # noqa: E402

UNDO_DIR = REPO / "data" / "undo"
_SIG_FIELDS = ("state", "county", "parcel_id", "street_address", "zip_code",
               "case_number", "source_url", "listing_type")


def _dedupe_key(d: dict):
    light = Listing.model_construct(**{k: d.get(k) for k in _SIG_FIELDS})
    try:
        return light.dedupe_key()
    except Exception:  # noqa: BLE001
        return None


def _non_empty(v) -> bool:
    return v is not None and v != {} and v != [] and v != ""


def collect_candidate_ids(conn, chunk: int = 2000) -> list[int]:
    """Every row id carrying a non-empty raw['comps'] or raw['condition_tier'].

    iter_records() doesn't carry the row's database id in its yielded dict (id is only used
    internally for pagination), so this reads the same (id, doc, shared_refs) rows and
    inflates them itself, like board_db._iter_on() does, instead of using iter_records()."""
    shared = board_db._Shared(conn)
    ids: list[int] = []
    last = 0
    while True:
        rows = conn.execute("SELECT id, doc, shared_refs FROM listings WHERE id>? "
                            "ORDER BY id LIMIT ?", (last, chunk)).fetchall()
        if not rows:
            break
        for lid, doc, refs in rows:
            rec = shared.inflate(json.loads(doc), refs)
            raw = rec.get("raw") if isinstance(rec.get("raw"), dict) else {}
            if _non_empty(raw.get("comps")) or _non_empty(raw.get("condition_tier")):
                ids.append(lid)
        last = rows[-1][0]
    return ids


def recompute_one(li) -> dict:
    """{'calc':..., 'grade':..., 'strategy_fit':...} -- the three derived raw sub-fields,
    recomputed from this row's current comps/condition_tier/equity/etc."""
    out = {}
    try:
        c = valuation_calc.compute(li)
        g = valuation_grading.grade(li, c)
        out["calc"] = valuation_calc.to_dict(c)
        out["grade"] = valuation_grading.to_dict(g)
    except Exception:  # noqa: BLE001
        pass
    try:
        enrich_strategy_fit([li])
        if isinstance(li.raw, dict) and "strategy_fit" in li.raw:
            out["strategy_fit"] = li.raw["strategy_fit"]
    except Exception:  # noqa: BLE001
        pass
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--ids-file", default="", help="one row id per line; default is every row "
                     "carrying comps or condition_tier")
    ap.add_argument("--sample-rows", type=int, default=0,
                     help="score a random sample of that many candidate ids instead of all of them")
    ap.add_argument("--batch-rows", type=int, default=2000)
    ap.add_argument("--hand-check-out", default="",
                     help="write up to 20 {id, before, after} examples here as JSON")
    ap.add_argument("--min-free-gb", type=float, default=6.0)
    ap.add_argument("--docs-dir", default=str(REPO / "docs"))
    args = ap.parse_args(argv)

    docs = Path(args.docs_dir)
    # a dry run opens the database read-only: it cannot write, not even a schema statement
    conn = board_db.connect() if args.apply else board_db.connect_ro(board_db.db_path())
    t0 = time.time()

    if args.ids_file:
        ids = [int(x) for x in Path(args.ids_file).read_text().split() if x.strip()]
        print(json.dumps({"ids_from_file": len(ids)}))
    else:
        ids = collect_candidate_ids(conn)
        print(json.dumps({"candidates_with_comps_or_condition_tier": len(ids)}))

    if args.sample_rows and args.sample_rows < len(ids):
        random.seed(0)
        ids = random.sample(ids, args.sample_rows)

    grade_before, grade_after = Counter(), Counter()
    id_patches: dict[int, dict] = {}
    undo: list[dict] = []
    hand_check: list[dict] = []
    scanned = changed = failed = 0

    shared = board_db._Shared(conn)
    for lid, d in read_batch(conn, shared, ids):
        scanned += 1
        li = hydrate(d)
        if li is None:
            failed += 1
            continue
        raw = d.get("raw") if isinstance(d.get("raw"), dict) else {}
        old_calc = raw.get("calc")
        old_grade = raw.get("grade")
        old_fit = raw.get("strategy_fit")
        grade_before[(old_grade or {}).get("overall")] += 1

        new = recompute_one(li)
        new_grade = new.get("grade")
        letter_after = (new_grade if isinstance(new_grade, dict) else old_grade or {}).get("overall")
        grade_after[letter_after] += 1

        row_changed = (new.get("calc") != old_calc or new_grade != old_grade or
                       ("strategy_fit" in new and new.get("strategy_fit") != old_fit))
        if not row_changed:
            continue
        changed += 1
        key = _dedupe_key(d)
        upd = {k: v for k, v in new.items() if k in ("calc", "grade", "strategy_fit")}
        id_patches[lid] = {"_expect_key": key, "raw": upd}
        undo.append({"id": lid, "key": key,
                     "raw": {"calc": old_calc, "grade": old_grade, "strategy_fit": old_fit}})
        if len(hand_check) < 20:
            hand_check.append({"id": lid, "before": {"calc": old_calc, "grade": old_grade,
                                                      "strategy_fit": old_fit}, "after": new})

    summary = {
        "scanned": scanned, "changed": changed, "failed_to_hydrate": failed,
        "grade_distribution_before": dict(grade_before),
        "grade_distribution_after": dict(grade_after),
        "elapsed_s": round(time.time() - t0, 1),
    }
    print(json.dumps(summary))

    if args.hand_check_out and hand_check:
        Path(args.hand_check_out).write_text(json.dumps(hand_check, indent=2, default=str))
        print(json.dumps({"hand_check_written": len(hand_check), "out": args.hand_check_out}))

    if not args.apply:
        print(json.dumps({"dry_run": True, "would_apply": len(id_patches)}))
        return 0

    if not id_patches:
        return 0

    free_gb = shutil.disk_usage(REPO).free / (1024 ** 3)
    if free_gb < args.min_free_gb:
        print(json.dumps({"aborted": "disk_floor", "free_gb": round(free_gb, 2),
                           "min_free_gb": args.min_free_gb}))
        return 2

    UNDO_DIR.mkdir(parents=True, exist_ok=True)
    undo_path = UNDO_DIR / f"recompute_valuation_{time.strftime('%Y%m%dT%H%M%S')}.jsonl"
    with open(undo_path, "a") as fh:
        for u in undo:
            fh.write(json.dumps(u, default=str) + "\n")
    print(json.dumps({"undo_file": str(undo_path)}))

    try:
        with board_lock(REPO, owner="recompute_valuation_streaming", wait=1800, poll=10):
            res = patch_rows_by_id(id_patches, {"recompute_valuation_streaming": f"{len(id_patches)} ids"},
                                    docs_dir=docs)
    except BoardLockBusy as exc:
        print(json.dumps({"aborted": "board_lock_busy", "detail": str(exc)}))
        return 1

    print(json.dumps({"applied": res}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
