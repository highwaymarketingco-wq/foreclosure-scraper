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

Where a verdict (or a grade line quoting an offer) goes, raw.grade is recomputed. --apply re-reads
each batch under the exclusive board lock and works the patch out from the row as it is then. It
writes an undo file with the old and new blocks; --undo FILE [--apply] puts the old ones back on
rows still holding the new ones.
"""
import argparse, collections, contextlib, json, sqlite3, sys, time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(REPO / "src")]
from foreclosure_scraper import board_db, parcel_cache  # noqa: E402
from foreclosure_scraper.models import Listing  # noqa: E402
from foreclosure_scraper.valuation import calc as vcalc  # noqa: E402
from foreclosure_scraper.valuation import grading as G  # noqa: E402
from foreclosure_scraper.web_artifact import board_lock, patch_rows_by_id  # noqa: E402

UNDO_DIR = REPO / "data" / "undo"
FIELDS = G.OFFER_FIELDS + G.ARV_VERDICT_FIELDS
BATCH = 5000
MIN_CACHE_ROWS = 50_000     # an empty or half-built cache would drop every last-sale amount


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


def grade_block(row: dict, new_calc: dict) -> dict | None:
    """raw.grade worked out again from the calc block without offers, when the old one still
    speaks of them (or of the verdict just removed)."""
    raw = row.get("raw") or {}
    old = raw.get("grade")
    if not isinstance(old, dict):
        return None
    lines = " ".join(str(x) for x in old.get("rationale") or [])
    if ("deal_status" not in (raw.get("calc") or {}) and "offer" not in lines.lower()
            and "of as-is value" not in lines):
        return None
    li = Listing.model_validate({**row, "raw": json.loads(json.dumps({**raw, "calc": new_calc}))})
    calc = vcalc.Calc(**{k: v for k, v in new_calc.items() if k in vcalc.Calc.__dataclass_fields__})
    calc.notes = list(calc.notes or [])
    new = G.to_dict(G.grade(li, calc))
    return new if new != old else None


def plan_row(row: dict, total_of) -> tuple[dict, dict]:
    """(new raw blocks, old raw blocks) for one row."""
    raw, new = row.get("raw") or {}, {}
    calc = offer_block(raw)
    if calc:
        new["calc"] = calc
        grade = grade_block(row, calc)
        if grade:
            new["grade"] = grade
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


def cache_rows() -> int:
    path = parcel_cache._db_path("Spartanburg", "SC")  # noqa: SLF001
    try:
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            return con.execute("select count(*) from parcels where market_value > 0").fetchone()[0]
        finally:
            con.close()
    except sqlite3.Error:
        return 0


def scan(conn, total_of=county_total, ids=None):
    shared = board_db._Shared(conn)  # noqa: SLF001
    q, args = QUERY, ()
    if ids is not None:
        q = ("SELECT id, dedupe_key, state, county, doc, shared_refs FROM listings WHERE id IN "
             f"({','.join('?' * len(ids))})")
        args = tuple(ids)
    for lid, key, state, county, doc, refs in conn.execute(q, args):
        row = shared.inflate(json.loads(doc), refs)
        new, old = plan_row(row, total_of)
        if new:
            yield lid, key, row, new, old


def _locked():
    return board_lock(REPO, owner="fix_untrusted_offers", wait=1800, poll=10, exclusive=True)


def _send(patches: dict, tally: collections.Counter) -> None:
    if not patches:
        return
    res = patch_rows_by_id(patches, {"fix_untrusted_offers": f"{len(patches)} ids"}, docs_dir=REPO / "docs")
    for k in ("applied", "stale", "not_found"):
        tally[k] += int(res.get(k) or 0)


def apply_batches(ids: list, undo) -> collections.Counter:
    """Each batch is read, patched and written while no other writer holds the board."""
    tally = collections.Counter()
    for k in range(0, len(ids), BATCH):
        with _locked():
            conn = board_db.connect_ro(board_db.db_path())
            patches, part = {}, ids[k:k + BATCH]
            here = conn.execute(f"SELECT count(*) FROM listings WHERE id IN ({','.join('?' * len(part))})",
                                part).fetchone()[0]
            tally["not_found"] += len(part) - here
            for lid, key, _row, new, old in scan(conn, ids=part):
                undo.write(json.dumps({"id": lid, "key": key, "old": old, "new": new}, default=str) + "\n")
                patches[lid] = {"raw": new, "_expect_key": key}
            conn.close()
            undo.flush()
            _send(patches, tally)
        print(f"applied {tally['applied']:,}", flush=True)
    return tally


def restore(path: str, apply: bool) -> int:
    entries = {}
    for line in open(path):
        u = json.loads(line)
        entries[u["id"]] = u
    ids, tally = sorted(entries), collections.Counter()
    for k in range(0, len(ids), BATCH):
        part = ids[k:k + BATCH]
        with _locked() if apply else contextlib.nullcontext():
            conn = board_db.connect_ro(board_db.db_path())
            shared, patches = board_db._Shared(conn), {}  # noqa: SLF001
            q = f"SELECT id, doc, shared_refs FROM listings WHERE id IN ({','.join('?' * len(part))})"
            for lid, doc, refs in conn.execute(q, part):
                raw = shared.inflate(json.loads(doc), refs).get("raw") or {}
                u = entries[lid]
                if any(raw.get(b) != v for b, v in u["new"].items()):
                    tally["left: changed since"] += 1
                    continue
                patches[lid] = {"raw": u["old"], "_expect_key": u["key"]}
            conn.close()
            tally["to restore"] += len(patches)
            if apply:
                _send(patches, tally)
    print(dict(tally))
    if not apply:
        print("DRY RUN: nothing written.")
    return 1 if tally["stale"] or tally["not_found"] or tally["left: changed since"] else 0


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
        return restore(a.undo, a.apply)
    if cache_rows() < MIN_CACHE_ROWS:
        print(f"REFUSED: no Spartanburg parcel cache in {parcel_cache.CACHE_DIR}; pass --cache-dir.")
        return 2
    conn = board_db.connect_ro(board_db.db_path())
    c, ids = collections.Counter(), []
    for lid, key, row, new, old in scan(conn):
        ids.append(lid)
        c["rows"] += 1
        c[f"tier {(row['raw'].get('distress_stack') or {}).get('tier')}"] += 1
        if "calc" in new:
            c["offers removed"] += 1
            c["deal verdict removed"] += "deal_status" in old["calc"]
            c["county value still shown as-is"] += (row["raw"].get("equity") or {}).get("value_as_is") is not None
            c["spartanburg offers removed"] += str(row.get("county")).startswith("Spartanburg")
        c["grade recomputed"] += "grade" in new
        if "last_sale" in new:
            c[f"last sale {'replaced' if new['last_sale']['amount'] else 'amount dropped'}"] += 1
            amount = new["last_sale"]["amount"]
            c["last sale: market value still building-only"] += bool(amount) and abs(_num(row.get("market_value")) - amount) > 1
    conn.close()
    print(dict(sorted(c.items())))
    if a.ids_out:
        Path(a.ids_out).write_text(json.dumps(sorted(ids)))
    if not a.apply:
        print("DRY RUN: nothing written.")
        return 0
    UNDO_DIR.mkdir(parents=True, exist_ok=True)
    path = UNDO_DIR / f"fix_untrusted_offers_{time.strftime('%Y%m%dT%H%M%S')}.jsonl"
    print(f"undo file: {path}")
    with open(path, "w") as undo:
        tally = apply_batches(sorted(ids), undo)
    print(f"APPLIED: {tally['applied']:,}  stale: {tally['stale']:,}  not found: {tally['not_found']:,}")
    return 1 if tally["stale"] or tally["not_found"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
