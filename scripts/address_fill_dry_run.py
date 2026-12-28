#!/usr/bin/env python3
"""DRY-RUN plan: fill missing property street addresses from parcel data (owner decision 2026-12-27:
sources other than HUD).

  fetch-greenwood   download Greenwood SC's open CAMA layer (stdlib only; run on VM2)
  plan              (default) join board rows with no house-numbered address to the parcel data on
                    disk; writes a TSV plan and a summary JSON. board.db is opened mode=ro.
  apply             land a reviewed plan TSV (database board only; hold the board lock)

A row gets an address only when ALL of these hold: county + normalized parcel id hit; the parcel
data gives exactly one house-numbered address for that id (across every source); the row's
owner_name agrees with the owner on that parcel record (surname + first name, or the same entity);
the parcel id was not itself derived from the owner's name or a map point; any road-name text already
on the row names the same street. Owner mailing is never read as a property address, and city/zip are
never taken from it.
"""
from __future__ import annotations

import argparse
import csv
import os
import gzip
import json
import random
import re
import sqlite3
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
BOARD = Path(os.environ.get("BOARD_DB") or ROOT / "board.db")
GW_FILE = DATA / "greenwood_cama_layer9.jsonl.gz"
GW_URL = "https://www.greenwoodsc.gov/arcgis/rest/services/Operational_Layers/CAMA/MapServer/9/query"
GW_SOURCE = "greenwood_cama_layer9"


# ------------------------------------------------------------------------------- Greenwood fetch
def fetch_greenwood(out: Path, page: int, pause: float) -> int:
    """One request at a time, keyset paging on OBJECTID. Any refusal, token demand, non-JSON body or
    server error stops the run; nothing is retried or worked around."""
    last, total = 0, 0
    tmp = out.with_suffix(".part")
    with gzip.open(tmp, "wt") as f:
        while True:
            q = urllib.parse.urlencode({
                "where": f"OBJECTID>{last}", "outFields": "OBJECTID,PIN,SiteAddress,Owner",
                "orderByFields": "OBJECTID", "resultRecordCount": page,
                "returnGeometry": "false", "f": "json"})
            req = urllib.request.Request(f"{GW_URL}?{q}", headers={"User-Agent": "public-records-research"})
            try:
                with urllib.request.urlopen(req, timeout=180) as r:
                    body = r.read()
                d = json.loads(body)
            except (urllib.error.URLError, ValueError, TimeoutError) as e:
                print(f"STOP after {total} rows: {type(e).__name__}: {e}")
                return 1
            if "error" in d or "features" not in d:
                print(f"STOP after {total} rows: server said {json.dumps(d)[:300]}")
                return 1
            feats = d["features"]
            if not feats:
                break
            for ft in feats:
                f.write(json.dumps(ft["attributes"]) + "\n")
            total += len(feats)
            new_last = max(ft["attributes"]["OBJECTID"] for ft in feats)
            if new_last <= last:
                print("STOP: paging did not advance")
                return 1
            last = new_last
            print(f"rows={total} last_oid={last}", flush=True)
            time.sleep(pause)
    tmp.rename(out)
    print(f"DONE rows={total} file={out}")
    return 0


# ------------------------------------------------------------------------------------------- join
def _setup():
    sys.path.insert(0, str(ROOT / "src"))
    sys.path.insert(0, str(ROOT / "scripts"))


def _ro(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"file:{path}?mode=ro", uri=True)


def _clean(s) -> str:
    return re.sub(r"\s+", " ", str(s or "")).strip()


