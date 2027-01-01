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

Held back (review 2026-12-29):
  Rutherford's layer total is the present-use value where a deferment applies, so market value is
          total + Total_Value_Deferred, read from --deferred; a parcel not in that file is left alone.
  A row whose county house number differs from its own may sit on the wrong parcel: no value or
          vacant write, and none where the row has a house number but the parcel is a vacant
          "0 ..." lot worth under half. A balance is written less its not-yet-late part, and not at
          all when it is over 5% from the row's own county-confirmed total. ROW_HOLD rows are not touched; OWED_HOLD balances look like another
          account's wildfire bill and are not copied until checked.

After the two steps below, run --refresh-equity IDS.json [--apply]: the scorer leaves heir-estate
parcels alone, so their equity block would otherwise keep the old figures.

Dry run by default. --apply writes by row id under the board lock with an undo file; --undo FILE
[--apply] puts the old values back. --ids-out lists changed rows for, in this order:
  scripts/recompute_valuation_streaming.py --ids-file IDS.txt --apply
  scripts/score_board_streaming.py --only-ids IDS.json --apply
"""
from __future__ import annotations

import argparse
import copy
import csv
import html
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
ROW_HOLD = frozenset({160159, 938059})
OWED_HOLD = frozenset({
    9206, 292288, 292685, 293378, 294951, 295250, 295663, 295853, 296547, 297381, 297855, 298648,
    300231, 300646, 913462, 292806, 294037, 296662, 297012, 298950, 299109, 300621})
DEFERRED = REPO / "data" / "plans" / "rutherford_deferred_2026-12-29.json"


def num(v) -> float:
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def off(a, b, pct: float = 0.05) -> bool:
    return bool(num(a) and num(b)) and abs(num(a) - num(b)) / num(b) > pct


def corrupt_bill(raw: dict) -> bool:
    """A county tax-feed year whose amount due on ONE bill is far above what that bill was for
    (more than 10% a year plus $75): the feed's figure is broken, so nothing is copied from it."""
    this_year = date.today().year
    for block in raw.values():
        if not isinstance(block, dict):
            continue
        for y in block.get("years_detail") or ():
            if not isinstance(y, dict) or len(y.get("bills") or ()) != 1:
                continue
            due, billed = num(y.get("amount_due")), num(y.get("original_due"))
            age = max(this_year - int(num(y.get("year")) or this_year), 1)
            if billed > 0 and due > billed * (1 + 0.10 * age) + 75:
                return True
    return False


def fix_owed(row: dict, raw: dict) -> str:
    ao = raw.get("amount_owed")
    if not isinstance(ao, dict) or ao.get("source") not in ("judgment", "tax_owed"):
        return ""
    if row.get("listing_type") in _COURT_OR_LIEN_TYPES or other_lien_listing(row):
        return ""
    if ao["source"] == "judgment" and not ("nc_heir_estate" in str(row.get("source"))
                                           or is_standing_tax_roll_row(row)):
        return ""          # a judgment figure from another source may be a real lien
    if corrupt_bill(raw):
        return ""          # left for a person
    owed = raw.get("tax_owed") if isinstance(raw.get("tax_owed"), dict) else {}
    check = next((r for r in records_of(raw) if r.get("signal") == "tax_lien"), None)
    paid = bool(check and check.get("verdict") in ("stale", "refuted") and not bill_not_late(check))
    # the current bill is inside the balance until it is late; it is not owed as delinquent yet
    balance = round(num(owed.get("balance")) - num(owed.get("not_yet_late_amount")), 2)
    new = None
    if num(owed.get("balance")) > 0 and balance <= 0 and not paid:
        return ""          # nothing but a bill that is not late: left for a person
    if balance > 0 and not paid:
        new = _tax_owed_promotion(dict(raw, amount_owed=None, tax_owed=dict(owed, balance=balance)), row)
        counted = county_total(raw)
        if new and counted and off(new["value"], counted):
            return ""      # the row's own county-confirmed record says a different figure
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


def county_total(raw: dict) -> float:
    """The past-due total the row's own confirmed county check states, or 0."""
    for rec in records_of(raw):
        if rec.get("signal") != "tax_lien" or rec.get("verdict") != "confirmed":
            continue
        ev = rec.get("evidence") or {}
        for key in ("total_late_balance", "total_delinquent"):
            if num(ev.get(key)) > 0:
                return num(ev[key])
        for key in ("late_years_owed", "delinquent_by_year"):
            if isinstance(ev.get(key), dict):
                total = sum(num(v) for v in ev[key].values())
                if total > 0:
                    return total
    return 0.0


def cache_of(row: dict) -> dict:
    if not row.get("parcel_id") or not row.get("county"):
        return {}
    try:
        return parcel_cache.lookup(row["county"], row["parcel_id"], row.get("state")) or {}
    except Exception:  # noqa: BLE001 - no cache for this county
        return {}


def house_number(text) -> str:
    m = re.match(r"\s*(\d+)", html.unescape(str(text or "")))
    n = m.group(1) if m else ""
    return "" if not n.strip("0") or n.startswith("9999") else n.lstrip("0")


def other_house(row: dict, cache: dict) -> bool:
    mine, county = house_number(row.get("street_address")), house_number(cache.get("address"))
    return bool(mine and county and mine != county)


