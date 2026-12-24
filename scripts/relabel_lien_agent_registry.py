#!/usr/bin/env python3
"""Lien-agent registry rows stop being typed tax lien (owner decision 2026-12-24).

An "Appointment of Lien Agent" filing (source liensnc) is a construction-lien notice, not a tax
record, but the producer typed every such row tax_lien (57,684 rows). They become listing_type
'unknown' with raw['lien_agent_registry'] saying what was changed. The owner's limit: a row that
carries a real county tax record keeps the tax lien type. That is (keep_reason):

  * a county tax block that shows unpaid tax (a county's own delinquent/bill block, a two-year
    block with years, tax_aging_surfaced 'delinquent'); a block that only says "no record" or
    "name search unconfirmed" is not one;
  * a county site check that confirmed the tax claim;
  * a tax balance on the row, unless the county check says it was paid or never there.

  (default) [--apply]          by row id, undo file first, read back. No score is written.
  --ids-out FILE               write the ids that would be relabelled (for a tier preview)
  --undo UNDO.jsonl [--apply]
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from collections import Counter
from datetime import date
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))

from foreclosure_scraper import board_db  # noqa: E402
from foreclosure_scraper.board_db import DELETE_RAW_FIELD  # noqa: E402

NOTE = "lien_agent_registry"
COUNTY_BLOCKS = ("dare_delinquent_tax", "alamance_tax_bills", "watauga_delinquent_tax", "davie_delinquent_tax",
                 "multi_year_delinquent_tax", "rutherford_tax", "nc_tax_lien_ad", "nc_columbus_tax",
                 "nc_its_public_tax", "nc_ptscloud_delinquent_tax", "nc_county_pdf_delinquent_tax",
                 "rowan_delinquent_tax", "guilford_tax_foreclosure", "tax_sale_status", "ustaxdata_delinquent_tax")
NOT_A_RECORD = {"no_record", "name_search_unconfirmed", "not_found", "no_match", "error", "current", "paid"}
_SHOWS = ("bills", "years_unpaid", "balance", "total_due", "years", "unpaid_bill_years", "delinquent_years",
          "amount_due", "total_owed", "by_year", "years_delinquent")


def _shows_unpaid(block) -> bool:
    if not isinstance(block, dict) or not block:
        return False
    if str(block.get("status") or "").lower() in NOT_A_RECORD:
        return False
    return any(block.get(k) not in (None, "", [], {}, 0, 0.0) for k in _SHOWS) or \
        str(block.get("status") or "").lower() in ("delinquent", "unpaid", "in_tax_foreclosure")


def _latest_tax_check(raw: dict) -> str:
    recs = raw.get("verification")
    recs = list(recs.values()) if isinstance(recs, dict) else (recs or [])
    tax = [r for r in recs if isinstance(r, dict) and r.get("signal") == "tax_lien" and r.get("verdict")]
    if tax:
        return str(max(tax, key=lambda r: str(r.get("checked_at") or "")).get("verdict"))
    tc = raw.get("tax_county_check")
    return str(tc.get("verdict") or "") if isinstance(tc, dict) else ""


def keep_reason(raw: dict):
    """Why the row keeps the tax lien type, or None."""
    for k in COUNTY_BLOCKS:
        if _shows_unpaid(raw.get(k)):
            return "county tax block"
    if (isinstance(raw.get("guilford_tax_foreclosure"), dict) and raw["guilford_tax_foreclosure"]) \
            or (isinstance(raw.get("tax_sale_status"), str) and raw["tax_sale_status"].strip()):
        return "county tax foreclosure record"
    ty = raw.get("two_year_delinquent")
    if isinstance(ty, dict) and (ty.get("years") or ty.get("is_two_year_plus") or ty.get("oldest_year")):
        return "county tax block"
    ta = raw.get("tax_aging_surfaced")
    if isinstance(ta, dict) and str(ta.get("status") or "").lower() == "delinquent":
        return "county tax block"
    check = _latest_tax_check(raw)
    if check == "confirmed":
        return "county check confirmed"
    to = raw.get("tax_owed")
    if isinstance(to, dict) and to.get("balance"):
        if check in ("stale", "refuted"):
            return None                          # the county says paid, or never owed
        return "tax balance on the row"
    return None


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--ids-out", default="")
    ap.add_argument("--undo", default="")
    args = ap.parse_args(argv)
    today = date.today().isoformat()
    ro = sqlite3.connect(f"file:{board_db.db_path()}?mode=ro", uri=True)
    plan, undo, n = {}, [], Counter()
    if args.undo:
        for line in open(args.undo):
            u = json.loads(line)
            r = ro.execute("select dedupe_key, doc from listings where id=?", (u["id"],)).fetchone()
            d = json.loads(r[1]) if r else {}
            if not r or r[0] != u["key"] or d.get("listing_type") != "unknown" or NOTE not in (d.get("raw") or {}):
                n["left: row gone, re-keyed or changed since"] += 1
                continue
            raw = {NOTE: DELETE_RAW_FIELD}
            if u.get("tax_label") is not None:
                raw["tax_label"] = u["tax_label"]
            plan[u["id"]] = {"_expect_key": u["key"], "listing_type": u["listing_type"], "raw": raw}
            n[f"put back to {u['listing_type']}"] += 1
    else:
        q = ("select id, dedupe_key, doc from listings where source like '%liensnc' "
             "and json_extract(doc,'$.listing_type')='tax_lien'")
        for i, key, doc in ro.execute(q):
            d = json.loads(doc)
            raw = d.get("raw") if isinstance(d.get("raw"), dict) else {}
            tier = (raw.get("distress_stack") or {}).get("tier") if isinstance(raw.get("distress_stack"), dict) else None
            why = keep_reason(raw)
            if why:
                n[f"stays tax lien: {why} | stored tier {tier}"] += 1
                continue
            n[f"relabel | stored tier {tier}"] += 1
            patch = {NOTE: {"relabelled": today, "was_type": "tax_lien", "decision": "owner 2026-12-24",
                            "why": "an appointment-of-lien-agent filing is not a tax record; the row holds no county tax record"}}
            if "tax_label" in raw:
                patch["tax_label"] = DELETE_RAW_FIELD
            plan[i] = {"_expect_key": key, "listing_type": "unknown", "raw": patch}
            undo.append({"id": i, "key": key, "listing_type": "tax_lien", "tax_label": raw.get("tax_label")})
    print(("APPLY" if args.apply else "DRY RUN"), "| rows to write", len(plan))
    for k, v in sorted(n.items(), key=lambda x: -x[1]):
        print(f"  {v:6d}  {k}")
    if args.ids_out:
        json.dump(sorted(plan), open(args.ids_out, "w"))
    if not args.apply or not plan:
        return 0
    from foreclosure_scraper.web_artifact import patch_rows_by_id
    if not args.undo:
        up = REPO / "data" / "undo" / f"lien_agent_registry_relabel_undo_{today}_{len(plan)}.jsonl"
        if up.exists():
            print("REFUSED: undo file exists:", up)
            return 2
        up.parent.mkdir(parents=True, exist_ok=True)
        with open(up, "w") as fh:
            for u in undo:
                fh.write(json.dumps(u, default=str) + "\n")
        print("undo written:", up, "| lines", len(undo))
    ids = sorted(plan)
    tot = Counter()
    for a in range(0, len(ids), 5000):
        res = patch_rows_by_id({i: plan[i] for i in ids[a:a + 5000]}, {NOTE: f"{len(plan)} ids"}, docs_dir=REPO / "docs")
        for k in ("applied", "stale", "not_found"):
            v = res.get(k)
            tot[k] += len(v) if isinstance(v, (list, tuple, set, dict)) else int(v or 0)
    print("patched:", dict(tot))
    conn = board_db.connect()
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    conn.close()
    ro2 = sqlite3.connect(f"file:{board_db.db_path()}?mode=ro", uri=True)
    v = Counter()
    for i, p in plan.items():
        d = json.loads(ro2.execute("select doc from listings where id=?", (i,)).fetchone()[0])
        raw = d.get("raw") or {}
        ok = d.get("listing_type") == p["listing_type"] and all(
            (k not in raw) if val is DELETE_RAW_FIELD else (raw.get(k) == val) for k, val in p["raw"].items())
        v["stored as planned" if ok else "DIFFERENT"] += 1
    print("read back:", dict(v))
    return 0 if not v.get("DIFFERENT") else 3


if __name__ == "__main__":
    raise SystemExit(main())
