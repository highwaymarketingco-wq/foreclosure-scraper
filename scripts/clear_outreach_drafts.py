#!/usr/bin/env python3
"""Remove stored letter, e-mail and text drafts from the board (owner, 2026-12-27).

Covers raw.outreach and the copies held under it elsewhere (contact_candidates, owner_mailing
candidates). The owner, mailing address, phones and channels stay.

Dry run by default (board.db opened mode=ro). --apply takes the board lock, writes the undo file
(data/undo, git-ignored: it holds names) before each batch, then writes by row id.
--undo FILE puts the drafts back.

    python scripts/clear_outreach_drafts.py                 # counts only
    BOARD_DB=$PWD/board.db python scripts/clear_outreach_drafts.py --apply
    BOARD_DB=$PWD/board.db python scripts/clear_outreach_drafts.py --undo data/undo/<file>
"""
from __future__ import annotations

import argparse
import gzip
import json
import sqlite3
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
from foreclosure_scraper import board_db  # noqa: E402
from foreclosure_scraper.publish_internal import drop_drafts  # noqa: E402

BATCH = 5000


def plan_row(raw: dict) -> dict:
    """{raw key: new value} for the blocks that hold a draft."""
    new = drop_drafts(raw)
    return {} if new is raw else {k: v for k, v in new.items() if v is not raw[k]}


def scan(db: Path, counts: Counter):
    """Yields batches of (id, dedupe_key, {key: new}, {key: old})."""
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=60)
    last, batch = 0, []
    while True:
        rows = con.execute("select id,dedupe_key,doc from listings where id>? order by id limit 2000",
                           (last,)).fetchall()
        if not rows:
            break
        last = rows[-1][0]
        for lid, key, doc in rows:
            counts["rows read"] += 1
            if '"letter"' not in doc and '"sms"' not in doc and "Subject:" not in doc:
                continue
            raw = json.loads(doc).get("raw") or {}
            new = plan_row(raw)
            if not new:
                continue
            counts["rows with drafts"] += 1
            for k in new:
                counts[f"  raw.{k}"] += 1
            o = raw.get("outreach") if isinstance(raw.get("outreach"), dict) else {}
            for k in ("letter", "email", "sms"):
                if o.get(k):
                    counts[f"  raw.outreach.{k}"] += 1
            batch.append((lid, key, new, {k: raw[k] for k in new}))
            if len(batch) >= BATCH:
                yield batch
                batch = []
    con.close()
    if batch:
        yield batch


def _write(patches: dict, note: str) -> Counter:
    from foreclosure_scraper.web_artifact import patch_rows_by_id
    res = patch_rows_by_id(patches, {"notes": note}, str(ROOT / "docs"))
    return Counter({k: res[k] for k in ("applied", "stale", "not_found")})


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--undo", metavar="FILE")
    a = ap.parse_args()
    db, counts, done = ROOT / "board.db", Counter(), Counter()
    from foreclosure_scraper.web_artifact import board_lock
    if (a.apply or a.undo) and not board_db.routes(ROOT / "docs"):
        sys.exit(f"docs/ is not database-routed: set BOARD_DB={db}")
    if a.undo:
        with board_lock(str(ROOT), owner="clear_outreach_drafts_undo", wait=2400, poll=10), \
                gzip.open(a.undo, "rt") as fh:
            patches: dict = {}
            for line in fh:
                e = json.loads(line)
                patches[e["id"]] = {"_expect_key": e["key"], "raw": e["old"]}
                if len(patches) >= BATCH:
                    done += _write(patches, "drafts restore")
                    patches = {}
            if patches:
                done += _write(patches, "drafts restore")
        print(dict(done))
        return
    if not a.apply:
        for _ in scan(db, counts):
            pass
    else:
        path = ROOT / "data" / "undo" / f"clear_outreach_drafts_{datetime.now():%Y%m%dT%H%M%S}.jsonl.gz"
        path.parent.mkdir(parents=True, exist_ok=True)
        with board_lock(str(ROOT), owner="clear_outreach_drafts", wait=2400, poll=10), \
                gzip.open(path, "xt") as u:
            for batch in scan(db, counts):
                for lid, key, _new, old in batch:
                    u.write(json.dumps({"id": lid, "key": key, "old": old}) + "\n")
                u.flush()
                done += _write({lid: {"_expect_key": key, "raw": new}
                                for lid, key, new, _old in batch}, "clear outreach drafts")
        print("undo file:", path)
        print(dict(done))
    for k, v in counts.items():
        print(f"{v:>10,}  {k}")
    if not a.apply:
        print("dry run: nothing written")


if __name__ == "__main__":
    main()
