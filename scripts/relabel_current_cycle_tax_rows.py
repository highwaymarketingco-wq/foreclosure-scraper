#!/usr/bin/env python3
"""SUPERSEDED 2026-12-22 by scripts/tax_label_sync.py, which applied the owner's decision
(tax lead = 2+ completed late years) on all three boards. Kept as the record of the dry run.

DRY RUN ONLY. What marking the Greenville and Greenwood current-year tax rows as "current-year
bill unpaid, not delinquent" would change, and how it would be undone.

These rows are typed tax_lien but their only unpaid bill is the 2026 one, not due until January
15, 2027 (tax_ingest_guard). Whether to relabel, remove or leave them is the owner's decision,
so this script has no apply step: `--apply` is refused. It reports and, with --plan-out, writes
the plan it would follow.

MODE relabel (default). For every row of the two sources that the ingest guard calls
"not_yet_due" today:
  * the mark it would add: raw.tax_not_yet_due = {was_type, bill_years, first_late_day, source};
  * the lead type it would show: "tax_bill_not_due" (a new type; adding it to the type list is
    the one code change an apply would need, not made here);
  * the score: recomputed with the REAL scorer (distress_score._score_group) twice, as the row
    is and with its property-tax claim treated as not owed (the same rule a refuted or stale
    county-tax verdict applies), so the tier and score before and after are the scorer's own;
  * the grade: unchanged. The A-F grade rates the deal (value, location, risk) and does not
    rest on the tax claim;
  * dashboard: the dashboard API has no score or tier cut-off, so the row stays visible; what
    changes is the type it is filed under and its tier.
  The plan file holds one line per row: the key, the patch, and the undo (the blocks as they are).

MODE promote. For after 2027-01-16: reads a plan file and the tax_lien verification ledger and
lists which marked rows have a CONFIRMED verdict checked on or after the row's first late day
(restore these to tax_lien: the bill is now truly late and still unpaid) and which do not
(leave marked, or remove). Also dry.

WHAT THE NEW TYPE WOULD NEED (none of it done here):
  * models.ListingType: a TAX_BILL_NOT_DUE member. Without it every reader that validates rows
    (Listing.model_validate) rejects a retyped row, so this comes first and ships to every
    machine before any row is retyped.
  * dashboard (docs/index.html #filter-type): its own option, "Tax bill not yet due". The type
    filter is an exact match (dashboard.js `l.listing_type !== ty`, api_server `type=`), so a
    retyped row already drops out of "Tax lien" by itself and would be reachable only under
    "All types" until the option is added.
  * dashboard.js SIGNAL_CATEGORY and distress_score: the new type must NOT be listed as a
    signal (a row's type is itself scored as a signal; tax_lien is FINANCIAL).
  * the tax verifiers' row test (verification/verifiers/_tax_common.py reads listing_type) and
    tax_ingest_guard.TAX_TYPES: must still accept the marked rows, or the January re-check
    that the promote mode depends on would skip them.
  * the type pill's colour (CSS class type-<value>); the label is derived from the value.

    python scripts/relabel_current_cycle_tax_rows.py
    python scripts/relabel_current_cycle_tax_rows.py --plan-out data/undo/relabel_plan.jsonl
    python scripts/relabel_current_cycle_tax_rows.py --mode promote --plan data/undo/relabel_plan.jsonl
"""
from __future__ import annotations

import argparse
import copy
import json
import sys
from collections import Counter
from datetime import date, datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))

from foreclosure_scraper import tax_ingest_guard as guard  # noqa: E402
from foreclosure_scraper.board_stream import iter_board_rows  # noqa: E402
from foreclosure_scraper.distress_score import _copy_ds, _score_group  # noqa: E402
from foreclosure_scraper.models import Listing  # noqa: E402

SOURCES = ("counties_generic.arcgis_distress.greenville_unpaid_tax_parcels",
           "counties_sc.greenwood_corebtpay_delinquent_tax")
NEW_TYPE = "tax_bill_not_due"
MARK = "tax_not_yet_due"
#: what a county property-tax verdict governs (the tax_lien verifiers' GOVERNS)
_GOVERNS = ["tax_lien:property_tax", "tax_sale:property_tax", "tax_lien_chronic", "recorded_debt:tax"]


def _stack(li: Listing, today: date) -> dict:
    return _copy_ds(_score_group([li], {}, today))


def simulate(rec: dict, today: date) -> dict | None:
    """Before and after for one row, or None when the guard does not call it not-yet-due."""
    if guard.verdict(rec, today) != "not_yet_due":
        return None
    li = Listing.model_validate(rec)
    before = _stack(li, today)
    li2 = Listing.model_validate(copy.deepcopy(rec))
    raw = dict(li2.raw or {})
    ver = dict(raw.get("verification") or {}) if isinstance(raw.get("verification"), dict) else {}
    ver["tax_lien"] = {"signal": "tax_lien", "verdict": "stale", "governs": _GOVERNS,
                       "checked_at": datetime(today.year, today.month, today.day, tzinfo=timezone.utc).isoformat(),
                       "note": "simulated: current-cycle bill before its due date"}
    raw["verification"] = ver
    li2.raw = raw
    after = _stack(li2, today)
    years = guard.unpaid_years(rec)
    late = guard.first_late_day(rec)
    mark = {"was_type": str(rec.get("listing_type")), "bill_years": years,
            "first_late_day": late.isoformat() if late else None, "source": rec.get("source"),
            "marked_at": today.isoformat()}
    old_raw = rec.get("raw") if isinstance(rec.get("raw"), dict) else {}
    return {"key": li.dedupe_key(), "before": before, "after": after, "mark": mark,
            "stored": old_raw.get("distress_stack"),
            "patch": {"raw": {MARK: mark, "distress_stack": after}},
            "undo": {"raw": {MARK: None, "distress_stack": old_raw.get("distress_stack")}}}


