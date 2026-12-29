#!/usr/bin/env python3
"""Fix the stored facts a county check contradicts on HOT and WARM rows.

  owed    raw.amount_owed (and judgment_amount) follows the row's current property-tax balance on
          rows that are not a court or lien filing; a balance the county check shows paid goes.
  value   NC only. The county's current total is authoritative: the newest bill's Real Value where
          raw.value_check holds it, else the county parcel layer where market_value already equals
          it (Rutherford: the layer itself). Stale market, tax and assessed values are replaced.
          No authoritative figure and the layer is >25% away: marked unverified, nothing replaced.
  vacant  The county layer says the parcel is vacant and the only house size is an estimate from a
          building footprint: the estimate goes, the row is land.
  road    The county publishes a road with no house number and the row has no address: say so.
  account With --wrong-account CSV (the recheck list): rows whose tax figure is another county
          account's lose it and are marked tax_data_unverified.

Dry run by default. --apply writes by row id under the board lock with an undo file; --undo FILE
[--apply] puts the old values back. --ids-out lists changed rows for, in this order:
  scripts/recompute_valuation_streaming.py --ids-file IDS.txt --apply
  scripts/score_board_streaming.py --only-ids IDS.json --apply
"""
from __future__ import annotations

import argparse
import copy
import csv
import json
import re
import sys
import time
from collections import Counter
from datetime import date
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))

from foreclosure_scraper import board_db, parcel_cache  # noqa: E402
from foreclosure_scraper.enrichment_amount_owed import (  # noqa: E402
    _COURT_OR_LIEN_TYPES, _tax_owed_promotion, is_standing_tax_roll_row)
from foreclosure_scraper.verification.core import bill_not_late, records_of  # noqa: E402
from foreclosure_scraper.verification.verifiers._tax_common import other_lien_listing  # noqa: E402
from foreclosure_scraper.web_artifact import board_lock, patch_rows_by_id  # noqa: E402

UNDO_DIR = REPO / "data" / "undo"
PARTS = ("owed", "value", "vacant", "road", "account")
FIELDS = ("judgment_amount", "market_value", "tax_value", "assessed_value", "living_sqft", "property_kind")
#: a county total under this is a placeholder (Rutherford prints 100 on some parcels), not a value
MIN_VALUE = 1000.0
HOUSE_KINDS = ("single_family", "mobile", "townhouse", "multi_family")


def num(v) -> float:
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def off(a, b, pct: float = 0.05) -> bool:
    return bool(num(a) and num(b)) and abs(num(a) - num(b)) / num(b) > pct


def fix_owed(row: dict, raw: dict) -> str:
    ao = raw.get("amount_owed")
    if not isinstance(ao, dict) or ao.get("source") not in ("judgment", "tax_owed"):
        return ""
    if row.get("listing_type") in _COURT_OR_LIEN_TYPES or other_lien_listing(row):
        return ""
    if ao["source"] == "judgment" and not ("nc_heir_estate" in str(row.get("source"))
                                           or is_standing_tax_roll_row(row)):
        return ""          # a judgment figure from another source may be a real lien
    owed = raw.get("tax_owed") if isinstance(raw.get("tax_owed"), dict) else {}
    check = next((r for r in records_of(raw) if r.get("signal") == "tax_lien"), None)
    paid = bool(check and check.get("verdict") in ("stale", "refuted") and not bill_not_late(check))
    balance = num(owed.get("balance"))
    new = None
    if balance > 0 and not paid:
        new = _tax_owed_promotion(dict(raw, amount_owed=None), row)
    elif not paid and not (ao["source"] == "tax_owed"):
        return ""          # no balance and no county answer: nothing proves the figure wrong
    if new and abs(num(ao.get("value")) - new["value"]) < 0.01 and ao["source"] == "tax_owed":
        return ""
    if new:
        raw["amount_owed"] = new
    else:
        raw.pop("amount_owed", None)
    if num(row.get("judgment_amount")):
        row["judgment_amount"] = new["value"] if new else None
    return "owed: follows the current balance" if new else "owed: paid or not late, removed"


def cache_of(row: dict) -> dict:
    if not row.get("parcel_id") or not row.get("county"):
        return {}
    try:
        return parcel_cache.lookup(row["county"], row["parcel_id"], row.get("state")) or {}
    except Exception:  # noqa: BLE001 - no cache for this county
        return {}