def read_board():
    """One pass over the board with a cursor. Yields rows that lack a house-numbered street."""
    from fill_address_from_parcel import has_house_number
    raw_keys = ("distress_stack", "parcel_from_geo", "resolved_from_name", "name_resolution",
                "lis_pendens_resolution", "parcel_resolution", "address_was_owner_mailing",
                "situs_nulled", "parcel_from_address")
    cols = ",".join(f"json_extract(doc,'$.raw.{k}')" for k in raw_keys)
    con = _ro(BOARD)
    q = (f"select id,dedupe_key,state,county,source,parcel_id,json_extract(doc,'$.street_address'),"
         f"json_extract(doc,'$.owner_name'),json_extract(doc,'$.listing_type'),{cols} from listings")
    for row in con.execute(q):
        if has_house_number(row[6]):
            continue
        raw = {}
        for k, v in zip(raw_keys, row[9:]):
            if v is None:
                continue
            try:
                raw[k] = json.loads(v)
            except (TypeError, ValueError):
                raw[k] = v
        yield {"id": row[0], "dedupe_key": row[1], "state": str(row[2] or "").upper(),
               "county": row[3], "source": row[4], "parcel_id": _clean(row[5]),
               "street": _clean(row[6]), "owner": _clean(row[7]), "listing_type": row[8], "raw": raw}
    con.close()


def parcel_id_provenance_block(raw: dict) -> str | None:
    """Why this row's parcel id cannot be trusted for an owner-agreement test (it was found BY the
    owner's name, or by a map point), or None."""
    from foreclosure_scraper.placeholder_twins import fallback_point_parcel
    rn = raw.get("resolved_from_name")
    if (isinstance(rn, dict) and rn.get("matched_owner")) or raw.get("name_resolution") \
            or raw.get("lis_pendens_resolution"):
        return "parcel_id_came_from_owner_name"
    g = raw.get("parcel_from_geo")
    if isinstance(g, dict) and (g.get("verified") != "owner_name_agrees" or fallback_point_parcel(raw)):
        return "parcel_id_came_from_map_point"
    return None


def _inventory_county(county: str) -> str:
    return re.sub(r"\s+county$", "", county, flags=re.I).strip()


def load_sources(want: dict):
    """want: {(state, county): set(normalized candidate ids)}.
    Returns {(state, county): {norm_id: [(source, owner, address)]}} holding only wanted ids, plus
    the CAMA cross-check {(state, county): {norm_id: [address]}} (sc_cama has no owner column)."""
    from foreclosure_scraper import parcel_cache as pc
    hits = defaultdict(lambda: defaultdict(list))
    cama = defaultdict(lambda: defaultdict(list))
    inv = _ro(DATA / "parcel_inventory.db")
    scm = _ro(DATA / "sc_parcel_mailing.db")
    sc = _ro(DATA / "sc_cama.db")
    for key, ids in sorted(want.items()):
        state, county = key
        bucket = hits[key]
        try:
            paths = [pc._db_path(county, state), pc.roll_db_path(county, state)]
        except ValueError:
            paths = []
        idl = sorted(ids)
        for p in paths:
            if not p.exists() or p.stat().st_size == 0:
                continue
            con = _ro(p)
            cols = {r[1] for r in con.execute("pragma table_info(parcels)")}
            if {"id", "owner", "address"} <= cols:
                for i in range(0, len(idl), 900):
                    chunk = idl[i:i + 900]
                    for pid, own, addr in con.execute(
                            f"select id,owner,address from parcels where id in ({','.join('?' * len(chunk))})", chunk):
                        bucket[pc._norm_id(pid)].append((f"parcel_cache/{p.name}", own, addr))
            con.close()
        for pid, own, addr in inv.execute("select parcel_id,owner,situs from parcels where state=? and county=?",
                                          (state, county)):
            n = pc._norm_id(pid)
            if n in ids:
                bucket[n].append(("parcel_inventory", own, addr))
        for k1, k2, k3, own, s1, s2 in scm.execute(
                "select parcel_key,alt_key,parcel_raw,owner,situs_street,situs from sc_parcel_mailing "
                "where state=? and county=?", (state, county)):
            for n in {pc._norm_id(k1), pc._norm_id(k2), pc._norm_id(k3)} & ids:
                bucket[n].append(("sc_parcel_mailing", own, s1 or s2))
        for tms, md, addr in sc.execute("select tms,map_digits,street_address from sc_cama where state=? and county=?",
                                        (state, county)):
            for n in {pc._norm_id(tms), pc._norm_id(md)} & ids:
                cama[key][n].append(addr)
        if key == ("SC", "Greenwood") and GW_FILE.exists():
            with gzip.open(GW_FILE, "rt") as f:
                for line in f:
                    a = json.loads(line)
                    n = pc._norm_id(a.get("PIN"))
                    if n in ids:
                        bucket[n].append((GW_SOURCE, a.get("Owner"), a.get("SiteAddress")))
    return hits, cama