def _t(ds) -> str:
    return str((ds or {}).get("tier") or "none")


def relabel(args) -> int:
    today = date.fromisoformat(args.as_of) if args.as_of else date.today()
    c: Counter = Counter()
    moves: Counter = Counter()
    lost: Counter = Counter()
    kept_sig: Counter = Counter()
    examples: list[dict] = []
    per_county: Counter = Counter()       # the examples are split evenly between the two counties
    out = open(args.plan_out, "w") if args.plan_out else None
    if out:
        Path(args.plan_out).parent.mkdir(parents=True, exist_ok=True)
    for rec in iter_board_rows(REPO / "docs" / "listings.json.gz"):
        src = str(rec.get("source") or "")
        if src not in SOURCES:
            continue
        name = "Greenville" if "greenville" in src else "Greenwood"
        c[f"{name}: rows"] += 1
        try:
            s = simulate(rec, today)
        except Exception as exc:  # noqa: BLE001
            c[f"{name}: could not be scored ({type(exc).__name__})"] += 1
            continue
        if s is None:
            c[f"{name}: left alone ({guard.verdict(rec, today)})"] += 1
            continue
        c[f"{name}: would be marked"] += 1
        moves[(name, _t(s["before"]), _t(s["after"]))] += 1
        b, a = set(s["before"].get("signals") or []), set(s["after"].get("signals") or [])
        for x in b - a:
            lost[x] += 1
        for x in a:
            kept_sig[x] += 1
        c[f"{name}: keeps another signal"] += bool(a)
        c[f"{name}: stored tier differs from recomputed"] += _t(s["stored"]) != _t(s["before"])
        if per_county[name] < (args.examples + 1) // 2 and len(examples) < args.examples:
            per_county[name] += 1
            examples.append({"county": name, "parcel": rec.get("parcel_id"), "type": f"tax_lien -> {NEW_TYPE}",
                             "bill_years": s["mark"]["bill_years"], "first_late_day": s["mark"]["first_late_day"],
                             "before": {k: s["before"].get(k) for k in ("tier", "score", "stack", "signals")},
                             "after": {k: s["after"].get(k) for k in ("tier", "score", "stack", "signals")},
                             "grade": ((rec.get("raw") or {}).get("grade") or {}).get("overall")})
        if out:
            out.write(json.dumps({k: s[k] for k in ("key", "patch", "undo")}, default=str) + "\n")
    if out:
        out.close()
    print(f"as of {today}. DRY RUN: nothing on the board was changed.")
    for k in sorted(c):
        print(f"  {k}: {c[k]:,}")
    print("tier before -> after (recomputed by the real scorer):")
    for (name, b, a), n in sorted(moves.items(), key=lambda x: -x[1]):
        print(f"  {name}: {b} -> {a}: {n:,}")
    print("signals lost:", dict(lost.most_common(8)))
    print("signals still on marked rows:", dict(kept_sig.most_common(12)))
    print(f"{len(examples)} example rows:")
    for e in examples:
        print("  " + json.dumps(e, default=str))
    if args.plan_out:
        print(f"plan and undo file: {args.plan_out}")
    return 0


def promote(args) -> int:
    from foreclosure_scraper.verification.ledger import Ledger  # noqa: F401  (import check only)
    import glob
    plan = [json.loads(line) for line in open(args.plan)]
    late_by_key = {p["key"]: p["patch"]["raw"][MARK]["first_late_day"] for p in plan}
    verdicts: dict[str, tuple[str, str]] = {}
    for f in glob.glob(str(REPO / "docs" / "handoff" / "verification" / "tax_lien" / "*.json")):
        d = json.load(open(f))
        rows = d.get("rows") if isinstance(d, dict) else None
        if not isinstance(rows, dict):
            continue
        for e in rows.values():
            la = e.get("latest") or {}
            for k in e.get("keys") or []:
                verdicts[k] = (str(la.get("verdict")), str(la.get("checked_at") or ""))
    c: Counter = Counter()
    for key, late in late_by_key.items():
        v = verdicts.get(key)
        if v is None:
            c["no verdict yet: stays marked"] += 1
        elif late and v[1][:10] < late:
            c["verdict is from before the bill was late: stays marked, check again"] += 1
        elif v[0] == "confirmed":
            c["confirmed still unpaid after the due date: would be restored to tax_lien"] += 1
        else:
            c[f"checked after the due date, {v[0]}: stays marked (or remove)"] += 1
    print(f"DRY RUN: {len(plan):,} marked rows in the plan")
    for k, n in c.most_common():
        print(f"  {k}: {n:,}")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--mode", choices=("relabel", "promote"), default="relabel")
    ap.add_argument("--as-of", default="", help="YYYY-MM-DD (default today)")
    ap.add_argument("--plan-out", default="", help="write the per-row plan and undo here (JSON lines)")
    ap.add_argument("--plan", default="", help="promote mode: the plan file written earlier")
    ap.add_argument("--examples", type=int, default=10)
    ap.add_argument("--apply", action="store_true", help="refused: the owner has not decided")
    args = ap.parse_args(argv)
    sys.stdout.reconfigure(line_buffering=True)
    if args.apply:
        print("REFUSED: this tool has no apply step. Relabelling these rows is the owner's decision.")
        return 2
    return promote(args) if args.mode == "promote" else relabel(args)


if __name__ == "__main__":
    raise SystemExit(main())
