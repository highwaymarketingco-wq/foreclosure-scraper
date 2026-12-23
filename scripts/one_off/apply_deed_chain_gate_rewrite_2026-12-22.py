"""Phase E item 2, real apply -- CORRECTED to be subtractive-only.

The first version of this script recomputed each row's chain from scratch via
_collect_records()/_build_chain() on the row's CURRENT raw data, then diffed against what's
stored. That conflated the new binding gate with unrelated pre-existing staleness: many rows'
stored deed_chain predates other enrichers (county_deed_ref, assessor_card, gis.last_sale) that
have since added data to the row, so a full recompute pulls in brand-new transfers that have
nothing to do with the gate -- 77,254 rows "changed" by that method, versus the gate's own
true effect.

This version only removes, from the chain AS CURRENTLY STORED, the specific transfer entries
whose source the new gate rejects -- rod_docs (always), relationship_signal (always), and
rod_chain (only when raw.rod_chain.binding.status is not book_page/sale_date). Every other
entry, and every other field, is left exactly as stored. Removed entries move to
raw.deed_chain_candidates (appended, never replacing anything already there). This is exactly
the gate's own effect, isolated from any other drift on the board.

DRY_RUN=1 (default) computes and reports but writes nothing.
DRY_RUN=0 writes the undo file, then applies under board_lock.
"""
import json
import os
import sqlite3
import sys

sys.path.insert(0, "/Users/cashhigh/foreclosure-scraper/src")

from foreclosure_scraper import board_db as _board_db
from foreclosure_scraper.web_artifact import board_lock, patch_rows_by_id as _patch_rows_by_id

DOCS = "/Users/cashhigh/foreclosure-scraper/docs"
DB_PATH = "/Users/cashhigh/foreclosure-scraper/board.db"
DRY_RUN = os.environ.get("DRY_RUN", "1") == "1"
UNDO_PATH = "/Users/cashhigh/foreclosure-scraper/logs/deed_chain_gate_rewrite_undo.jsonl"

ALWAYS_CANDIDATE_SOURCES = {"rod_docs", "relationship_signal"}


def _rejected(entry: dict, rc_bound: bool) -> bool:
    src = entry.get("source")
    if src in ALWAYS_CANDIDATE_SOURCES:
        return True
    if src == "rod_chain" and not rc_bound:
        return True
    return False


patches = {}
undo_rows = []

conn = sqlite3.connect(DB_PATH)
shared = _board_db._Shared(conn)
last = 0
n_scanned = 0
n_changed = 0
source_counts_removed = {}
while True:
    rows = conn.execute(
        "SELECT id, dedupe_key, doc, shared_refs FROM listings WHERE id>? ORDER BY id LIMIT ?",
        (last, 5000)).fetchall()
    if not rows:
        break
    for lid, dedupe_key, doc, refs in rows:
        rec = shared.inflate(json.loads(doc), refs)
        raw = rec.get("raw") or {}
        dc = raw.get("deed_chain")
        transfers = (dc or {}).get("transfers") or []
        if not transfers:
            continue
        n_scanned += 1
        if n_scanned % 100000 == 0:
            print(f"...{n_scanned} rows with deed_chain scanned, {n_changed} changed so far", file=sys.stderr)

        rc = raw.get("rod_chain")
        rc_bound = isinstance(rc, dict) and (rc.get("binding") or {}).get("status") in ("book_page", "sale_date")

        kept, removed = [], []
        for t in transfers:
            (removed if _rejected(t, rc_bound) else kept).append(t)
        if not removed:
            continue

        n_changed += 1
        for t in removed:
            src = t.get("source")
            source_counts_removed[src] = source_counts_removed.get(src, 0) + 1

        old_candidates = raw.get("deed_chain_candidates") or []
        new_candidates = list(old_candidates) + removed

        raw_update = {"deed_chain_candidates": new_candidates}
        if kept:
            old_summary = dc.get("summary") or {}
            new_summary = dict(old_summary)
            # Only the transfer list itself is trimmed; nothing else about the chain's own
            # summary shape is touched (no full resync -- see module docstring).
            raw_update["deed_chain"] = {"transfers": kept, "summary": new_summary}
        else:
            raw_update["deed_chain"] = _board_db.DELETE_RAW_FIELD

        patches[lid] = {"raw": raw_update, "_expect_key": dedupe_key}
        undo_rows.append({
            "id": lid, "dedupe_key": dedupe_key,
            "old_deed_chain": dc, "old_deed_chain_candidates": old_candidates,
        })
    last = rows[-1][0]
conn.close()

print(json.dumps({
    "rows_scanned_with_chain": n_scanned,
    "rows_changed": n_changed,
    "chain_emptied_entirely": sum(1 for p in patches.values()
                                  if p["raw"].get("deed_chain") is _board_db.DELETE_RAW_FIELD),
    "source_counts_removed": source_counts_removed,
    "dry_run": DRY_RUN,
}, indent=2))

if DRY_RUN:
    print("DRY_RUN=1 -- no board changes made, no undo file written.")
    sys.exit(0)

with open(UNDO_PATH, "w") as f:
    for r in undo_rows:
        f.write(json.dumps(r, default=str) + "\n")
print(f"undo file written: {UNDO_PATH} ({len(undo_rows)} rows)")

with board_lock(DOCS, owner="deed_chain_gate_rewrite", wait=600, poll=10):
    result = _patch_rows_by_id(patches, summary={"source": "deed_chain_gate_rewrite"}, docs_dir=DOCS)
print(json.dumps(result, indent=2))
