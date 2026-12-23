"""Move raw.rod -> raw.rod_candidates on Brunswick NC rows landed name-only by
backfill_brunswick_rod.py (platform brunswick_rod_http), per parent-session decision
2026-12-23: a deed-office name search with no parcel/instrument/legal binding is not
evidence stored as fact. Writes its own undo by row id before any patch. See
docs/handoff/brunswick_rod_backfill/LANDING_PLAN.md for the original finding.
"""
import json
import sqlite3
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from foreclosure_scraper import board_db  # noqa: E402

REASON = "deed-office search by owner name, not bound"
TODAY = date.today().isoformat()
UNDO_PATH = Path("data/undo/brunswick_rod_to_candidates_undo_2026-12-23.json")
CHECKPOINT_PATH = Path("data/undo/brunswick_rod_to_candidates_checkpoint_2026-12-23.json")
BATCH = 1000


def select():
    con = sqlite3.connect("file:board.db?mode=ro", uri=True)
    con.execute("PRAGMA query_only = 1")
    rows = []
    for rid, dedupe_key, doc_s in con.execute(
        "SELECT id, dedupe_key, doc FROM listings WHERE county LIKE '%brunswick%' AND state='NC'"
    ):
        doc = json.loads(doc_s)
        raw = doc.get("raw") or {}
        rod = raw.get("rod")
        if isinstance(rod, dict) and rod.get("platform") == "brunswick_rod_http":
            rows.append((rid, dedupe_key, rod, raw.get("derivation_flags")))
    con.close()
    return rows


def write_undo(rows):
    undo = {
        "purpose": "restore raw.rod on Brunswick rows moved to raw.rod_candidates 2026-12-23",
        "entries": [
            {"id": rid, "dedupe_key": dk, "prior_rod": rod, "prior_derivation_flags": dflags}
            for rid, dk, rod, dflags in rows
        ],
    }
    UNDO_PATH.write_text(json.dumps(undo))
    return len(undo["entries"])


def main():
    rows = select()
    n = len(rows)
    print(f"selected {n} rows")
    written = write_undo(rows)
    assert written == n, f"undo count {written} != selected {n}"
    print(f"undo written: {UNDO_PATH} ({written} entries)")

    applied_total = 0
    stale_total = 0
    not_found_total = 0
    for i in range(0, n, BATCH):
        chunk = rows[i:i + BATCH]
        patches = {}
        for rid, dk, rod, _dflags in chunk:
            candidate = dict(rod)
            candidate["reason"] = REASON
            candidate["withheld_on"] = TODAY
            patches[rid] = {
                "raw": {"rod": board_db.DELETE_RAW_FIELD, "rod_candidates": candidate},
                "_expect_key": dk,
            }
        result = board_db.patch_rows_by_id(
            patches, {"summary": "brunswick_rod_to_candidates", "batch": i // BATCH}
        )
        applied_total += result.get("applied", 0)
        stale_total += result.get("stale", 0)
        not_found_total += result.get("not_found", 0)
        CHECKPOINT_PATH.write_text(json.dumps({
            "done_through_index": i + len(chunk),
            "of": n,
            "applied_total": applied_total,
            "stale_total": stale_total,
            "not_found_total": not_found_total,
        }))
        print(f"batch {i // BATCH}: applied={result.get('applied')} stale={result.get('stale')} "
              f"not_found={result.get('not_found')} written={result.get('written')} "
              f"(cumulative applied={applied_total})")

    print(f"TOTAL applied={applied_total} stale={stale_total} not_found={not_found_total} of {n}")


if __name__ == "__main__":
    main()
