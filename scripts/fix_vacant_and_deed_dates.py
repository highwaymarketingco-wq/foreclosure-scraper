#!/usr/bin/env python3
"""Two repairs found by the error-rate audit (R20/R51). Dry run by default.

  vacant  raw.vacant_lot stamped from a county land-use label, on a parcel whose county record
          proves a building (has_building): the stamp is removed.
  deed    SC heir-estate rows whose sale_date is the roll's last deed, not a sale: sale_date is
          cleared and the date kept as raw.heir_estate.last_deed_date.

--apply replays --plan and skips any row that moved since. --undo FILE [--apply] restores.
"""
import argparse, collections, json, re, sys, time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(REPO / "src"), str(REPO / "scripts")]
import error_rate_audit as A  # noqa: E402
from foreclosure_scraper import board_db, parcel_cache  # noqa: E402
from foreclosure_scraper.web_artifact import patch_rows_by_id  # noqa: E402
from foreclosure_scraper.enrichment_vacant_landuse import _is_vacant_land_use, has_building  # noqa: E402
from foreclosure_scraper.web_artifact import board_lock  # noqa: E402

PLAN = REPO / "data" / "plans" / "vacant_and_deed_dates_2026-12-30.json"
UNDO_DIR = REPO / "data" / "undo"
STAMPS = ("parcel_cache_landuse", "parcel_cache_improvement_value")
HEIR = "counties_sc.sc_heir_estate_parcel_cache"


def county_name(c):
    return re.sub(r"\s+county$", "", c or "", flags=re.I).strip()


def built(records, county: str = "", state: str = "") -> bool:
    """Every county record of the parcel shows a building (enrichment_vacant_landuse.has_building)."""
    return bool(records) and all(has_building(
        {"bldg_value": r.get("building"), "year_built": r.get("year_built"), "living_sqft": r.get("living_sqft")},
        county, state) for r in records)


def vacant_patch(row: dict) -> dict:
    patch = {"raw": {"vacant_lot": None}}
    old = {"raw": {"vacant_lot": row["raw"]["vacant_lot"]}}
    if _is_vacant_land_use(str(row.get("land_use") or "")):
        patch["land_use"], old["land_use"] = "Improved", row["land_use"]
    return {"patch": patch, "old": old}


def deed_patch(row: dict, today: str) -> dict | None:
    sale = str(row.get("sale_date") or "")[:10]
    heir = row["raw"].get("heir_estate")
    if (row.get("source") != HEIR or not sale or sale >= today or not isinstance(heir, dict)
            or row.get("listing_type") != "estate_lead" or row["raw"].get("also_seen_in")
            or row.get("auction_status")):
        return None
    if heir.get("last_deed_date") and str(heir["last_deed_date"])[:10] != sale:
        return None
    return {"patch": {"sale_date": None, "raw": {"heir_estate": {**heir, "last_deed_date": sale}}},
            "old": {"sale_date": row["sale_date"], "raw": {"heir_estate": heir}}}


def _rows(conn, where: str, args=()):
    shared = board_db._Shared(conn)
    for lid, key, doc, refs in conn.execute(f"SELECT id, dedupe_key, doc, shared_refs FROM listings WHERE {where}", args):
        yield lid, key, shared.inflate(json.loads(doc), refs)


def build_plan(conn, today: str) -> tuple[dict, collections.Counter]:
    plan, c, nc = {}, collections.Counter(), collections.defaultdict(list)
    for lid, key, row in _rows(conn, "json_extract(doc,'$.raw.vacant_lot.source') in (?,?)", STAMPS):
        if not row.get("parcel_id") or not row.get("county"):
            c["vacant: no parcel"] += 1
        elif row["state"] == "NC":
            nc[county_name(row["county"])].append((lid, key, row))
        elif built(A.cache_records("SC", row["county"], row["parcel_id"]), row["county"], "SC"):
            plan[lid] = {"key": key, **vacant_patch(row)}
            c[f"vacant SC {county_name(row['county'])}"] += 1
    for county, rs in sorted(nc.items()):
        found = collections.defaultdict(list)
        missing = list(rs)
        for field in ("parno", "altparno"):
            variants = sorted({v for _, _, r in missing for v in A.W.pid_variants(r["parcel_id"])})
            for k in range(0, len(variants), 60):
                got = A.onemap_batch(county, field, variants[k:k + 60])
                if got is None:
                    c["onemap requests failed"] += 1
                for a in got or []:
                    found[str(a.get(field) or "").strip()].append(
                        {"building": a.get("improvval"), "year_built": a.get("structyear")})
            still = []
            for lid, key, row in missing:
                hit = next((found[v] for v in A.W.pid_variants(row["parcel_id"]) if found.get(v)), None)
                if not hit:
                    still.append((lid, key, row))
                elif built(hit, county, "NC"):
                    plan[lid] = {"key": key, **vacant_patch(row)}
                    c[f"vacant NC {county}"] += 1
            missing = still
            if not missing:
                break
        c["vacant: parcel not on the NC layer"] += len(missing)
        print("county", county, len(rs), flush=True)
    for lid, key, row in _rows(conn, "source=?", (HEIR,)):
        got = deed_patch(row, today)
        if not got:
            continue
        if lid in plan:   # one patch per row
            plan[lid]["patch"]["raw"].update(got["patch"]["raw"])
            plan[lid]["old"]["raw"].update(got["old"]["raw"])
            plan[lid]["patch"]["sale_date"], plan[lid]["old"]["sale_date"] = None, got["old"]["sale_date"]
        else:
            plan[lid] = {"key": key, **got}
        c["deed date moved"] += 1
    return plan, c


