"""Property kind from county evidence (R46) and the causes behind the quality flags (R50).

Reads board.db and the local parcel cache only. No county or court request; no score changes.

  scripts/apply_kind_quality.py                 # dry run: counts, nothing written
  scripts/apply_kind_quality.py --apply         # board lock, undo file first, write by row id
  scripts/apply_kind_quality.py --undo FILE
  --all     every row, not only HOT and WARM
  --bill-values
            only NC delinquent-bill rows whose market_value is the bill's assessed figure and
            is over 25% from the county's record of the same parcel: mark it unverified
  --ids-out F  with --land-with-building: write the planned row ids, for
            score_board_streaming.py --only-ids F
  --plan-out F  write the planned changes, old and new values
  --land-with-building
            only the rows typed land whose own county record values a building of $10,000 or
            more (a label set from acreage with no building size on hand)
  --db F    read another board.db (dry run only)

What changes on a row: property_kind (and why, raw.property_kind_basis); land_use when the
row carried another record's class; the dup_address / gis_row_shared / owner_record_mismatch /
land_use_kind_conflict entries of raw.qa_flags when the evidence clears them; and
raw.calc.value_hold where a figure was computed on the kind that was replaced."""
from __future__ import annotations

import argparse
import json
import sqlite3
from collections import Counter, defaultdict
from datetime import date, datetime
from functools import lru_cache
from pathlib import Path
from types import SimpleNamespace

from _data_items import ROOT, ro
from warm_accuracy_audit import addr_cmp, toks

from foreclosure_scraper import board_db, kind_evidence as KE
from foreclosure_scraper import parcel_cache as pc
from foreclosure_scraper import enrichment_board_qa as QA
from foreclosure_scraper.enrichment_strategy_fit import enrich_strategy_fit
from foreclosure_scraper.enrichment_source_consistency import land_use_kind_conflict
from foreclosure_scraper.valuation import grading as G
from foreclosure_scraper.valuation.calc import FIGURES_NEEDING_VALUE, UNVERIFIED_VALUE_NOTE
from score_board_streaming import hydrate

FIELDS = ("property_kind", "land_use")
RAW_KEYS = ("property_kind_basis", "property_kind_evidence", "qa_flags", "calc", "grade", "strategy_fit",
            "value_check")
HOLD = "property kind changed; value not recomputed yet"


def _light(row):
    return SimpleNamespace(**{k: row.get(k) for k in
                              ("street_address", "county", "state", "parcel_id", "zip_code", "owner_name")})


def held(raw: dict) -> str:
    """Python mirror of dashboard.js arvHold(), for the report."""
    c = raw.get("calc") or {}
    q = raw.get("qa_flags") or []
    if c.get("value_hold"):
        return "kind changed"
    for flag in ("land_use_kind_conflict", "gis_row_shared", "owner_record_mismatch", "dup_address", "arv_outlier"):
        if flag in q or (flag == "arv_outlier" and flag in ((raw.get("data_quality") or {}).get("flags") or [])):
            return flag
    if "county-wide" in str(raw.get("comps_geo_warning") or ""):
        return "county-wide comps"
    return "LOW confidence" if c.get("arv_confidence") == "LOW" else ""


#: counties whose tax system numbers parcels its own way: the county layer is found by
#: house number, street and owner instead
_OWN_NUMBERING = {("NC", "duplin"): "-"}


@lru_cache(maxsize=None)
def _by_house_number(county: str, state: str) -> dict:
    path = pc._db_path(county, state)
    out = defaultdict(list)
    if path.exists():
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        for owner, address, bldg, imp, use in con.execute(
                "select owner,address,bldg_value,improvement_value,land_use from parcels"):
            address = (address or "").strip()
            if address[:1].isdigit():
                out[address.split()[0]].append(
                    {"owner": owner, "address": address, "bldg_value": bldg,
                     "improvement_value": imp, "land_use": use})
        con.close()
    return out


def crosswalk_record(row: dict) -> dict | None:
    """The one county record at the row's house number and street that names its owner."""
    county = (row.get("county") or "").lower().replace(" county", "").strip()
    suffix = _OWN_NUMBERING.get((row.get("state"), county))
    address = (row.get("street_address") or "").split(",")[0].strip()
    if not suffix or not str(row.get("parcel_id") or "").endswith(suffix) or not address[:1].isdigit():
        return None
    mine = toks(row.get("owner_name"))
    hits = [r for r in _by_house_number(county, row["state"]).get(address.split()[0], [])
            if addr_cmp(address, r["address"]) == "match" and len(mine & toks(r["owner"])) >= 2]
    facts = {(r["owner"], r["address"], r["bldg_value"], r["improvement_value"]) for r in hits}
    return hits[0] if len(facts) == 1 else None


