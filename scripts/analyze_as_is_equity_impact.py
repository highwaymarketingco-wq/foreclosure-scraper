#!/usr/bin/env python3
"""Read-only analysis: for a sample of rows that have both raw['equity'] and
raw['calc']['as_is_value'], recompute equity on the as-is value instead of ARV
(same payoff_estimate and senior_liens already stored -- just a different
denominator/first term) and report how the risk_score equity term and the
equity_band/HOT-gate banding would differ. Makes no change to the board or to
any pipeline module; written for the ARV-vs-as-is equity proposal
(docs/DPA_LEAD_RULES.md rule 12 / rule "value is as-is, never after-repair").

    python scripts/analyze_as_is_equity_impact.py --sample-rows 500
"""
from __future__ import annotations

import argparse
import json
import random
import sys
from collections import Counter
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))

from foreclosure_scraper import board_db  # noqa: E402


def band(pct: float | None) -> str | None:
    if pct is None:
        return None
    if pct >= 0.40:
        return "high"
    if pct >= 0.15:
        return "med"
    return "low"


def risk_term(pct: float | None, underwater: bool) -> int:
    if pct is None:
        return 0
    if underwater:
        return -12
    if pct >= 0.40:
        return 6
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--sample-rows", type=int, default=500)
    args = ap.parse_args(argv)

    conn = board_db.connect()
    candidates = []
    for rec in board_db.iter_records(conn=conn, drop_detail=False):
        raw = rec.get("raw") if isinstance(rec.get("raw"), dict) else {}
        eq = raw.get("equity") if isinstance(raw.get("equity"), dict) else None
        calc = raw.get("calc") if isinstance(raw.get("calc"), dict) else None
        if not eq or eq.get("pct") is None:
            continue
        if eq.get("payoff_estimate") is None or eq.get("senior_liens") is None:
            continue
        if not calc or not calc.get("as_is_value"):
            continue
        tier = ((raw.get("distress_stack") or {}).get("tier")
                if isinstance(raw.get("distress_stack"), dict) else None)
        candidates.append((eq, calc, tier))

    print(json.dumps({"candidates": len(candidates)}))
    if args.sample_rows and args.sample_rows < len(candidates):
        random.seed(0)
        candidates = random.sample(candidates, args.sample_rows)

    band_before, band_after = Counter(), Counter()
    risk_delta_before, risk_delta_after = Counter(), Counter()
    flips = []
    underwater_before = underwater_after = 0
    tier_band_changed = Counter()   # tier -> count whose band actually flips

    for eq, calc, tier in candidates:
        arv_pct = eq["pct"]
        arv_underwater = bool(eq.get("is_underwater"))
        as_is_value = calc["as_is_value"]
        payoff = eq["payoff_estimate"]
        liens = eq["senior_liens"]
        as_is_equity = as_is_value - payoff - liens
        as_is_pct = round(as_is_equity / as_is_value, 3) if as_is_value else None
        as_is_underwater = as_is_equity < 0

        b_before, b_after = band(arv_pct), band(as_is_pct)
        band_before[b_before] += 1
        band_after[b_after] += 1
        risk_delta_before[risk_term(arv_pct, arv_underwater)] += 1
        risk_delta_after[risk_term(as_is_pct, as_is_underwater)] += 1
        underwater_before += arv_underwater
        underwater_after += as_is_underwater

        if b_before != b_after:
            tier_band_changed[tier or "untiered"] += 1
            if len(flips) < 20:
                flips.append({
                    "tier": tier, "arv_used": eq.get("arv_used"), "as_is_value": as_is_value,
                    "payoff_estimate": payoff, "senior_liens": liens,
                    "arv_pct": arv_pct, "as_is_pct": as_is_pct,
                    "band_before": b_before, "band_after": b_after,
                })

    print(json.dumps({
        "sampled": len(candidates),
        "equity_band_before": dict(band_before),
        "equity_band_after_as_is": dict(band_after),
        "risk_score_equity_term_before": dict(risk_delta_before),
        "risk_score_equity_term_after_as_is": dict(risk_delta_after),
        "underwater_before": underwater_before,
        "underwater_after_as_is": underwater_after,
        "band_changed_by_tier": dict(tier_band_changed),
        "band_flip_examples": flips,
    }, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