def vacant_lot_beside(row: dict, cache: dict) -> bool:
    """The row has a house number, but its parcel id is a vacant "0 ..." lot worth far less: the
    house is on another parcel."""
    county_address = html.unescape(str(cache.get("address") or "")).strip()
    return bool(house_number(row.get("street_address"))
                and re.match(r"0+(\s|$)", county_address)
                and str(cache.get("land_use") or "").strip().upper().startswith("VACANT")
                and 0 < num(cache.get("market_value")) < 0.5 * num(row.get("market_value")))


def fix_value(row: dict, raw: dict, cache: dict, today: date, deferred: dict | None = None) -> str:
    if row.get("state") != "NC" or other_house(row, cache) or vacant_lot_beside(row, cache):
        return ""          # SC assessed and taxable values are ratios of market, not errors
    check = raw.get("value_check") if isinstance(raw.get("value_check"), dict) else {}
    layer, market = num(cache.get("market_value")), num(row.get("market_value"))
    if layer < MIN_VALUE:
        layer = 0.0
    put_off = None
    if row.get("county") == "Rutherford":
        put_off = (deferred or {}).get(str(row.get("parcel_id") or "").strip())
        if put_off is None:
            return ""          # without the deferred figure the layer total may be the use value
    fields = ("market_value", "tax_value", "assessed_value")
    if put_off and num(put_off.get("deferred")) > 0:
        county, basis, fields = num(put_off["total"]) + num(put_off["deferred"]), "layer_plus_deferred", ("market_value",)
    elif check.get("status") == "county_page" and num(check.get("county_value")) >= MIN_VALUE:
        county, basis = num(check["county_value"]), "bill"
    elif layer and market and (not off(market, layer, 0.01) or row.get("county") == "Rutherford"):
        county, basis = layer, "layer"
    else:
        if off(market, layer, 0.25) and check.get("status") not in ("unverified", "county_page"):
            raw["value_check"] = {"status": "unverified", "county_value": layer, "board_value": market,
                                  "checked_at": today.isoformat()}
            return "value: marked unverified"
        return ""
    changed = [f for f in fields if off(row.get(f), county)]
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
    if other_house(row, cache) or vacant_lot_beside(row, cache):
        return ""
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
    address = " ".join(html.unescape(str(cache.get("address") or "")).split())
    m = re.match(r"(\d+)\s+(.*)", address)
    if not address or (m and m.group(1).strip("0") and not m.group(1).startswith("9999")):
        return ""          # no county text, or a real house number (a fill, not handled here)
    road = m.group(2) if m else address
    if not re.search(r"[A-Za-z]{2}", road):
        return ""          # filler such as "0": there is no road name to show
    raw["situs_road_only"] = {"road": road, "reason": "none_published",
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


def equity_patches(ids: list, conn, shared) -> tuple[dict, list]:
    """(patches, undo) that bring raw.equity up to the row's current figures."""
    from foreclosure_scraper.enrichment_equity import enrich_equity
    from foreclosure_scraper.models import Listing
    patches, undo = {}, []
    for lid in ids:
        rec = conn.execute("SELECT dedupe_key, doc, shared_refs FROM listings WHERE id = ?", (lid,)).fetchone()
        if not rec:
            continue
        try:
            li = Listing.model_validate(shared.inflate(json.loads(rec[1]), rec[2]))
            old = copy.deepcopy(li.raw.get("equity"))
            enrich_equity([li])
        except Exception:  # noqa: BLE001 - that row keeps its stored block
            continue
        new = li.raw.get("equity")
        if new != old:
            patches[lid] = {"_expect_key": rec[0], "raw": {"equity": board_db.DELETE_RAW_FIELD if new is None else new}}
            undo.append({"id": lid, "key": rec[0], "old": {"raw": {"equity": old}}})
    return patches, undo


def change_for(row: dict, parts: set, accounts: dict, lid: int, today: date,
               deferred: dict | None = None) -> tuple[dict, dict, list]:
    """(patch, old values, reasons) for one stored record."""
    if lid in ROW_HOLD:
        return {}, {}, []
    old_row = copy.deepcopy(row)
    raw = row.get("raw") if isinstance(row.get("raw"), dict) else {}
    cache = cache_of(row)
    why = []
    if "account" in parts:
        why.append(fix_account(row, raw, accounts.get(lid)))
    if "owed" in parts and lid not in OWED_HOLD:
        why.append(fix_owed(row, raw))
    if "value" in parts:
        why.append(fix_value(row, raw, cache, today, deferred))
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
        with board_lock(REPO, owner="fix_hot_county_check", wait=1800, poll=10, exclusive=True):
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
    ap.add_argument("--deferred", default=str(DEFERRED), help="Rutherford total and deferred value by parcel")
    ap.add_argument("--refresh-equity", default="", help="JSON list of row ids: recompute raw.equity only")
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
    if args.refresh_equity:
        conn = board_db.connect_ro(board_db.db_path())
        patches, undo = equity_patches(json.loads(Path(args.refresh_equity).read_text()), conn, board_db._Shared(conn))
        print(f"equity blocks to rewrite: {len(patches):,}")
        return finish(patches, undo, args.apply)
    parts = {p.strip() for p in args.only.split(",") if p.strip()}
    deferred = json.loads(Path(args.deferred).read_text()) if Path(args.deferred).exists() else {}
    if "value" in parts and not deferred:
        print("no Rutherford deferred file: Rutherford values are left alone")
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
        patch, old, why = change_for(row, parts, accounts, lid, today, deferred)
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
    return finish(patches, undo, args.apply)


def finish(patches: dict, undo: list, apply: bool) -> int:
    if not apply:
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