def ready(patch: dict) -> dict:
    """A saved patch as patch_rows_by_id takes it: a raw None removes the key."""
    raw = {k: (board_db.DELETE_RAW_FIELD if v is None else v) for k, v in (patch.get("raw") or {}).items()}
    return {**patch, "raw": raw}


def write(patches: dict) -> int:
    patches = {lid: ready(p) for lid, p in patches.items()}
    with board_lock(REPO, owner="fix_vacant_and_deed_dates", wait=1800, poll=10, exclusive=True):
        res = patch_rows_by_id(patches, {"fix_vacant_and_deed_dates": f"{len(patches)} ids"}, docs_dir=REPO / "docs")
    return int(res.get("applied") or 0)


def unmoved(row: dict, old: dict) -> bool:
    if any(row.get(f) != v for f, v in old.items() if f != "raw"):
        return False
    return all((row["raw"].get(k)) == v for k, v in old.get("raw", {}).items())


def restore_patch(row: dict, old: dict) -> dict | None:
    """Put a removed vacant stamp back: only where it is still absent, and only the stamp (and the
    land use this script wrote)."""
    stamp = (old.get("raw") or {}).get("vacant_lot")
    if not stamp or row["raw"].get("vacant_lot"):
        return None
    patch = {"raw": {"vacant_lot": stamp}}
    if old.get("land_use") and row.get("land_use") == "Improved":
        patch["land_use"] = old["land_use"]
    return patch


def restore(path: str, apply: bool) -> int:
    plan = {int(k): v for k, v in json.loads(Path(path).read_text()).items()}
    conn = board_db.connect_ro(board_db.db_path())
    patches, undo, c = {}, [], collections.Counter()
    ids = sorted(plan)
    for k in range(0, len(ids), 900):
        part = ids[k:k + 900]
        for lid, key, row in _rows(conn, f"id IN ({','.join('?' * len(part))})", part):
            if key != plan[lid]["key"]:
                c["row moved"] += 1
                continue
            patch = restore_patch(row, plan[lid]["old"])
            if not patch:
                c["stamp still there (removal not applied)"] += 1
                continue
            patches[lid] = {**patch, "_expect_key": key}
            undo.append({"id": lid, "key": key,
                         "old": {**({"land_use": row.get("land_use")} if "land_use" in patch else {}),
                                 "raw": {"vacant_lot": None}}})
    print(f"to restore: {len(patches):,}  {dict(c)}")
    if not apply:
        print("DRY RUN: nothing written.")
        return 0
    UNDO_DIR.mkdir(parents=True, exist_ok=True)
    out = UNDO_DIR / f"restore_vacant_{time.strftime('%Y%m%dT%H%M%S')}.jsonl"
    out.write_text("".join(json.dumps(u, default=str) + "\n" for u in undo))
    print(f"undo file: {out}\nAPPLIED: {write(patches):,} rows.")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--undo", default="")
    ap.add_argument("--restore", default="", help="plan of removals to put back (dry run unless --apply)")
    ap.add_argument("--plan", default=str(PLAN))
    ap.add_argument("--ids-out", default="")
    ap.add_argument("--cache-dir", default="", help="parcel cache directory (default: data/parcel_cache)")
    ap.add_argument("--today", default=time.strftime("%Y-%m-%d"))
    args = ap.parse_args(argv)
    if args.cache_dir:
        parcel_cache.CACHE_DIR = A.CACHE = Path(args.cache_dir)
    if args.restore:
        return restore(args.restore, args.apply)
    if args.undo:
        patches = {}
        for line in Path(args.undo).read_text().splitlines():
            u = json.loads(line)
            patches[u["id"]] = {**u["old"], "_expect_key": u["key"]}
        print(f"RESTORED: {write(patches):,}" if args.apply else f"DRY RUN: {len(patches):,} rows.")
        return 0
    conn = board_db.connect_ro(board_db.db_path())
    if args.apply:
        plan = {int(k): v for k, v in json.loads(Path(args.plan).read_text()).items()}
        patches, undo, skipped = {}, [], 0
        ids = sorted(plan)
        for k in range(0, len(ids), 900):
            part = ids[k:k + 900]
            for lid, key, row in _rows(conn, f"id IN ({','.join('?' * len(part))})", part):
                p = plan[lid]
                if key != p["key"] or not unmoved(row, p["old"]):
                    skipped += 1
                    continue
                patches[lid] = {**p["patch"], "_expect_key": key}
                undo.append({"id": lid, "key": key, "old": p["old"]})
        UNDO_DIR.mkdir(parents=True, exist_ok=True)
        path = UNDO_DIR / f"fix_vacant_and_deed_dates_{time.strftime('%Y%m%dT%H%M%S')}.jsonl"
        path.write_text("".join(json.dumps(u, default=str) + "\n" for u in undo))
        print(f"undo file: {path}\nskipped (row moved since the plan): {skipped}\nAPPLIED: {write(patches):,} rows.")
        return 0
    plan, c = build_plan(conn, args.today)
    Path(args.plan).parent.mkdir(parents=True, exist_ok=True)
    Path(args.plan).write_text(json.dumps(plan, default=str))
    if args.ids_out:
        Path(args.ids_out).write_text(json.dumps(sorted(plan)))
    print(f"{len(plan):,} rows planned: {dict(sorted(c.items()))}\nplan: {args.plan}\nDRY RUN: nothing written.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
