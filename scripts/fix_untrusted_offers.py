#!/usr/bin/env python3
"""No offer figures without a trusted value, and no building-only "assessor value" on a last sale.
Dry run by default.

  offers     calc.offer_low/target/max, est_resale_as_is, est_gross_margin and the deal verdict are
             removed where the row has no ARV (absent or withheld) or the county figure behind them is
             contradicted (grading.county_figure_doubtful). A contradicted comp ARV alone keeps them
             (the 2026-11-10 rule).
  last-sale  Spartanburg raw.last_sale (basis assessor_value) holding the building figure alone,
             with a land figure also held: replaced by the county's land-plus-building value when
             the county cache states it, else the amount is dropped (basis date_only).

The patch is worked out from the live row at apply time. --apply writes an undo file holding the
old blocks; --undo FILE [--apply] puts them back.
"""
import argparse, collections, json, sys, time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(REPO / "src")]
from foreclosure_scraper import board_db, parcel_cache  # noqa: E402
from foreclosure_scraper.valuation import grading as G  # noqa: E402
from foreclosure_scraper.web_artifact import board_lock, patch_rows_by_id  # noqa: E402

UNDO_DIR = REPO / "data" / "undo"
FIELDS = G.OFFER_FIELDS + G.ARV_VERDICT_FIELDS
BATCH = 5000


def _num(v):
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def offer_block(raw: dict) -> dict | None:
    """The calc block without offer figures, or None when the row needs no change."""
    calc = raw.get("calc")
    if not isinstance(calc, dict) or not any(calc.get(f) is not None for f in FIELDS):
        return None
    level = G.arv_trust(sorted(calc.get("arv_flags") or []), calc.get("arv_expected"), calc.get("arv_withheld"))
    if not G.offers_untrusted(level, calc.get("arv_expected"), calc.get("arv_flags"), calc.get("as_is_value")):
        return None
    out = {k: v for k, v in calc.items() if k not in FIELDS}
    out["notes"] = [*(out.get("notes") or []), G.OFFER_NOTE]
    return out


def last_sale_block(raw: dict, county_total) -> dict | None:
    sale, split = raw.get("last_sale"), raw.get("value_split") or {}
    if not isinstance(sale, dict) or sale.get("basis") != "assessor_value":
        return None
    amount, bldg, land = _num(sale.get("amount")), _num(split.get("building_value")), _num(split.get("land_value"))
    if not (amount and bldg and land) or abs(amount - bldg) > 1:
        return None
    total = _num(county_total)
    if total and abs(total - land - bldg) <= 1:
        return {**sale, "amount": total}
    return {**sale, "amount": None, "basis": "date_only"}


def plan_row(row: dict, total_of) -> tuple[dict, dict]:
    """(new raw blocks, old raw blocks) for one row."""
    raw, new = row.get("raw") or {}, {}
    calc = offer_block(raw)
    if calc:
        new["calc"] = calc
    if row.get("state") == "SC" and str(row.get("county") or "").startswith("Spartanburg"):
        sale = last_sale_block(raw, total_of(row) if (raw.get("last_sale") or {}).get("basis") == "assessor_value" else None)
        if sale:
            new["last_sale"] = sale
    return new, {k: raw[k] for k in new}


def county_total(row):
    return (parcel_cache.lookup("Spartanburg", row.get("parcel_id"), "SC") or {}).get("market_value")


QUERY = ("SELECT id, dedupe_key, state, county, doc, shared_refs FROM listings WHERE "
         + " OR ".join(f"json_extract(doc,'$.raw.calc.{f}') IS NOT NULL" for f in FIELDS)
         + " OR json_extract(doc,'$.raw.last_sale.basis')='assessor_value'")


def scan(conn, total_of=county_total):
    shared = board_db._Shared(conn)  # noqa: SLF001
    for lid, key, state, county, doc, refs in conn.execute(QUERY):
        row = shared.inflate(json.loads(doc), refs)
        new, old = plan_row(row, total_of)
        if new:
            yield lid, key, row, new, old


def write(patches: dict) -> int:
    done, ids = 0, sorted(patches)
    for k in range(0, len(ids), BATCH):
        part = {i: patches[i] for i in ids[k:k + BATCH]}
        with board_lock(REPO, owner="fix_untrusted_offers", wait=1800, poll=10):
            res = patch_rows_by_id(part, {"fix_untrusted_offers": f"{len(part)} ids"}, docs_dir=REPO / "docs")
        done += int(res.get("applied") or 0)
        print(f"applied {done:,} of {len(ids):,}", flush=True)
    return done


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--undo", default="")
    ap.add_argument("--ids-out", default="")
    ap.add_argument("--cache-dir", default="")
    a = ap.parse_args(argv)
    if a.cache_dir:
        parcel_cache.CACHE_DIR = Path(a.cache_dir)
    if a.undo:
        patches = {}
        for line in open(a.undo):
            u = json.loads(line)
            patches[u["id"]] = {"raw": u["old"], "_expect_key": u["key"]}
        print(f"RESTORED: {write(patches):,}" if a.apply else f"DRY RUN: {len(patches):,} rows.")
        return 0
    conn = board_db.connect_ro(board_db.db_path())
    patches, c, ids, undo = {}, collections.Counter(), [], None
    if a.apply:
        UNDO_DIR.mkdir(parents=True, exist_ok=True)
        path = UNDO_DIR / f"fix_untrusted_offers_{time.strftime('%Y%m%dT%H%M%S')}.jsonl"
        undo = open(path, "w")
        print(f"undo file: {path}")
    for lid, key, row, new, old in scan(conn):
        tier = (row["raw"].get("distress_stack") or {}).get("tier")
        ids.append(lid)
        c["rows"] += 1
        c[f"tier {tier}"] += 1
        if "calc" in new:
            c["offers removed"] += 1
            c["deal verdict removed"] += "deal_status" in old["calc"]
            c["county value still shown as-is"] += (row["raw"].get("equity") or {}).get("value_as_is") is not None
            c["spartanburg offers removed"] += str(row.get("county")).startswith("Spartanburg")
        if "last_sale" in new:
            c[f"last sale {'replaced' if new['last_sale']['amount'] else 'amount dropped'}"] += 1
        if undo:
            undo.write(json.dumps({"id": lid, "key": key, "old": old}, default=str) + "\n")
            patches[lid] = {"raw": new, "_expect_key": key}
    print(dict(sorted(c.items())))
    if a.ids_out:
        Path(a.ids_out).write_text(json.dumps(sorted(ids)))
    if not a.apply:
        print("DRY RUN: nothing written.")
        return 0
    undo.close()
    print(f"APPLIED: {write(patches):,} rows.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
