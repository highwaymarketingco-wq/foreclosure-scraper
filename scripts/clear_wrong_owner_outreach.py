#!/usr/bin/env python3
"""Clear raw.outreach drafts addressed to someone who is not the row's owner (2026-12-24).

"Different" means the draft's name shares no name with the row's owner_name AND none with the
county GIS owner. A draft that matches the GIS owner is left (and counted). Rows where either
side has no name are left too. Dry run by default; run from the primary checkout, and `--write`
under scripts/with_board_lock.sh. Undo (row id -> old outreach) goes to data/undo.

This removes drafts only. outreach.generate_outreach() can build the same draft again, because
its owner pick is unchanged.
"""
import collections
import json
import os
import re
import sqlite3
import sys
import time

STOP = set("LLC INC THE AND ETAL ETUX TRUST TRUSTEE TRS HEIRS HRS COMPANY CORP LTD PARTNERSHIP "
           "PARTNERS PROPERTIES PROPERTY HOMES HOME CONSTRUCTION BUILDERS BUILDING GROUP HOLDINGS "
           "INVESTMENTS REALTY DEVELOPMENT SERVICES ESTATE LIFE FAMILY REVOCABLE LIVING MRS OF CO".split())


def toks(s):
    return {t for t in re.findall(r"[A-Z]+", str(s or "").upper()) if len(t) >= 3 and t not in STOP}


def shares(a, b):
    A, B = toks(a), toks(b)
    x = re.sub(r"[^A-Z]", "", str(a or "").upper())
    y = re.sub(r"[^A-Z]", "", str(b or "").upper())
    return bool(A & B) or any(len(t) >= 4 and t in y for t in A) or any(len(t) >= 4 and t in x for t in B)


def main(write):
    sys.path.insert(0, "src")
    from foreclosure_scraper import board_db
    from foreclosure_scraper.call_ready import names_agree

    conn = sqlite3.connect("file:board.db?mode=ro", uri=True)
    shared = board_db._Shared(conn)
    patches, undo, n = {}, {}, collections.Counter()
    for i, key, doc, refs in conn.execute("select id,dedupe_key,doc,shared_refs from listings"):
        if '"outreach"' not in doc and "outreach" not in str(refs or ""):
            continue
        row = json.loads(doc)
        row = shared.inflate(row, refs) if refs else row
        raw = row.get("raw") or {}
        o = raw.get("outreach")
        if not isinstance(o, dict):
            continue
        n["drafts"] += 1
        name, to = row.get("owner_name"), o.get("owner")
        if names_agree(name, to) is True or (toks(name) and toks(to) and shares(name, to)):
            continue
        if not toks(name) or not toks(to):
            n["no name on one side, left"] += 1
            continue
        gis = (raw.get("gis") or {}).get("owner")
        if gis and shares(gis, to):
            n["different from row, matches county owner, left"] += 1
            continue
        patches[i] = {"_expect_key": key, "raw": {"outreach": board_db.DELETE_RAW_FIELD}}
        undo[i] = {"key": key, "outreach": o}
    conn.close()
    print("to clear", len(patches), dict(n))
    if not write or not patches:
        print("dry run, nothing written")
        return
    os.makedirs("data/undo", exist_ok=True)
    path = "data/undo/outreach_wrong_owner_%s.json" % time.strftime("%Y%m%dT%H%M%S")
    with open(path, "w") as fh:
        json.dump(undo, fh)
    print("undo:", path)
    print(board_db.patch_rows_by_id(patches, {"note": "outreach drafts to a different owner: %d" % len(patches)}))


if __name__ == "__main__":
    main("--write" in sys.argv)
