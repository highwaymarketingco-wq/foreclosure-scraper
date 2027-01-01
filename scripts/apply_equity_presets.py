"""Bring stored rows up to lead_settings.py (burndown R12, R13). No county or court request.

  raw.calc    est_resale_as_is / est_gross_margin / deal verdict at the current resale preset;
              under_value_floor and value_floor labels
  raw.equity  per-owner and spread labels; the as-is half added to an old block that has none

Only those keys change. No ARV figure, payoff, score, tier or identity field of an existing block
is rewritten. The stored letter grade is left for the next valuation run.

  scripts/apply_equity_presets.py                 # dry run: counts
  scripts/apply_equity_presets.py --db PATH       # dry run against another board.db
  scripts/apply_equity_presets.py --apply         # board lock, undo file first, batches by row id
  scripts/apply_equity_presets.py --undo FILE
"""
from __future__ import annotations

import argparse
import copy
import json
import sqlite3
from collections import Counter
from datetime import datetime

from _data_items import ROOT

from foreclosure_scraper import equity_labels as L
from foreclosure_scraper.enrichment_equity import _as_is_fields
from foreclosure_scraper.lead_settings import value as setting
from foreclosure_scraper.models import Listing
from foreclosure_scraper.valuation.grading import AS_IS_FLAGS_CONTRADICTED, equity_pct_for_ranking

BATCH = 10_000
BLOCKS = ("calc", "equity")


def new_calc(calc: dict, counts: Counter, tier: str, bid) -> dict:
    out = dict(calc)
    for k in L.CALC_KEYS:
        out.pop(k, None)
    av = calc.get("as_is_value")
    if not av or av <= 0:
        return out
    floor = L.value_floor_fields(av)
    out.update(floor)
    if floor:
        counts["value floor: as-is under the floor"] += 1
        counts["value floor: under, HOT or WARM"] += tier in ("HOT", "WARM")
    resale = round(av * setting("resale_pct_of_as_is"), -2)
    if "est_resale_as_is" in calc:
        out["est_resale_as_is"] = resale
    margin = None
    if "est_gross_margin" in calc and calc.get("offer_target") is not None:
        margin = round(resale - calc["offer_target"] - setting("cleanup_cost"), -2)
        out["est_gross_margin"] = margin
    status = calc.get("deal_status")
    if margin is not None and margin <= 0 and status:
        if status != "PASS":
            counts[f"deal verdict: {status} -> PASS"] += 1
        out["deal_status"] = "PASS"
        out.pop("haircut_needed", None)
        out["deal_message"] = (
            f"Math doesn't work even at DPA's target offer — as-is value ${av:,.0f}, resold as-is "
            f"at ${resale:,.0f}, leaves no margin over the ${calc['offer_target']:,.0f} target buy "
            f"plus cleanup.")
    if bid and 0.85 < bid / av <= 0.90:
        counts["grade: bid between 85% and 90% of as-is (financial score drops at next valuation)"] += 1
    return out


def new_equity(row: dict, raw: dict, calc: dict, counts: Counter) -> dict:
    eq = raw["equity"]
    out = dict(eq)
    for k in L.EQUITY_KEYS:
        out.pop(k, None)
    av = calc.get("as_is_value")
    if set(calc.get("arv_flags") or ()) & AS_IS_FLAGS_CONTRADICTED:
        return out
    ds = raw.get("distress_stack") or {}
    band = ds.get("equity_band") and ds.get("value_basis") != "arv"      # distressed-lane band
    if "payoff_estimate_as_is" not in eq and eq.get("pct_as_is") is None:
        if not av:
            counts["no as-is value: equity block has no as-is figure"] += 1
            counts["no as-is value: ... and the row has a distressed-lane band"] += bool(band)
            return out
        try:
            li = Listing.model_validate({**row, "raw": copy.deepcopy(raw)})
        except Exception:                                   # noqa: BLE001 -- counted, not written
            counts["row did not parse (left alone)"] += 1
            return out
        fields = _as_is_fields(li)
        if fields.get("payoff_estimate_as_is") is None:
            counts["old block: no payoff against as-is value (left alone)"] += 1
            return out
        out.update(fields)
        counts["old block: as-is figures added"] += 1
        counts["old block: added, on a row with a distressed-lane band"] += bool(band)
        before, _ = equity_pct_for_ranking(eq, "as_is", calc=calc, assessed=row.get("assessed_value"))
        after, _ = equity_pct_for_ranking(out, "as_is", calc=calc, assessed=row.get("assessed_value"))
        if before != after:
            counts["old block: as-is percentage differs (band can move at next re-score)"] += 1
    elif eq.get("value_as_is") is not None:
        try:
            li = Listing.model_validate({**row, "raw": raw})
        except Exception:                                   # noqa: BLE001
            counts["row did not parse (left alone)"] += 1
            return out
        out.update(L.per_owner_fields(li, eq["value_as_is"], av, bool(eq.get("evidenced_as_is"))))
    if "owners_named" in out:
        counts["per owner: rows with an as-is equity figure"] += 1
        counts[f"per owner: {out['per_owner_note']}"] += 1
        counts["per owner: under the caution line"] += bool(out.get("under_per_owner_caution"))
        counts["spread: under the floor"] += bool(out.get("under_spread_floor"))
    return out