def _addr_key(addr: str):
    """Identity of one numbered address, unit included ('12 A ST UNIT 2' differs from 'UNIT 3')."""
    from foreclosure_scraper.situs_match import street_parts
    sp = street_parts(addr)
    unit = re.search(r"\b(?:UNIT|APT|STE|SUITE|LOT|BLDG)\b\s*#?\s*(\w+)|#\s*(\w+)", addr.upper())
    return (sp or addr.upper(), next((g for g in unit.groups() if g), None) if unit else None)


ANNOTATED = re.compile(r"[()&/*;?]|-[A-Z]{1,3}$")


def owners_agree(board: str, source: str) -> bool:
    """names_agree (surname + first name, or the same entity), or literally the same owner string
    on the county's record: identical, or one cut short at 15+ characters (roll column width)."""
    from foreclosure_scraper.enrichment_court_owner_verify import names_agree
    if names_agree(board, source):
        return True
    a, b = (re.sub(r"[^A-Z0-9]", "", x.upper()) for x in (board, source))
    short, long_ = sorted((a, b), key=len)
    if a == b:
        return len(a) >= 8 and len(re.findall(r"[A-Za-z0-9]+", board)) >= 2
    return len(short) >= 15 and long_.startswith(short)


def decide(row: dict, cands: list, hits: dict, cama_hits: dict) -> tuple[str, dict]:
    """(status, detail) for one board row. status == 'plan' means fill it."""
    from fill_address_from_parcel import classify_situs, street_dirs, street_words
    from foreclosure_scraper.situs_match import same_street_address, street_parts
    from foreclosure_scraper.web_artifact import _is_valid_street_address

    by_source = defaultdict(list)
    for key, tier in cands:                       # per source, keep only its best id tier
        for src, own, addr in hits.get(key, ()):
            cur = by_source[src]
            if not cur or cur[0][0] == tier:
                cur.append((tier, own, addr))
    if not by_source:
        return "no_parcel_hit", {}
    recs = [(src, t, o, a) for src, v in by_source.items() for t, o, a in v]
    numbered, roads = [], []
    for src, tier, own, addr in recs:
        c = classify_situs(addr)
        if c["kind"] == "numbered":
            numbered.append((src, tier, own, c["address"]))
        elif c["kind"] == "road_only":
            roads.append(c["road"])
    if not numbered:
        return "hit_no_numbered_address", {}
    detail = {"candidates": sorted({a for *_, a in numbered}), "sources": sorted({s for s, *_ in numbered})}
    # one address per id: compare unit-aware, and suffix-tolerant where one side gives no suffix
    first = numbered[0][3]
    units = {_addr_key(a)[1] for *_, a in numbered}
    if len(units - {None}) > 1 or any(same_street_address(first, a) is not True for *_, a in numbered):
        same_src = len({s for s, *_ in numbered}) == 1
        return ("many_addresses_for_id" if same_src else "sources_disagree_on_address"), detail
    if any(street_words(r) and street_words(r) != street_words(first) for r in roads):
        return "sources_disagree_on_address", detail
    for a in cama_hits.values():
        for x in a:
            c = classify_situs(x)
            if c["kind"] == "numbered" and same_street_address(first, c["address"]) is False:
                detail["candidates"].append("cama:" + c["address"])
                return "cama_disagrees", detail
    if not row["owner"]:
        return "no_owner_on_row", detail
    agree = [(s, t, o, a) for s, t, o, a in numbered if o and owners_agree(row["owner"], o)]
    if not agree:
        detail["source_owner"] = sorted({_clean(o) for _, _, o, _ in numbered if o})
        return ("owner_disagrees" if detail["source_owner"] else "source_has_no_owner"), detail
    # most complete spelling (with a suffix) among the owner-agreeing records
    agree.sort(key=lambda x: (street_parts(x[3])[2] is None, len(x[3])))
    src, tier, own, addr = agree[0]
    addr = _clean(addr).upper()
    detail.update(address=addr, source=src, tier=tier, source_owner=[_clean(own)],
                  corroborating=len({s for s, *_ in agree}))
    if ANNOTATED.search(addr):                    # "(AB&C)", "-WO", "A & B ST": county notes, review first
        return "address_has_county_annotation", detail
    cleared = row["raw"].get("address_was_owner_mailing")
    cleared = cleared.get("street_address") if isinstance(cleared, dict) else None
    if cleared and same_street_address(cleared, addr):
        return "was_cleared_as_owner_mailing", detail
    if not _is_valid_street_address(addr):
        return "fails_board_address_check", detail
    cur = row["street"]
    if cur:
        kind = classify_situs(cur)["kind"]
        if kind != "junk":
            d1, d2 = street_dirs(cur), street_dirs(addr)
            if not (street_words(cur) and street_words(cur) == street_words(addr)) or (d1 and d2 and d1 != d2):
                return "row_text_names_other_street", detail
    return "plan", detail


