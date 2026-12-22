#!/usr/bin/env python3
"""Read-only dry run of the as-is equity sanity guard (enrichment_equity.
as_is_value_implausible, valuation/grading.equity_pct_for_ranking, distress_score.
_equity_info) on the FULL distress scorer, not just the equity band.

Compares the guard's OWN effect, not "today vs whenever the board was last scored":
every group is scored twice with the exact same, current code -- once with the guard
active (the real as_is_value_implausible) and once with it stubbed to always say
"plausible" (the pre-guard behavior) -- and the two fresh results are diffed against
each other. Diffing against the board's stored distress_stack.tier instead would also
pick up every unrelated scoring change since the row was last actually scored, which
swamped the signal in an earlier version of this script (HOT 113->1,889 on VM3, almost
none of it from the guard) -- not what "what does deploying this guard change" asks.

Makes no change to the board: hydrate() builds fresh Listing objects per call, nothing
here ever calls a patch/apply function.

    python scripts/distress_dryrun_as_is_guard.py --sample-groups 0
"""
from __future__ import annotations

import argparse
import copy
import json
import os
import random
import sys
from collections import Counter
from datetime import date
from pathlib import Path

os.environ.setdefault("LOG_LEVEL", "ERROR")  # keep per-group equity.done/distress_score.done noise off stdout

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))
sys.path.insert(0, str(REPO / "scripts"))

from foreclosure_scraper import board_db  # noqa: E402
from foreclosure_scraper import enrichment_equity  # noqa: E402
from foreclosure_scraper.distress_score import score_board  # noqa: E402
from foreclosure_scraper.main import _setup_logging  # noqa: E402
from score_board_streaming import plan, hydrate, read_batch  # noqa: E402

_setup_logging()  # honors LOG_LEVEL=ERROR set above -- keeps per-group info noise off stdout

_real_implausible = enrichment_equity.as_is_value_implausible


def _never_implausible(as_is_value, pct_as_is, assessed_value):
    return None


def _score_group_fresh(raws, today, suspicious):
    """raws: list of raw dicts (already deep-copied for this pass). Rehydrates
    Listing objects from them, runs enrich_equity + score_board, returns the list
    of resulting distress_stack dicts in the same order."""
    lis = []
    for d in raws:
        li = hydrate(d)
        if li is None:
            continue
        lis.append(li)
    if not lis:
        return []
    enrichment_equity.enrich_equity(lis)
    score_board(lis, previous_path=Path("/nonexistent/previous.json"), today=today,
                suspicious_keys=suspicious)
    return [li.raw.get("distress_stack") if isinstance(li.raw, dict) else {} for li in lis]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--sample-groups", type=int, default=2000,
                     help="0 = whole board, no sampling (every group)")
    args = ap.parse_args(argv)

    conn = board_db.connect()
    groups, key_of, per_key, suspicious = plan(conn)
    print(json.dumps({"total_groups": len(groups), "suspicious_excluded": len(suspicious)}))

    if args.sample_groups and args.sample_groups < len(groups):
        random.seed(0)
        groups = random.sample(groups, args.sample_groups)

    shared = board_db._Shared(conn)
    today = date.today()

    tier_without, tier_with = Counter(), Counter()
    transitions = Counter()
    entering_hot, leaving_hot, flips = [], [], []
    touched_groups = 0
    conflict_rows = 0

    for ids in groups:
        batch = read_batch(conn, shared, ids)
        if not batch:
            continue
        any_touched = False
        raws = []
        for lid, d in batch:
            raw = d.get("raw") if isinstance(d.get("raw"), dict) else {}
            eq = raw.get("equity")
            calc = raw.get("calc")
            if isinstance(eq, dict) and eq.get("pct") is not None and isinstance(calc, dict) and calc.get("as_is_value"):
                any_touched = True
            raws.append(d)
        if not any_touched:
            continue
        touched_groups += 1

        enrichment_equity.as_is_value_implausible = _never_implausible
        try:
            without_guard = _score_group_fresh(copy.deepcopy(raws), today, suspicious)
        finally:
            enrichment_equity.as_is_value_implausible = _real_implausible
        with_guard = _score_group_fresh(copy.deepcopy(raws), today, suspicious)

        for d, ds_without, ds_with in zip(raws, without_guard, with_guard):
            old_tier = (ds_without or {}).get("tier") or "COLD"
            old_band = (ds_without or {}).get("equity_band")
            new_tier = (ds_with or {}).get("tier") or "COLD"
            new_band = (ds_with or {}).get("equity_band")
            conflict = bool((ds_with or {}).get("equity_value_conflict"))
            if conflict:
                conflict_rows += 1

            tier_without[old_tier] += 1
            tier_with[new_tier] += 1
            transitions[f"{old_tier}->{new_tier}"] += 1

            key = d.get("dedupe_key") or d.get("parcel_id") or d.get("source_url")
            if old_tier != "HOT" and new_tier == "HOT" and len(entering_hot) < 20:
                entering_hot.append({"key": key, "old_band": old_band, "new_band": new_band,
                                      "conflict": conflict})
            if old_tier == "HOT" and new_tier != "HOT" and len(leaving_hot) < 20:
                leaving_hot.append({"key": key, "old_band": old_band, "new_band": new_band,
                                     "conflict": conflict,
                                     "reason": ("as-is value conflict" if conflict
                                                else "equity band changed under as-is")})
            if (old_tier != new_tier or old_band != new_band) and len(flips) < 20:
                flips.append({"key": key, "old_tier": old_tier, "new_tier": new_tier,
                               "old_band": old_band, "new_band": new_band, "conflict": conflict})

    print(json.dumps({
        "groups_scored": len(groups),
        "groups_with_as_is_candidate": touched_groups,
        "rows_scored": sum(tier_without.values()),
        "rows_flagged_value_conflict": conflict_rows,
        "tier_WITHOUT_guard": dict(tier_without),
        "tier_WITH_guard": dict(tier_with),
        "transitions": dict(transitions),
        "entering_hot_examples": entering_hot,
        "leaving_hot_examples": leaving_hot,
        "flip_examples": flips,
    }, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