def plan_land(row: dict, counts: Counter) -> dict | None:
    """plan_row for one row typed land that the county shows a building on, else None."""
    raw = row.get("raw") if isinstance(row.get("raw"), dict) else {}
    if row.get("property_kind") != "land" or raw.get("property_kind_basis") == "from_description":
        return None
    county, state = row.get("county") or "", row.get("state") or ""
    rec = KE.own_parcel_record(county, row.get("parcel_id"), state, raw)
    matched_by = "parcel_id"
    if rec is None:
        rec, matched_by = crosswalk_record(row), "address_and_owner"
    stats = KE.county_stats(county, state)
    got = KE.land_with_building(row, rec, stats)
    if not got:
        return None
    kind, basis = got[0].value, got[1]
    counts[f"land with a county building -> {kind} ({basis}, by {matched_by})"] += 1
    new_raw = {"property_kind_basis": basis,
               "property_kind_evidence": {"building_value": KE.building_value(rec), "kind": kind,
                                          "basis": basis, "land_use": rec.get("land_use"),
                                          "matched_by": matched_by, "county_file_date": stats["as_of"]}}
    new_raw.update(without_land_figures(row, kind))
    return {"set": {"property_kind": kind}, "raw": new_raw}


#: figures worked out as if the parcel were bare land. The county's own as-is value stays.
_LAND_FIGURES = (tuple(G.ARV_DERIVED_MONEY_FIELDS) + tuple(G.OFFER_FIELDS) + tuple(G.ARV_VERDICT_FIELDS)
                 + ("arv_low", "arv_expected", "arv_high", "arv_confidence", "arv_vs_assessed",
                    "rehab_tier", "rehab_low", "rehab_expected", "rehab_high"))
LAND_NOTE = ("Resale, rehab and offer figures removed: they were worked out for bare land and the "
             "county values a building on this parcel.")


def without_land_figures(row: dict, kind: str) -> dict:
    """raw changes that take the bare-land figures, grade and exit strategies off one row.
    Nothing is recomputed: with no building size, a recompute deducts no rehab."""
    raw = row.get("raw") if isinstance(row.get("raw"), dict) else {}
    out = {}
    calc = raw.get("calc")
    if isinstance(calc, dict) and any(k in calc for k in _LAND_FIGURES):
        kept = {k: v for k, v in calc.items() if k not in _LAND_FIGURES and k != "value_hold"}
        kept["notes"] = list(kept.get("notes") or []) + [LAND_NOTE]
        out["calc"] = kept
    if raw.get("grade") is not None:
        out["grade"] = None                                          # deleted
    if raw.get("strategy_fit") is not None:
        li = hydrate({**row, "property_kind": kind,
                      "raw": {**raw, "calc": out.get("calc", calc), "grade": None}})
        if li is not None:
            li.raw.pop("strategy_fit", None)
            enrich_strategy_fit([li])
        fit = li.raw.get("strategy_fit") if li is not None else None
        if fit != raw.get("strategy_fit"):
            out["strategy_fit"] = fit
    return out


def plan_bill_value(row: dict, counts: Counter) -> dict | None:
    """raw.value_check for one row whose market_value is a tax bill's assessed figure (which can
    be a deferred use value or an older appraisal) and is far from the county's parcel record.
    The value is not replaced."""
    raw = row.get("raw") if isinstance(row.get("raw"), dict) else {}
    bill = raw.get("nc_ptscloud_delinquent_tax")
    value = row.get("market_value")
    if row.get("state") != "NC" or not isinstance(bill, dict) or raw.get("value_check") \
            or not value or bill.get("assessed_value") != value:
        return None
    rec = KE.own_parcel_record(row.get("county") or "", row.get("parcel_id"), "NC", raw)
    county = KE._num((rec or {}).get("market_value")) or KE._num((rec or {}).get("tax_value"))
    if not county or abs(float(value) / county - 1) <= 0.25:
        return None
    counts["bill value over 25% from the county parcel record"] += 1
    out = {"value_check": {"status": "unverified", "county_value": county, "board_value": value,
                           "checked_at": date.today().isoformat()}}
    calc = raw.get("calc")
    if isinstance(calc, dict) and any(k in calc for k in FIGURES_NEEDING_VALUE):
        kept = {k: v for k, v in calc.items() if k not in FIGURES_NEEDING_VALUE}
        kept["notes"] = list(kept.get("notes") or []) + [UNVERIFIED_VALUE_NOTE]
        out["calc"] = kept
        counts["  of which lose offer figures or a verdict"] += 1
    return {"set": {}, "raw": out}