def fix_value(row: dict, raw: dict, cache: dict, today: date) -> str:
    if row.get("state") != "NC":
        return ""          # SC assessed and taxable values are ratios of market, not errors
    check = raw.get("value_check") if isinstance(raw.get("value_check"), dict) else {}
    layer, market = num(cache.get("market_value")), num(row.get("market_value"))
    if layer < MIN_VALUE:
        layer = 0.0
    if check.get("status") == "county_page" and num(check.get("county_value")) >= MIN_VALUE:
        county, basis = num(check["county_value"]), "bill"
    elif layer and market and (not off(market, layer, 0.01) or row.get("county") == "Rutherford"):
        county, basis = layer, "layer"
    else:
        if off(market, layer, 0.25) and check.get("status") not in ("unverified", "county_page"):
            raw["value_check"] = {"status": "unverified", "county_value": layer, "board_value": market,
                                  "checked_at": today.isoformat()}
            return "value: marked unverified"
        return ""
    changed = [f for f in ("market_value", "tax_value", "assessed_value") if off(row.get(f), county)]
    calc = raw.get("calc") if isinstance(raw.get("calc"), dict) else {}
    stale_as_is = off(calc.get("as_is_value"), county) and str(calc.get("as_is_source") or "").startswith("county")
    if not changed and not stale_as_is:
        return ""
    for f in changed:
        row[f] = county
    raw["value_fix"] = {"county_value": county, "basis": basis, "fields": changed, "at": today.isoformat()}
    return f"value: {basis} figure written" if changed else "value: as-is figure to recompute"


def fix_vacant(row: dict, raw: dict, cache: dict, today: date) -> str:
    foot = raw.get("footprint") if isinstance(raw.get("footprint"), dict) else {}
    if not (str(cache.get("land_use") or "").strip().upper().startswith("VACANT")
            and not num(cache.get("living_sqft")) and foot.get("estimated")
            and row.get("property_kind") in HOUSE_KINDS
            and not (num(row.get("living_sqft")) and off(row["living_sqft"], foot.get("est_living_sqft"), 0.01))):
        return ""
    row["living_sqft"], row["property_kind"] = None, "land"
    raw["vacant_per_county"] = {"land_use": cache["land_use"], "at": today.isoformat()}
    return "vacant: footprint house removed"


def fix_road(row: dict, raw: dict, cache: dict) -> str:
    if str(row.get("street_address") or "").strip() or raw.get("situs_road_only"):
        return ""
    address = str(cache.get("address") or "").strip()
    m = re.match(r"(\d+)\s+(.*)", address)
    if not address or (m and m.group(1).strip("0") and not m.group(1).startswith("9999")):
        return ""          # no county text, or a real house number (a fill, not handled here)
    raw["situs_road_only"] = {"road": m.group(2) if m else address, "reason": "none_published",
                              "note": "the county publishes no house number; never mail or visit this text"}
    return "road: county publishes no house number"


def wrong_account_rows(path: str) -> dict:
    out = {}
    for x in csv.DictReader(open(path)):
        for part in x["reason"].split(" | "):
            if part.startswith("tax_account:") or part.startswith("note: another account's tax block"):
                out[int(x["row_id"])] = (x["county"], x["parcel_id"], part.split(";")[0][:160])
    return out


def fix_account(row: dict, raw: dict, want: tuple | None) -> str:
    if not want or (row.get("county"), str(row.get("parcel_id"))) != want[:2]:
        return ""
    if not (raw.get("tax_owed") or raw.get("amount_owed")):
        return ""
    raw.pop("tax_owed", None)
    raw.pop("amount_owed", None)
    row["judgment_amount"] = None
    raw["tax_data_unverified"] = {"reason": "other_account", "detail": want[2]}
    return "account: another account's tax figure removed"


