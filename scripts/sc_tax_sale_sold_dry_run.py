#!/usr/bin/env python3
"""Dry run of the sold-at-tax-sale rule (sc_tax_stage.sc_tax_sale_status) on the board.

Reads board.db read-only, one row at a time; writes nothing to the board (there is no --apply).
Parcel groups are the scorer's own, so a sale found on one row counts for every row on the
parcel. Prints counts by bucket and county and writes data/sc_tax_sale_sold_<today>.tsv
(git-ignored): row id and dedupe_key, with the stored tier before any change, for an undo.

    python scripts/sc_tax_sale_sold_dry_run.py [--db board.db] [--today YYYY-MM-DD]
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path
from types import SimpleNamespace

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))

from foreclosure_scraper.dedupe import _norm_addr  # noqa: E402
from foreclosure_scraper.distress_score import SOLD_OUT_OF_DISTRESS, _parcel_key  # noqa: E402
from foreclosure_scraper.sc_tax_stage import sc_tax_sale_status  # noqa: E402
from foreclosure_scraper.signal_freshness import owner_names_a_death  # noqa: E402

DEATH_HEIR_TITLE = {"probate", "probate_notice", "probate_deed", "estate_lead", "life_estate", "partition"}
TAX_ONLY = {"tax_lien", "tax_lien_chronic", "tax_sale", "tax_sale_overage", "recorded_debt"}
EVIDENCE_KEYS = ("verification", "greenville_tax_history", "qpaybill_roll", "tax_sale_overage",
                 "pickens_tax_sale", "sc_county_sale")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--db", default=str(REPO / "board.db"))
    ap.add_argument("--today", type=date.fromisoformat, default=date.today())
    args = ap.parse_args()
    db = sqlite3.connect(f"file:{args.db}?mode=ro", uri=True)

    rows, evidence, addresses = [], defaultdict(list), defaultdict(set)
    q = "select id, dedupe_key, county, parcel_id, doc from listings where state='SC' order by id"
    for rid, key, county, pid, doc in db.execute(q):
        j = json.loads(doc)
        raw = j.get("raw") or {}
        a = _norm_addr(j.get("street_address"))
        if a and str(key).startswith("parcel:"):
            addresses[key].add(a)
        if raw.get("sold_confirmed"):
            continue
        ds = raw.get("distress_stack") or {}
        signals = set(ds.get("signals") or [])
        keep = {k: raw[k] for k in EVIDENCE_KEYS if raw.get(k)}
        if keep:
            evidence[rid] = (keep, j.get("redemption_deadline"))
        rows.append((rid, key, county, pid, j.get("street_address"), ds.get("tier"), ds.get("lane"),
                     bool(signals & DEATH_HEIR_TITLE or owner_names_a_death(j.get("owner_name"))
                          or raw.get("heir_estate")),
                     bool(signals - TAX_ONLY)))
    suspicious = frozenset(k for k, v in addresses.items() if len(v) >= 4)

    groups = defaultdict(list)
    for row in rows:
        rid, key, county, pid, street = row[:5]
        li = SimpleNamespace(state="SC", county=county, parcel_id=pid, dedupe_key=lambda k=key: k)
        gk = _parcel_key(li, suspicious)
        groups[f"id:{rid}" if gk.startswith("id:") else gk].append(row)

    def full_rows(ids):
        """Every row of an "over" parcel again, whole: a bill on any of them blocks "over"."""
        for rid in ids:
            j = json.loads(db.execute("select doc from listings where id=?", (rid,)).fetchone()[0])
            yield j.get("raw") or {}, j.get("redemption_deadline"), j.get("source")

    buckets, parcels, counties = Counter(), Counter(), defaultdict(Counter)
    why = Counter()
    tiers, reasons = Counter(), Counter()
    out = REPO / "data" / f"sc_tax_sale_sold_{args.today.isoformat()}.tsv"
    out.parent.mkdir(exist_ok=True)
    with out.open("w") as f:
        f.write("id\tdedupe_key\tcounty\tstatus\tsale_date\tredeem_by\tstored_tier\tstored_lane\t"
                "action\tdeath_heir_title\tany_non_tax_signal\n")
        for group in groups.values():
            st = sc_tax_sale_status([evidence[r[0]] for r in group if r[0] in evidence], args.today)
            if not st:
                continue
            if st["status"] == "over":
                st = sc_tax_sale_status(list(full_rows([r[0] for r in group])), args.today)
            status = st["status"]
            if st.get("why"):
                why[st["why"]] += len(group)
            parcels[status] += 1
            death = any(r[7] for r in group)
            other = any(r[8] for r in group)
            for rid, key, county, _p, _s, tier, lane, _d, _o in group:
                county = (county or "?").replace(" County", "").strip().title()
                lane = lane or "distressed"
                if status == "redeemed":
                    action = "none"
                elif status == "date_unknown":
                    action = "label"
                elif lane == "foreclosure":
                    action = "label_foreclosure_lane_kept"
                elif tier in ("HOT", "WARM"):
                    action = "label_and_to_cold"
                else:
                    action = "label_already_cold_or_unscored"
                buckets[status] += 1
                counties[county][status] += 1
                tiers[(status, tier or "none")] += 1
                if death:
                    reasons[(status, "death_heir_title")] += 1
                if other:
                    reasons[(status, "any_non_tax_signal")] += 1
                f.write(f"{rid}\t{key}\t{county}\t{status}\t{st['sale_date'] or ''}\t{st['redeem_by'] or ''}\t"
                        f"{tier or ''}\t{lane}\t{action}\t{int(death)}\t{int(other)}\n")

    order = ["over", "redeemable", "date_unknown", "redeemed"]
    print(f"DRY RUN today={args.today} SC rows read={len(rows)} undo list={out}")
    print("rows by status:", {k: buckets[k] for k in order})
    print("parcel groups by status:", {k: parcels[k] for k in order})
    print("date_unknown rows by reason:", dict(why.most_common()))
    print("rows by status and stored tier:")
    for k in order:
        print(f"  {k}:", {t: n for (s, t), n in sorted(tiers.items()) if s == k})
    print("rows that would leave HOT/WARM:",
          sum(n for (s, t), n in tiers.items() if s in SOLD_OUT_OF_DISTRESS and t in ("HOT", "WARM")))
    for label in ("death_heir_title", "any_non_tax_signal"):
        print(f"rows with {label}:", {k: reasons[(k, label)] for k in order})
    print("county\t" + "\t".join(order) + "\ttotal")
    for c, t in sorted(counties.items(), key=lambda x: -sum(x[1].values())):
        print(c + "\t" + "\t".join(str(t[k]) for k in order) + f"\t{sum(t.values())}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