def plan_row(row: dict, is_dup: bool, counts: Counter) -> dict | None:
    """{"set": {...}, "raw": {...}} for one row, or None. `row` is not modified."""
    raw = row.get("raw") if isinstance(row.get("raw"), dict) else {}
    flags = list(raw.get("qa_flags") or [])
    new_flags = list(flags)
    kind = row.get("property_kind") or "unknown"
    new_kind, new_lu, basis, evidence = kind, row.get("land_use"), None, None
    county, state = row.get("county") or "", row.get("state") or ""

    conflict = "land_use_kind_conflict" in flags
    if kind == "unknown" or conflict:
        rec = KE.own_parcel_record(county, row.get("parcel_id"), state, raw)
        stats = KE.county_stats(county, state)
        if kind == "unknown":
            k, basis = KE.decide_unknown(row, rec, stats)
            new_kind = k.value
            counts[f"unknown row -> {new_kind} ({basis})"] += 1
        else:
            new_kind, new_lu, basis = KE.resolve_conflict(row, rec, stats)
            if new_kind == kind and new_lu == row.get("land_use"):
                basis = None
                counts["kind/land-use conflict: not settled, figure held"] += 1
            else:
                counts[f"kind/land-use conflict: {kind} -> {new_kind} ({basis})"] += 1
        if basis and not basis.startswith("unknown:"):
            evidence = {"land_use": (rec or {}).get("land_use"),
                        "improvement_value": (rec or {}).get("improvement_value"),
                        "living_sqft": (rec or {}).get("living_sqft"),
                        "county_file_date": stats["as_of"]}
        if conflict and not land_use_kind_conflict(new_kind, new_lu) and (
                new_kind != kind or new_lu != row.get("land_use")):
            new_flags.remove("land_use_kind_conflict")

    li = SimpleNamespace(**{k: row.get(k) for k in
                            ("county", "state", "parcel_id", "market_value", "owner_name")})
    if "dup_address" in new_flags and not is_dup:
        new_flags.remove("dup_address")
        counts["dup_address cleared (no house number, or another parcel or ZIP)"] += 1
    if "gis_row_shared" in new_flags and QA.own_parcel_confirms_value(li, raw):
        new_flags.remove("gis_row_shared")
        counts["gis_row_shared cleared (own parcel record has the same value)"] += 1
    if "owner_record_mismatch" in new_flags and QA.owner_confirmed_by_own_parcel(li, raw):
        new_flags.remove("owner_record_mismatch")
        counts["owner_record_mismatch cleared (own parcel record names the row's owner)"] += 1

    new_set, new_raw = {}, {}
    if new_kind != kind:
        new_set["property_kind"] = new_kind
        calc = raw.get("calc")
        if isinstance(calc, dict) and calc.get("arv_expected") and (
                kind == "land" or new_kind in ("land", "commercial", "mobile")):
            new_raw["calc"] = {**calc, "value_hold": HOLD}
    if new_lu != row.get("land_use"):
        new_set["land_use"] = new_lu
    if basis and basis != raw.get("property_kind_basis"):
        new_raw["property_kind_basis"] = basis
    if evidence and evidence != raw.get("property_kind_evidence"):
        new_raw["property_kind_evidence"] = evidence
    if new_flags != flags:
        new_raw["qa_flags"] = new_flags
    return {"set": new_set, "raw": new_raw} if (new_set or new_raw) else None


def build_land(con, every_row: bool, planner=plan_land):
    plan, counts = {}, Counter()
    for lid, key, county, doc in con.execute("select id,dedupe_key,county,doc from listings order by id"):
        row = json.loads(doc)
        row.setdefault("county", county)
        raw = row.get("raw") if isinstance(row.get("raw"), dict) else {}
        tier = (raw.get("distress_stack") or {}).get("tier")
        if not (every_row or tier in ("HOT", "WARM")):
            continue
        counts["rows looked at"] += 1
        p = planner(row, counts)
        if p:
            counts[f"  of which {'HOT/WARM' if tier in ('HOT', 'WARM') else 'other tiers'}"] += 1
            plan[lid] = {"key": key, **p,
                         "old": {"set": {k: row.get(k) for k in p["set"]},
                                 "raw": {k: raw.get(k) for k in p["raw"]}}}
    return plan, counts, Counter()