def diff(old: dict, new: dict):
    """({key: new value} , {key: old value}, [keys that were absent]) for what changes."""
    changed = {k: v for k, v in new.items() if k not in old or old[k] != v}
    removed = [k for k in old if k not in new]
    return changed, removed


def plan_row(doc: str, counts: Counter):
    """{block: (new block, {old values}, [added keys])} for one stored row, or {}."""
    row = json.loads(doc)
    raw = row.get("raw") if isinstance(row.get("raw"), dict) else {}
    tier = (raw.get("distress_stack") or {}).get("tier") or ""
    out = {}
    calc = raw.get("calc") if isinstance(raw.get("calc"), dict) else {}
    updated = {}
    if calc:
        updated["calc"] = new_calc(calc, counts, tier, row.get("opening_bid"))
    if isinstance(raw.get("equity"), dict):
        updated["equity"] = new_equity(row, raw, calc, counts)
    for name, new in updated.items():
        old = raw[name]
        changed, removed = diff(old, new)
        if changed or removed:
            counts[f"rows with a changed raw.{name}"] += 1
            out[name] = (new, {k: old[k] for k in list(changed) + removed if k in old},
                         [k for k in changed if k not in old])
    return out


def batches(con):
    last = 0
    while True:
        rows = con.execute("select id,dedupe_key,doc from listings where id>? order by id limit ?",
                           (last, BATCH)).fetchall()
        if not rows:
            return
        yield rows
        last = rows[-1][0]


def _write(patches: dict, note: str) -> None:
    from foreclosure_scraper.web_artifact import patch_rows_by_id
    res = patch_rows_by_id(patches, {"notes": note}, str(ROOT / "docs"))
    if res.get("stale") or res.get("not_found"):
        print(res)


def undo(con, path) -> None:
    from foreclosure_scraper.web_artifact import board_lock
    entries = {}
    with board_lock(str(ROOT), owner="equity_presets_undo", wait=2400, poll=10, exclusive=True):
        def flush():
            patches = {}
            for lid, e in entries.items():
                r = con.execute("select dedupe_key,doc from listings where id=?", (lid,)).fetchone()
                if not r or r[0] != e["key"]:
                    continue
                raw = json.loads(r[1]).get("raw") or {}
                blocks = {}
                for name, b in e["blocks"].items():
                    cur = dict(raw.get(name) or {})
                    for k in b["added"]:
                        cur.pop(k, None)
                    cur.update(b["old"])
                    blocks[name] = cur
                patches[lid] = {"_expect_key": r[0], "raw": blocks}
            if patches:
                _write(patches, "equity_presets undo")
            entries.clear()
        for line in open(path):
            e = json.loads(line)
            entries[e["id"]] = e
            if len(entries) >= BATCH:
                flush()
        flush()


def run(con, apply_path=None) -> tuple[Counter, int]:
    counts: Counter = Counter()
    n = 0
    u = open(apply_path, "x") if apply_path else None
    try:
        for rows in batches(con):
            patches = {}
            for lid, key, doc in rows:
                plan = plan_row(doc, counts)
                if not plan:
                    continue
                n += 1
                if u:
                    u.write(json.dumps({"id": lid, "key": key, "blocks": {
                        name: {"old": old, "added": added}
                        for name, (_new, old, added) in plan.items()}}) + "\n")
                    patches[lid] = {"_expect_key": key,
                                    "raw": {name: new for name, (new, _o, _a) in plan.items()}}
            if u and patches:
                u.flush()
                _write(patches, "equity_presets")
    finally:
        if u:
            u.close()
    return counts, n


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--undo", metavar="FILE")
    ap.add_argument("--db", help="read another board.db (dry run only)")
    a = ap.parse_args()
    if a.db and (a.apply or a.undo):
        ap.error("--db is for a dry run only")
    con = sqlite3.connect(f"file:{a.db or ROOT / 'board.db'}?mode=ro", uri=True, timeout=60)
    if a.undo:
        undo(con, a.undo)
        return 0
    if a.apply:
        from foreclosure_scraper.web_artifact import board_lock
        (ROOT / "data" / "undo").mkdir(parents=True, exist_ok=True)
        path = ROOT / "data" / "undo" / f"equity_presets_{datetime.now():%Y%m%dT%H%M%S}.jsonl"
        with board_lock(str(ROOT), owner="equity_presets", wait=2400, poll=10, exclusive=True):
            counts, n = run(con, path)
    else:
        counts, n = run(con)
    for k, v in sorted(counts.items()):
        print(f"{v:>9,}  {k}")
    print(f"{n:,} rows " + ("written; undo file: " + str(path) if a.apply else "would be written (dry run)"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