TSV_COLS = ["id", "dedupe_key", "state", "county", "tier", "parcel_id", "old_street", "new_street",
            "source", "id_match", "n_agreeing_sources", "board_owner", "source_owner", "board_source"]


def plan(args) -> int:
    _setup()
    from _dq_common import county_in_state, norm_county
    from foreclosure_scraper import parcel_cache as pc

    stats = Counter()                                   # (state, county, tier_bucket, status)
    rows, want = [], defaultdict(set)
    for row in read_board():
        county = norm_county(row["county"])
        tier = (row["raw"].get("distress_stack") or {}).get("tier")
        tier = tier if tier in ("HOT", "WARM") else "other"
        key = (row["state"], county, tier)

        def skip(why, _k=key):
            stats[_k + (why,)] += 1

        if not row["parcel_id"]:
            skip("no_parcel_id")
            continue
        if not county_in_state(county, row["state"]):
            skip("county_not_in_state")
            continue
        if str(row["listing_type"] or "") == "tax_sale_overage":
            skip("tax_sale_overage")
            continue
        n = pc._norm_id(row["parcel_id"])
        if len(n) < 5 or not n.strip("0"):
            skip("junk_parcel_id")
            continue
        why = parcel_id_provenance_block(row["raw"])
        if why:
            skip(why)
            continue
        cands = pc._lookup_candidates(row["parcel_id"])
        row.update(county=county, tier=tier, cands=cands)
        want[(row["state"], county)].update(k for k, _ in cands)
        rows.append(row)
    print(f"rows to look up: {len(rows):,} in {len(want)} counties", flush=True)

    hits, cama = load_sources(want)
    planned, mism = [], defaultdict(list)
    for row in rows:
        k = (row["state"], row["county"])
        ch = {c: cama[k][c] for c, _ in row["cands"] if c in cama[k]} if k in cama else {}
        status, d = decide(row, row["cands"], hits[k], ch)
        stats[(row["state"], row["county"], row["tier"], status)] += 1
        if status == "plan":
            planned.append({"id": row["id"], "dedupe_key": row["dedupe_key"], "state": row["state"],
                            "county": row["county"], "tier": row["tier"], "parcel_id": row["parcel_id"],
                            "old_street": row["street"], "new_street": d["address"], "source": d["source"],
                            "id_match": d["tier"], "n_agreeing_sources": d["corroborating"],
                            "board_owner": row["owner"], "source_owner": " | ".join(d["source_owner"]),
                            "board_source": row["source"]})
        elif d:
            mism[status].append({"id": row["id"], "state": row["state"], "county": row["county"],
                                 "tier": row["tier"], "parcel_id": row["parcel_id"], "old_street": row["street"],
                                 "board_owner": row["owner"], **d})

    out = Path(args.out)
    with open(out, "w", newline="") as f:
        w = csv.DictWriter(f, TSV_COLS, delimiter="\t")
        w.writeheader()
        w.writerows(planned)
    with open(out.with_suffix(".mismatches.jsonl"), "w") as f:
        for status, lst in mism.items():
            for m in lst:
                f.write(json.dumps({"status": status, **m}) + "\n")
    out.with_suffix(".summary.json").write_text(json.dumps(
        [{"state": s, "county": c, "tier": t, "status": st, "n": n} for (s, c, t, st), n in sorted(stats.items())]))

    tot = Counter()
    for (s, c, t, st), n in stats.items():
        tot[(t, st)] += n
    print("\nOUTCOME (tier, status)")
    for (t, st), n in sorted(tot.items(), key=lambda kv: (kv[0][0], -kv[1])):
        print(f"  {t:6}{st:34}{n:>9,}")
    per = defaultdict(Counter)
    for p in planned:
        per[(p["state"], p["county"])][p["tier"]] += 1
    print(f"\nPLANNED FILLS: {len(planned):,}\n  state county          HOT   WARM   other   total")
    for (s, c), v in sorted(per.items(), key=lambda kv: -sum(kv[1].values())):
        print(f"  {s:3}{c[:15]:16}{v['HOT']:>6,}{v['WARM']:>7,}{v['other']:>8,}{sum(v.values()):>8,}")
    print(f"\nplan: {out}")
    return 0


