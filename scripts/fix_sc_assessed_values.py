#!/usr/bin/env python3
"""SC assessed figures stored as market value: Barnwell, Saluda, Jasper (2026-12-30).

SC assesses at 4% or 6% of the taxable value. Three county caches held that figure as
market_value, and board rows, ARV and bid figures were built on it. A value that is the assessed
figure is replaced by the county's market figure (Barnwell and Saluda publish it in three parts),
else by the tax bill's appraisal on the row, else blanked. calc, grade and strategy_fit are
recomputed, and the blocks built on the old value go.

Dry run (default) builds the plan: it needs the OLD caches (--old-cache) to recognise the assessed
figures and caches rebuilt with the market fields (--new-cache), and writes --plan.
--apply replays --plan and skips any row whose values moved since. --undo FILE [--apply] restores.
Rescore the ids from --ids-out afterwards.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from collections import Counter
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))
sys.path.insert(0, str(REPO / "scripts"))

from foreclosure_scraper import board_db, fullmer_rank, parcel_cache  # noqa: E402
from foreclosure_scraper.enrichment_equity import enrich_equity  # noqa: E402
from foreclosure_scraper.web_artifact import board_lock, patch_rows_by_id  # noqa: E402
from recompute_valuation_streaming import recompute_one  # noqa: E402
from score_board_streaming import hydrate  # noqa: E402

UNDO_DIR = REPO / "data" / "undo"
PLAN = REPO / "data" / "plans" / "sc_assessed_values_2026-12-30.json"
COUNTIES = ("Barnwell", "Saluda", "Jasper")
FIELDS = ("market_value", "tax_value")
#: assessed is 4% or 6% of the market figure (less on farm land); no real value is under 7.5% of it
ASSESSED_SHARE = 0.075
RAW = ("calc", "grade", "strategy_fit", "fullmer", "equity", "amount_owed", "value_check", "low_value_parcel", "tax_value_low")


def _num(v):
    try:
        return float(v) if v not in (None, "") else None
    except (TypeError, ValueError):
        return None


#: the county's use value (farm land) and taxable value: real county figures, far under market
USE_FIELDS = ("Tot_Tax_Cap_Appr", "Tot_Agri_Use_Value")
#: a county record whose acreage is this far from the billed acreage is not the billed land
ACRE_SHARE, ACRE_MIN = 0.25, 0.5


def county_use_values(county: str) -> dict:
    """{parcel id variant: {use and taxable values}} from the county layer (dry run only)."""
    cfg = parcel_cache.PARCEL_LAYERS[county]
    spec = cfg["map"]["market_value"]["sum"][0]
    prefix = spec[: spec.rfind(".") + 1]
    fields = parcel_cache._src_fields(cfg["id_fields"],  # noqa: SLF001
                                      {"use": [prefix + f for f in USE_FIELDS]})
    rows, exp = asyncio.run(parcel_cache._download_rows(  # noqa: SLF001
        cfg["url"], cfg.get("where", "1=1"), fields, cfg.get("page"), keyset=cfg.get("keyset")))
    if not parcel_cache._complete(rows, exp):  # noqa: SLF001
        raise SystemExit(f"{county}: use values download incomplete ({len(rows)} of {exp})")
    out: dict = {}
    for r in rows:
        values = {_num(r.get(prefix + f)) for f in USE_FIELDS} - {None, 0.0}
        for f in cfg["id_fields"]:
            for k in parcel_cache._id_variants(r.get(f)):  # noqa: SLF001
                out.setdefault(k, set()).update(values)
    return out


def _use_of(use: dict, pid) -> set:
    for k, _tier in parcel_cache._lookup_candidates(pid or ""):  # noqa: SLF001
        if k in use:
            return use[k]
    return set()


def other_land(billed, recorded) -> bool:
    billed, recorded = _num(billed), _num(recorded)
    if not billed or not recorded:
        return False
    return abs(billed - recorded) > max(ACRE_MIN, billed * ACRE_SHARE)


def new_values(row: dict, assessed: set, market, keep: set = frozenset()) -> dict:
    """The value fields to change: {field: market figure or None}. `keep` holds real county
    figures (bill appraisal, use value) that the small-share rule must not touch."""
    out = {}
    for f in FIELDS:
        v = _num(row.get(f))
        if not v:
            continue
        is_assessed = any(abs(v - a) < 1 for a in assessed) or bool(
            market and v <= market * ASSESSED_SHARE and not any(abs(v - k) < 1 for k in keep))
        if is_assessed and v != market:
            out[f] = market
    return out


def _hit(cache_dir: Path, county: str, pid):
    path = cache_dir / f"{county.lower()}.sqlite"
    if not pid or not path.exists():
        return {}
    # parcel_cache keeps one connection per file NAME: the old and new caches share it
    parcel_cache._CONN.pop(path.name, None)  # noqa: SLF001
    hit, _tier = parcel_cache._query_file(path, county, pid, False)  # noqa: SLF001
    return hit or {}


def plan_row(row: dict, old_cache: Path, new_cache: Path, use: dict | None = None):
    """(patch, old values) for one row dict, or None."""
    county, pid, raw = row.get("county"), row.get("parcel_id"), row.get("raw") or {}
    detail = ((raw.get("qpaybill_roll") or {}).get("detail") or {}) if isinstance(raw.get("qpaybill_roll"), dict) else {}
    old_hit = _num(_hit(old_cache, county, pid).get("market_value"))
    assessed = {a for a in (old_hit, _num(row.get("assessed_value")), _num(detail.get("assessed_value"))) if a}
    if str(row.get("source") or "").endswith("sc_heir_estate_parcel_cache"):
        assessed |= {v for v in (_num(row.get(f)) for f in FIELDS) if v}   # read straight from the cache
    hit = _hit(new_cache, county, pid)
    bill = _num(detail.get("appraised_value"))
    record = None if other_land(detail.get("acres"), hit.get("acreage")) else _num(hit.get("market_value"))
    market = record or bill
    market = market if market and market > 0 else None
    keep = {v for v in (bill,) if v} | _use_of((use or {}).get(county) or {}, pid)
    fields = new_values(row, assessed, market, keep)
    if not fields:
        return None
    return rebuild(row, fields)


def rebuild(row: dict, fields: dict):
    """(patch, old values) for new value fields on one row: calc, grade, strategy_fit, fullmer and
    equity recomputed, and the blocks built on the old value dropped."""
    raw = row.get("raw") or {}
    before = {f: row.get(f) for f in fields}
    after_row = {**row, **fields, "raw": dict(raw)}
    after = after_row["raw"]
    ao = after.get("amount_owed")
    if isinstance(ao, dict) and ao.get("source") == "assessed_value":
        after.pop("amount_owed")
    for k in ("value_check", "low_value_parcel", "tax_value_low"):
        after.pop(k, None)
    after.pop("equity", None)          # rebuilt below: a blanked value leaves none
    li = hydrate(after_row)
    if li is not None:
        derived = recompute_one(li)
        li.raw = after
        after.update({k: derived[k] for k in ("calc", "grade", "strategy_fit") if k in derived})
        enrich_equity([li])
        for k in ("calc", "grade", "strategy_fit"):
            if k in derived:
                after[k] = derived[k]
            else:
                after.pop(k, None)
        if "fullmer" in after:
            li.raw = after
            after["fullmer"] = fullmer_rank.score(li, fullmer_rank.MSA_TIER)
    moved = {k: after.get(k) for k in RAW if after.get(k) != raw.get(k)}
    patch = {**fields, "raw": moved}                    # None = the key is not there
    before["raw"] = {k: raw.get(k) for k in moved}
    return patch, before


def _rows(conn):
    shared = board_db._Shared(conn)
    q = f"SELECT id, dedupe_key, doc, shared_refs FROM listings WHERE state='SC' AND county IN ({','.join('?' * len(COUNTIES))})"
    for lid, key, doc, refs in conn.execute(q, COUNTIES):
        yield lid, key, shared.inflate(json.loads(doc), refs)


def ready(patch: dict) -> dict:
    """A saved patch as patch_rows_by_id takes it: a raw None removes the key (the marker is an
    object and cannot be kept in a JSON file)."""
    raw = {k: (board_db.DELETE_RAW_FIELD if v is None else v) for k, v in (patch.get("raw") or {}).items()}
    return {**patch, "raw": raw}


def write(patches: dict) -> int:
    patches = {lid: ready(p) for lid, p in patches.items()}
    with board_lock(REPO, owner="fix_sc_assessed_values", wait=1800, poll=10, exclusive=True):
        res = patch_rows_by_id(patches, {"fix_sc_assessed_values": f"{len(patches)} ids"}, docs_dir=REPO / "docs")
    return int(res.get("applied") or 0)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--undo", default="")
    ap.add_argument("--plan", default=str(PLAN))
    ap.add_argument("--ids-out", default="")
    ap.add_argument("--old-cache", default=str(parcel_cache.CACHE_DIR))
    ap.add_argument("--new-cache", default="")
    args = ap.parse_args(argv)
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
        for lid, key, row in _rows(conn):
            p = plan.get(lid)
            if not p:
                continue
            if key != p["key"] or any(row.get(f) != v for f, v in p["old"].items() if f != "raw"):
                skipped += 1
                continue
            patches[lid] = {**p["patch"], "_expect_key": key}
            undo.append({"id": lid, "key": key, "old": p["old"]})
        UNDO_DIR.mkdir(parents=True, exist_ok=True)
        path = UNDO_DIR / f"fix_sc_assessed_values_{time.strftime('%Y%m%dT%H%M%S')}.jsonl"
        path.write_text("".join(json.dumps(u, default=str) + "\n" for u in undo))
        print(f"undo file: {path}\nskipped (row moved since the plan): {skipped}\nAPPLIED: {write(patches):,} rows.")
        return 0
    if not args.new_cache:
        print("A dry run needs --new-cache: caches rebuilt with the county market fields.")
        return 2
    plan, c = {}, Counter()
    use = {county: county_use_values(county) for county in ("Barnwell", "Saluda")}
    for lid, key, row in _rows(conn):
        got = plan_row(row, Path(args.old_cache), Path(args.new_cache), use)
        if not got:
            continue
        patch, before = got
        plan[lid] = {"key": key, "patch": patch, "old": before}
        for f in FIELDS:
            if f in patch:
                c[f"{row['county']} {f} {'replaced' if patch[f] else 'blanked'}"] += 1
        c[f"{row['county']} rows"] += 1
        detail = ((row["raw"].get("qpaybill_roll") or {}).get("detail") or {})
        if other_land(detail.get("acres"), _hit(Path(args.new_cache), row["county"], row.get("parcel_id")).get("acreage")):
            c[f"{row['county']} record acreage differs from the bill"] += 1
    Path(args.plan).parent.mkdir(parents=True, exist_ok=True)
    Path(args.plan).write_text(json.dumps(plan, default=str))
    if args.ids_out:
        Path(args.ids_out).write_text(json.dumps(sorted(plan)))
    print(f"{len(plan):,} rows planned: {dict(sorted(c.items()))}\nplan: {args.plan}\nDRY RUN: nothing written.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
