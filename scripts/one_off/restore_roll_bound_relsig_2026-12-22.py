"""Selective restore: put back exactly the roll-based (kind==probate, heir_estate present)
relationship_signal transfer entries that tonight's deed_chain_gate_rewrite wrongly removed --
not a blanket revert of the whole 19,381-row write. Everything else that write did (rod_docs,
rod_chain-unbound, court/notice-based and divorce relationship_signal removals) stays applied;
only the 11,824 roll-based rows get their relationship_signal entry put back into
deed_chain.transfers and taken back out of deed_chain_candidates.

Writes its own undo file first (so this restore is itself reversible), then applies under
board_lock via patch_rows_by_id, keyed by id with the CURRENT dedupe_key as _expect_key.

DRY_RUN=1 (default) reports only. DRY_RUN=0 writes.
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
UNDO_PATH = "/Users/cashhigh/foreclosure-scraper/logs/deed_chain_gate_rewrite_roll_restore_undo.jsonl"

conn = sqlite3.connect(DB_PATH)
shared = _board_db._Shared(conn)

patches = {}
undo_rows = []
n_roll_bound = 0
n_already_consistent = 0  # row was re-written since the original apply; skip rather than guess

for line in open("/Users/cashhigh/foreclosure-scraper/logs/deed_chain_gate_rewrite_undo.jsonl"):
    u = json.loads(line)
    old_dc = u["old_deed_chain"]
    old_transfers = old_dc.get("transfers") or []
    relsig_entries = [t for t in old_transfers if t.get("source") == "relationship_signal"]
    if not relsig_entries:
        continue

    lid = u["id"]
    row = conn.execute("SELECT dedupe_key, doc, shared_refs FROM listings WHERE id=?", (lid,)).fetchone()
    if row is None:
        continue
    cur_key, doc, refs = row
    rec = shared.inflate(json.loads(doc), refs)
    raw = rec.get("raw") or {}
    rs = raw.get("relationship_signal")
    kind = rs.get("kind") if isinstance(rs, dict) else None
    heir_estate_present = isinstance(raw.get("heir_estate"), dict)
    if not (kind == "probate" and heir_estate_present):
        continue
    n_roll_bound += 1

    cur_transfers = (raw.get("deed_chain") or {}).get("transfers") or []
    cur_candidates = raw.get("deed_chain_candidates") or []
    # Only restore entries that are currently in candidates (not already, somehow, in transfers)
    # and that match the exact relationship_signal entries this row's undo record names.
    to_restore = [c for c in cur_candidates if c.get("source") == "relationship_signal"
                  and any(c.get("date") == e.get("date") and c.get("doc_type") == e.get("doc_type")
                          and c.get("grantor") == e.get("grantor") and c.get("grantee") == e.get("grantee")
                          for e in relsig_entries)]
    if not to_restore:
        n_already_consistent += 1
        continue

    new_transfers = cur_transfers + to_restore
    new_candidates = [c for c in cur_candidates if c not in to_restore]

    raw_update = {"deed_chain": {"transfers": new_transfers,
                                  "summary": (raw.get("deed_chain") or {}).get("summary") or {}}}
    if new_candidates:
        raw_update["deed_chain_candidates"] = new_candidates
    else:
        raw_update["deed_chain_candidates"] = _board_db.DELETE_RAW_FIELD

    patches[lid] = {"raw": raw_update, "_expect_key": cur_key}
    undo_rows.append({"id": lid, "dedupe_key": cur_key,
                       "pre_restore_deed_chain": raw.get("deed_chain"),
                       "pre_restore_deed_chain_candidates": cur_candidates})

conn.close()

print(json.dumps({
    "roll_bound_rows_found": n_roll_bound,
    "rows_to_restore": len(patches),
    "already_consistent_skipped": n_already_consistent,
    "dry_run": DRY_RUN,
}, indent=2))

if DRY_RUN:
    print("DRY_RUN=1 -- no board changes made, no undo file written.")
    sys.exit(0)

with open(UNDO_PATH, "w") as f:
    for r in undo_rows:
        f.write(json.dumps(r, default=str) + "\n")
print(f"undo file written: {UNDO_PATH} ({len(undo_rows)} rows)")

with board_lock(DOCS, owner="deed_chain_gate_roll_restore", wait=600, poll=10):
    result = _patch_rows_by_id(patches, summary={"source": "deed_chain_gate_roll_restore"}, docs_dir=DOCS)
print(json.dumps(result, indent=2))