def change_for(row: dict, parts: set, accounts: dict, lid: int, today: date) -> tuple[dict, dict, list]:
    """(patch, old values, reasons) for one stored record."""
    old_row = copy.deepcopy(row)
    raw = row.get("raw") if isinstance(row.get("raw"), dict) else {}
    cache = cache_of(row)
    why = []
    if "account" in parts:
        why.append(fix_account(row, raw, accounts.get(lid)))
    if "owed" in parts:
        why.append(fix_owed(row, raw))
    if "value" in parts:
        why.append(fix_value(row, raw, cache, today))
    if "vacant" in parts:
        why.append(fix_vacant(row, raw, cache, today))
    if "road" in parts:
        why.append(fix_road(row, raw, cache))
    old_raw = old_row.get("raw") or {}
    patch = {f: row.get(f) for f in FIELDS if row.get(f) != old_row.get(f)}
    undo = {f: old_row.get(f) for f in patch}
    keys = [k for k in set(raw) | set(old_raw) if raw.get(k) != old_raw.get(k)]
    if keys:
        patch["raw"] = {k: raw[k] if k in raw else board_db.DELETE_RAW_FIELD for k in keys}
        undo["raw"] = {k: old_raw.get(k) for k in keys}
    return patch, undo, [w for w in why if w]


def write(patches: dict) -> int:
    done, items = 0, list(patches.items())
    for i in range(0, len(items), 2000):
        chunk = dict(items[i:i + 2000])
        with board_lock(REPO, owner="fix_hot_county_check", wait=1800, poll=10):
            res = patch_rows_by_id(chunk, {"fix_hot_county_check": f"{len(chunk)} ids"}, docs_dir=REPO / "docs")
        done += int(res.get("applied") or 0)
    return done


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--undo", default="")
    ap.add_argument("--only", default=",".join(PARTS))
    ap.add_argument("--wrong-account", default="")
    ap.add_argument("--all-tiers", action="store_true")
    ap.add_argument("--ids-out", default="", help="write PREFIX.json and PREFIX.txt of changed rows")
    ap.add_argument("--plan-out", default="")
    args = ap.parse_args(argv)
    if args.undo:
        patches = {}
        for line in Path(args.undo).read_text().splitlines():
            u = json.loads(line)
            old = dict(u["old"])
            if "raw" in old:
                old["raw"] = {k: board_db.DELETE_RAW_FIELD if v is None else v for k, v in old["raw"].items()}
            patches[u["id"]] = dict(old, _expect_key=u["key"])
        print(f"undo: {len(patches):,} rows")
        print(f"RESTORED: {write(patches):,}" if args.apply else "DRY RUN: nothing written.")
        return 0
    parts = {p.strip() for p in args.only.split(",") if p.strip()}
    accounts = wrong_account_rows(args.wrong_account) if args.wrong_account else {}
    today = date.today()
    conn = board_db.connect_ro(board_db.db_path())
    shared = board_db._Shared(conn)
    c, patches, undo, plan = Counter(), {}, [], []
    q = "SELECT id, dedupe_key, doc, shared_refs FROM listings"
    if not args.all_tiers:
        q += " WHERE doc LIKE '%HOT%' OR doc LIKE '%WARM%'"
    for lid, key, doc, refs in conn.execute(q):
        row = shared.inflate(json.loads(doc), refs)
        tier = ((row.get("raw") or {}).get("distress_stack") or {}).get("tier")
        if not args.all_tiers and tier not in ("HOT", "WARM"):
            continue
        patch, old, why = change_for(row, parts, accounts, lid, today)
        if not patch:
            continue
        for w in why:
            c[w] += 1
        patches[lid] = dict(patch, _expect_key=key)
        undo.append({"id": lid, "key": key, "old": old})
        plan.append({"id": lid, "tier": tier, "why": why})
    for k in sorted(c):
        print(f"  {k}: {c[k]:,}")
    print(f"rows to write: {len(patches):,}")
    if args.plan_out:
        Path(args.plan_out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.plan_out).write_text("".join(json.dumps(p) + "\n" for p in plan))
    if args.ids_out:
        Path(args.ids_out + ".json").write_text(json.dumps(sorted(patches)))
        Path(args.ids_out + ".txt").write_text("".join(f"{i}\n" for i in sorted(patches)))
    if not args.apply:
        print("DRY RUN: nothing written.")
        return 0
    UNDO_DIR.mkdir(parents=True, exist_ok=True)
    path = UNDO_DIR / f"fix_hot_county_check_{time.strftime('%Y%m%dT%H%M%S')}.jsonl"
    path.write_text("".join(json.dumps(u, default=str) + "\n" for u in undo))
    print(f"undo file: {path}")
    print(f"APPLIED: {write(patches):,} rows.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