# ------------------------------------------------------------------------------------------ apply
def apply(args) -> int:
    """Re-reads every row first; skips any whose key changed or that has a numbered address by now."""
    _setup()
    from fill_address_from_parcel import has_house_number
    from foreclosure_scraper.web_artifact import rekey_rows_by_id
    with open(args.plan, newline="") as f:
        lines = list(csv.DictReader(f, delimiter="\t"))
    con = _ro(BOARD)
    changes, skipped = {}, Counter()
    for r in lines:
        got = con.execute("select dedupe_key, json_extract(doc,'$.street_address'), "
                          "json_extract(doc,'$.owner_name') from listings where id=?", (int(r["id"]),)).fetchone()
        if not got or got[0] != r["dedupe_key"]:
            skipped["stale_key"] += 1
        elif has_house_number(got[1]) or _clean(got[1]) != r["old_street"]:
            skipped["street_changed"] += 1
        elif _clean(got[2]) != r["board_owner"]:
            skipped["owner_changed"] += 1
        else:
            raw = {"situs_address_source": f"address_fill_2026-12-27:{r['source']}"}
            if r["old_street"]:
                raw["situs_road_only"] = {"road": r["old_street"], "reason": "replaced_by_numbered_situs"}
            changes[int(r["id"])] = {"_expect_key": r["dedupe_key"], "street_address": r["new_street"], "raw": raw}
    con.close()
    print(f"plan rows: {len(lines):,}  to write: {len(changes):,}  skipped: {dict(skipped)}")
    items = list(changes.items())
    for i in range(0, len(items), 2000):
        res = rekey_rows_by_id(dict(items[i:i + 2000]), {"address_fill": len(items[i:i + 2000])},
                               docs_dir=ROOT / "docs", allow_same_key=True)
        print({k: v for k, v in res.items() if k != "collision_ids"}, flush=True)
    return 0


def sample(args) -> int:
    with open(args.plan, newline="") as f:
        lines = list(csv.DictReader(f, delimiter="\t"))
    rnd = random.Random(args.seed)
    hot = [x for x in lines if x["tier"] != "other"]
    rest = [x for x in lines if x["tier"] == "other"]
    pick = rnd.sample(hot, min(15, len(hot)))
    pick += rnd.sample(rest, min(args.n - len(pick), len(rest)))
    json.dump(pick, sys.stdout, indent=1)
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("cmd", nargs="?", default="plan", choices=["plan", "fetch-greenwood", "apply", "sample"])
    ap.add_argument("--out", default=str(DATA / "address_fill_plan_2026-12-27.tsv"))
    ap.add_argument("--plan", default=str(DATA / "address_fill_plan_2026-12-27.tsv"))
    ap.add_argument("--gw-out", default=str(GW_FILE))
    ap.add_argument("--page", type=int, default=500)
    ap.add_argument("--pause", type=float, default=2.0)
    ap.add_argument("--n", type=int, default=30)
    ap.add_argument("--seed", type=int, default=1227)
    a = ap.parse_args()
    if a.cmd == "fetch-greenwood":
        return fetch_greenwood(Path(a.gw_out), a.page, a.pause)
    return {"plan": plan, "apply": apply, "sample": sample}[a.cmd](a)


if __name__ == "__main__":
    raise SystemExit(main())
