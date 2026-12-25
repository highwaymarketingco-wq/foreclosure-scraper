#!/usr/bin/env python3
"""DRY RUN (t_51eaaf45): proposed value / street-address fills for HOT/WARM rows, parcel-bound only.
Read-only: board.db opened mode=ro, rows fetched by id (never loaded whole). Writes only
data/hot_warm_fill_dryrun.jsonl (+ summary json). Sources: NC OneMap statewide parcels (open) via
gis_fill.query, and local data/parcel_cache. Binding = the row's own parcel_id (exact, via gis_fill pin
aliases) in the row's county. Ambiguous = more than one distinct feature answers to the same pin -> rejected.
Value = county parcel value (parval), never ARV. Candidate ids come from tmp/gaps.db (made by the gap
report); the gap is re-checked against the live row doc.
"""
import collections
import json
import re
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
from foreclosure_scraper import gis_fill as gf, parcel_cache as pc  # noqa: E402


def parse_report():
    rows = []
    for ln in (ROOT / "docs/handoff/hot_warm_value_address_gaps.md").read_text().splitlines():
        c = [x.strip() for x in ln.strip().strip("|").split("|")]
        if len(c) == 12 and c[0] in ("NC", "SC") and c[2].isdigit():
            rows.append(c)

    def rate(s):
        m = re.match(r"(\d+)/(\d+)", s)
        return int(m[1]) / int(m[2]) if m and int(m[2]) >= 10 else 0.0  # <10 sampled = too rough

    val, addr = set(), {}
    for st, co, vg, vnp, vpc, vgf, _pv, ag, anp, apc, agf, _pa in rows:
        if st == "NC" and rate(vgf) >= 0.80:
            val.add(co)
        r_pc, r_gf = rate(apc), (rate(agf) if st == "NC" else 0)
        if max(r_pc, r_gf) >= 0.40:
            addr[(st, co)] = (r_pc >= 0.40, r_gf >= 0.40)
    return val, addr


def cnorm(c):
    return re.sub(r"\s+county\s*$", "", (c or "").strip(), flags=re.I)


def main():
    val_c, addr_c = parse_report()
    print("value counties", len(val_c), "address counties", len(addr_c), flush=True)
    g = sqlite3.connect(ROOT / "tmp/gaps.db")
    b = sqlite3.connect(f"file:{ROOT / 'board.db'}?mode=ro", uri=True, timeout=60)
    out = open(ROOT / "data/hot_warm_fill_dryrun.jsonl", "w")
    stats = collections.defaultdict(collections.Counter)
    todo = collections.defaultdict(list)
    for i, st, co, noval, ak in g.execute(
            "select id,state,county,noval,addrkind from g where parcel=1 and tier in ('HOT','WARM')"):
        co = cnorm(co)
        wantv = noval == 1 and st == "NC" and co in val_c
        wanta = ak != "ok" and (st, co) in addr_c
        if wantv or wanta:
            todo[(st, co)].append((i, wantv, wanta))
    for (st, co), lst in sorted(todo.items()):
        S = stats[f"{st} {co}"]
        use_cache, use_gis = addr_c.get((st, co), (False, False))
        recs = []
        for i, wv, wa in lst:
            r = b.execute("select dedupe_key,parcel_id,doc from listings where id=?", (i,)).fetchone()
            if not r or not r[1]:
                S["no_row_or_parcel"] += 1
                continue
            d = json.loads(r[2])
            hasv = any(d.get(k) for k in ("assessed_value", "market_value", "tax_value"))
            hasa = bool(re.match(r"\s*\d", str(d.get("street_address") or "")))
            if wv and hasv:
                S["value_already_filled"] += 1
            if wa and hasa:
                S["addr_already_filled"] += 1
            recs.append((i, r[0], str(r[1]).strip(), wv and not hasv, wa and not hasa))
        recs = [x for x in recs if x[3] or x[4]]
        S["gap_rows_bound"] = len(recs)
        gis_ok = st == "NC" and (co in val_c or use_gis)
        index = {}
        if gis_ok and recs:
            pins = sorted({x[2] for x in recs})
            for k in range(0, len(pins), 40):
                fs = gf.query(gf.NC_URL, {"where": gf.nc_where(co, pins[k:k + 40]), "outFields": gf.NC_FIELDS,
                                          "returnGeometry": "false", "f": "json"})
                if fs is None:
                    S["gis_query_failed_batches"] += 1
                    continue
                if fs.exceeded:
                    S["gis_truncated_batches"] += 1
                for a in fs:
                    p = gf.parse_nc_attrs(a)
                    ident = (a.get("parno"), a.get("altparno"))
                    for f in ("parno", "altparno"):
                        kk = gf.pin_key(a.get(f))
                        if kk:
                            index.setdefault(kk, {})[ident] = p
        for i, dk, pin, wv, wa in recs:
            fills = {}
            if gis_ok:
                hit = None
                for k in gf.pin_aliases(pin):
                    if k in index:
                        hit = index[k]
                        break
                if hit is None:
                    S["gis_no_hit"] += 1
                elif len(hit) > 1:
                    S["gis_ambiguous_rejected"] += 1
                else:
                    p = next(iter(hit.values()))
                    if wv and p.get("market"):
                        fills["market_value"] = {"value": p["market"], "source": "nc_onemap_parval"}
                    if wa and use_gis and p.get("address") and re.match(r"\s*\d", p["address"]):
                        fills["street_address"] = {"value": p["address"], "source": "nc_onemap_siteadd"}
            if wa and "street_address" not in fills and use_cache:
                try:
                    r = pc.lookup(co, pin, st)
                except Exception:
                    r = None
                if r and re.match(r"\s*\d", str(r.get("address") or "")):
                    fills["street_address"] = {"value": str(r["address"]).strip(), "source": "parcel_cache"}
                elif r is None:
                    S["cache_no_hit"] += 1
            for k in fills:
                S["fill_" + k] += 1
            if fills:
                out.write(json.dumps({"row_id": i, "dedupe_key": dk, "state": st, "county": co,
                                      "parcel_id": pin, "fills": fills}) + "\n")
        print(st, co, dict(S), flush=True)
    out.close()
    json.dump({k: dict(v) for k, v in stats.items()}, open(ROOT / "data/hot_warm_fill_dryrun_summary.json", "w"), indent=1)


main()
