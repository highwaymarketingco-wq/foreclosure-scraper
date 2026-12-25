#!/usr/bin/env python3
"""DRY RUN: match HOT/WARM board rows that have no parcel_id to a county parcel by exact
street address, using the cached county parcel tables in data/parcel_cache/.

- Read-only. board.db is opened with mode=ro and iterated with a cursor (never loaded whole).
  Nothing is written to the board. The only output is a summary JSON and, with --plan-out,
  a keys-only plan file (listing id -> parcel id) for a later, separate apply step.
- Match rule: same house number + whole street name (situs_match.street_parts), suffix equal
  where both give one. The cache must return exactly ONE distinct parcel for that address.
  Two or more different parcels = ambiguous = rejected. Same-parcel id variants (one id's text
  is a prefix of another) are counted apart as 'ambiguous_id_variants' and also rejected.
- Point match: the caches hold no geometry (id/owner/address/values only), so a lat/lon cannot
  be placed in a parcel from them. Rows with a point and no usable address are counted as
  'point_only_no_geometry'.
Usage: .venv/bin/python scripts/match_hot_warm_parcels.py [--county Richland] [--plan-out F] [--out F]
"""
from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
from foreclosure_scraper.situs_match import street_parts  # noqa: E402

CACHE = ROOT / "data" / "parcel_cache"
BOARD = ROOT / "board.db"


def cache_file(state: str, county: str):
    c = re.sub(r"\s+county$", "", (county or "").strip(), flags=re.I).lower()
    c = re.sub(r"[^a-z0-9]+", "_", c).strip("_")
    if not c:
        return None
    for name in (f"{c}_{state.lower()}", c, f"{c}_nc" if state == "NC" else None):
        if not name:
            continue
        p = CACHE / f"{name}.sqlite"
        if not p.exists() or p.stat().st_size == 0:
            continue
        try:
            con = sqlite3.connect(f"file:{p}?mode=ro", uri=True)
            ok = con.execute("select 1 from sqlite_master where name='parcels'").fetchone()
            con.close()
        except sqlite3.Error:
            continue
        if ok:
            return p
    return None


def build_index(path: Path):
    idx = defaultdict(list)  # (num, name) -> [(suffix, id)]
    n = 0
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    for pid, addr in con.execute("select id, address from parcels where address is not null and address<>''"):
        sp = street_parts(addr)
        if sp and pid:
            idx[(sp[0], sp[1])].append((sp[2], str(pid)))
            n += 1
    con.close()
    return idx, n


def build_index_inventory(state: str, county: str):
    """Fallback for counties whose cache has no situs: data/parcel_inventory.db (state, county, situs)."""
    idx = defaultdict(list)
    n = 0
    con = sqlite3.connect(f"file:{ROOT / 'data' / 'parcel_inventory.db'}?mode=ro", uri=True)
    cname = re.sub(r"\s+county$", "", county, flags=re.I)
    for pid, addr in con.execute("select parcel_id, situs from parcels where state=? and county=? and situs<>''",
                                 (state, cname)):
        sp = street_parts(addr)
        if sp and pid:
            idx[(sp[0], sp[1])].append((sp[2], str(pid)))
            n += 1
    con.close()
    return idx, n


def lookup(idx, sp):
    hits = {pid for suf, pid in idx.get((sp[0], sp[1]), []) if suf == sp[2] or not suf or not sp[2]}
    if not hits:
        return "no_address_hit", None
    if len(hits) == 1:
        return "matched", next(iter(hits))
    ids = sorted(hits, key=len)
    if all(i.startswith(ids[0]) or ids[0] in i for i in ids[1:]):
        return "ambiguous_id_variants", None
    return "ambiguous", None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--county")
    ap.add_argument("--plan-out")
    ap.add_argument("--out", default=str(ROOT / "data" / "hot_warm_parcel_match_summary.json"))
    a = ap.parse_args()

    con = sqlite3.connect(f"file:{BOARD}?mode=ro", uri=True)
    q = ("select id, state, county, json_extract(doc,'$.street_address'), "
         "json_extract(doc,'$.latitude') is not null "
         "from listings where (parcel_id is null or parcel_id='') "
         "and json_extract(doc,'$.raw.distress_stack.tier') in ('HOT','WARM')")
    args = ()
    if a.county:
        q += " and county=?"
        args = (a.county,)
    stats = defaultdict(Counter)
    plan = {}
    cache = {}
    for rid, st, county, addr, has_pt in con.execute(q, args):
        key = f"{st}|{re.sub(r' County$', '', county or '')}"
        s = stats[key]
        s["rows"] += 1
        sp = street_parts(addr)
        if not sp:
            s["no_usable_address"] += 1
            if has_pt:
                s["point_only_no_geometry"] += 1
            continue
        if key not in cache:
            f = cache_file(st, county or "")
            cache[key] = build_index(f) if f else None
            if (cache[key] is None or cache[key][1] == 0):
                inv = build_index_inventory(st, county or "")
                cache[key] = inv if inv[1] else cache[key]
        if cache[key] is None:
            s["no_cache"] += 1
            continue
        res, pid = lookup(cache[key][0], sp)
        s[res] += 1
        if res == "matched":
            plan[rid] = pid
    con.close()

    tot = Counter()
    for s in stats.values():
        tot.update(s)
    out = {"total": dict(tot), "by_county": {k: dict(v) for k, v in sorted(stats.items(), key=lambda kv: -kv[1]["rows"])},
           "cache_rows_with_address": {k: (v[1] if v else 0) for k, v in cache.items()}}
    Path(a.out).write_text(json.dumps(out, indent=1))
    if a.plan_out:
        Path(a.plan_out).write_text(json.dumps(plan))
    print(json.dumps(out["total"]))
    for k, v in out["by_county"].items():
        print(k, dict(v))


if __name__ == "__main__":
    main()