def build(con, every_row: bool):
    light = [_light(json.loads(d)) for (d,) in con.execute("select doc from listings order by id")]
    ids = [i for (i,) in con.execute("select id from listings order by id")]
    members, _ = QA.dup_address_members(light)
    dup_ids = {i for i, li in zip(ids, light) if id(li) in members}
    del light, ids
    plan, counts, hidden = {}, Counter(), Counter()
    for lid, key, county, doc in con.execute("select id,dedupe_key,county,doc from listings order by id"):
        row = json.loads(doc)
        row.setdefault("county", county)
        raw = row.get("raw") if isinstance(row.get("raw"), dict) else {}
        hw = (raw.get("distress_stack") or {}).get("tier") in ("HOT", "WARM")
        if not (hw or every_row):
            continue
        counts["rows looked at"] += 1
        p = plan_row(row, lid in dup_ids, counts)
        after = dict(raw)
        if p:
            after.update(p["raw"])
            plan[lid] = {"key": key, **p,
                         "old": {"set": {k: row.get(k) for k in p["set"]},
                                 "raw": {k: raw.get(k) for k in p["raw"]}}}
        if (after.get("calc") or {}).get("arv_expected") and held(after):
            hidden[held(after)] += 1
    return plan, counts, hidden


def _patch(key, sets, raws):
    return {"_expect_key": key, **sets,
            "raw": {k: board_db.DELETE_RAW_FIELD if v is None else v for k, v in raws.items()}}


def _holds(doc: dict, values: dict) -> bool:
    """True when the stored row has exactly these set/raw values (None: absent)."""
    raw = doc.get("raw") or {}
    return all(doc.get(k) == v for k, v in values["set"].items()) and \
        all(raw.get(k) == v for k, v in values["raw"].items())


def _write(patches, note):
    from foreclosure_scraper.web_artifact import patch_rows_by_id
    print(patch_rows_by_id(patches, {"notes": note}, str(ROOT / "docs")))


def apply(plan, undo_path):
    from foreclosure_scraper.web_artifact import board_lock
    with board_lock(str(ROOT), owner="kind_quality", wait=2400, poll=10, exclusive=True), open(undo_path, "x") as u:
        con = ro()
        patches = {}
        for lid, p in plan.items():
            r = con.execute("select dedupe_key,doc from listings where id=?", (lid,)).fetchone()
            if not r or r[0] != p["key"]:
                continue
            # a row another writer changed since the plan was built is left for the next run
            if not _holds(json.loads(r[1]), p["old"]):
                continue
            u.write(json.dumps({"id": lid, "key": p["key"], "old": p["old"],
                                "new": {"set": p["set"], "raw": p["raw"]}}) + "\n")
            patches[lid] = _patch(p["key"], p["set"], p["raw"])
        u.flush()
        print(f"{len(plan) - len(patches):,} rows changed since the plan and were skipped")
        _write(patches, "kind_quality")


def undo(path):
    from foreclosure_scraper.web_artifact import board_lock
    with board_lock(str(ROOT), owner="kind_quality_undo", wait=2400, poll=10, exclusive=True):
        con = ro()
        patches, skipped = {}, 0
        for line in open(path):
            e = json.loads(line)
            r = con.execute("select dedupe_key,doc from listings where id=?", (e["id"],)).fetchone()
            # a row changed since the apply wrote it (or never written) is left as it is
            if not r or r[0] != e["key"] or "new" not in e or not _holds(json.loads(r[1]), e["new"]):
                skipped += 1
                continue
            patches[e["id"]] = _patch(e["key"], e["old"]["set"], e["old"]["raw"])
        print(f"{skipped:,} rows no longer hold what the apply wrote and were skipped")
        _write(patches, "kind_quality undo")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--undo", metavar="FILE")
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--land-with-building", action="store_true")
    ap.add_argument("--bill-values", action="store_true")
    ap.add_argument("--ids-out", metavar="FILE")
    ap.add_argument("--plan-out", metavar="FILE")
    ap.add_argument("--db", help="read another board.db (dry run only)")
    a = ap.parse_args()
    if a.db and (a.apply or a.undo):
        ap.error("--db is for a dry run only")
    if a.undo:
        undo(a.undo)
        return 0
    con = sqlite3.connect(f"file:{a.db}?mode=ro", uri=True, timeout=60) if a.db else ro()
    if a.bill_values:
        plan, counts, hidden = build_land(con, a.all, plan_bill_value)
    else:
        plan, counts, hidden = (build_land if a.land_with_building else build)(con, a.all)
    for k, v in sorted(counts.items()):
        print(f"{v:>8,}  {k}")
    print("after-repair value held back by the dashboard, rows with one, by first reason:")
    for k, v in hidden.most_common():
        print(f"{v:>8,}  {k}")
    print(f"{len(plan):,} rows would be written")
    if a.ids_out:
        Path(a.ids_out).write_text(json.dumps(sorted(plan)))
    if a.plan_out:
        Path(a.plan_out).write_text(json.dumps(plan))
    if a.apply:
        (ROOT / "data" / "undo").mkdir(parents=True, exist_ok=True)
        path = ROOT / "data" / "undo" / f"kind_quality_{datetime.now():%Y%m%dT%H%M%S}.jsonl"
        apply(plan, path)
        print("undo file:", path)
    else:
        print("dry run: board not written")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
