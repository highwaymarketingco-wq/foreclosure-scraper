#!/usr/bin/env python3
"""Dry run: keys-only parcel_id correction for Forsyth / Guilford / Hyde rows whose stored id is not the
open NC OneMap layer's key. board.db opened mode=ro, rows streamed (never loaded whole). NOTHING is written
to the board. Writes data/parcel_id_format_fix_dryrun_2026-12-24.json (proposals) and
data/parcel_id_format_fix_undo_2026-12-24.json (row id -> old parcel_id, enough to reverse).
Rules (open layer only, 2.5 s pacing, batched IN queries):
  Forsyth  nc_ptscloud_delinquent_tax  'NNNN-NN-NNNN.000' -> drop last char -> layer parno 'NNNN-NN-NNNN.00'
  Guilford guilford_tax_foreclosures   'NNNNNNNNNN'       -> add '-000'     -> layer parno
  Hyde     nc_ptscloud_delinquent_tax  short digits 1-5   -> layer altparno (county account) -> layer parno
A proposal is ACCEPTED only if the key hits exactly one layer parcel AND owner tokens corroborate
(overlap >= 0.5). Owner names stay in memory, never written."""
import json, re, sqlite3, time, urllib.parse, urllib.request, collections
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
URL = "https://services.nconemap.gov/secure/rest/services/NC1Map_Parcels/FeatureServer/1/query"
NOISE = {"AND", "WIFE", "ET", "AL", "ETAL", "ETUX", "JR", "SR", "II", "III", "LLC", "INC", "HEIRS", "OF", "THE", "EST",
         "ESTATE", "C", "LIFE", "TENANT", "TRUST", "TRUSTEE", "REV", "LIVING", "HUSBAND", "O"}
def toks(s): return {t for t in re.sub(r"[^A-Z0-9 ]", " ", (s or "").upper()).split() if t not in NOISE and len(t) > 1}
def owner_cmp(a, b):
    ta, tb = toks(a), toks(b)
    if not ta or not tb: return "missing"
    j = len(ta & tb) / min(len(ta), len(tb))
    return "match" if j >= 0.99 else "partial" if j >= 0.5 else "different"

def rule(county, src, pid):
    if not pid: return None
    if county == "Forsyth" and src.endswith("nc_ptscloud_delinquent_tax") and re.fullmatch(r"\d{4}-\d\d-\d{4}\.\d{3}", pid) and pid.endswith("0"):
        return "forsyth_drop_3rd_suffix_digit", "parno", pid[:-1]
    if county == "Guilford" and src.endswith("guilford_tax_foreclosures") and re.fullmatch(r"\d{10}", pid):
        return "guilford_add_-000", "parno", pid + "-000"
    if county == "Hyde" and src.endswith("nc_ptscloud_delinquent_tax") and re.fullmatch(r"\d{1,5}", pid):
        return "hyde_account_to_altparno", "altparno", pid
    return None

def query(county, field, vals):
    w = f"cntyname='{county}' AND {field} IN (" + ",".join("'%s'" % v for v in vals) + ")"
    d = urllib.parse.urlencode({"where": w, "outFields": "parno,altparno,ownname", "returnGeometry": "false",
                                "f": "json", "resultRecordCount": 2000}).encode()
    time.sleep(2.5)
    r = json.load(urllib.request.urlopen(urllib.request.Request(URL, d), timeout=90))
    if "error" in r: raise RuntimeError(r["error"])
    return [f["attributes"] for f in r["features"]]

def main():
    con = sqlite3.connect(f"file:{ROOT/'board.db'}?mode=ro", uri=True)
    rows = []
    for i, co, src, pid, doc in con.execute(
            "select id,county,source,parcel_id,doc from listings where state='NC' and county in ('Forsyth','Guilford','Hyde')"):
        rl = rule(co, src, pid)
        if not rl: continue
        d = json.loads(doc)
        rows.append((i, co, rl[0], rl[1], rl[2], d.get("owner_name"), pid,
                     (d.get("raw", {}).get("distress_stack") or {}).get("tier")))
    print("candidate rows", len(rows), collections.Counter((r[2], r[7]) for r in rows), flush=True)
    out, undo, stats = [], {}, collections.Counter()
    by = collections.defaultdict(list)
    for r in rows: by[(r[1], r[2], r[3])].append(r)
    for (co, rl, field), rs in by.items():
        keys = sorted({r[4] for r in rs})
        hits = collections.defaultdict(list)
        for k in range(0, len(keys), 80):
            for a in query(co, field, keys[k:k + 80]): hits[a[field]].append(a)
        for (i, _, rl_, f_, key, bown, old, tier) in rs:
            h = hits.get(key, [])
            if not h: verdict = "no_layer_hit"
            elif len(h) > 1: verdict = "ambiguous_multi_hit"
            else:
                oc = owner_cmp(bown, h[0].get("ownname"))
                verdict = {"match": "accept", "partial": "accept", "different": "reject_owner_differs",
                           "missing": "reject_owner_missing"}[oc]
            stats[(rl_, verdict)] += 1
            stats[(rl_, "tier_" + str(tier), verdict)] += 1
            if verdict == "accept":
                out.append({"id": i, "county": co, "rule": rl_, "old": old, "new": h[0]["parno"], "tier": tier})
                undo[str(i)] = old
        print(co, rl, "done", flush=True)
    d = ROOT / "data"
    (d / "parcel_id_format_fix_dryrun_2026-12-24.json").write_text(json.dumps(out))
    (d / "parcel_id_format_fix_undo_2026-12-24.json").write_text(json.dumps({"field": "parcel_id", "undo": undo}))
    for k, v in sorted(stats.items(), key=str): print(k, v)
    print("accepted", len(out))

if __name__ == "__main__": main()
