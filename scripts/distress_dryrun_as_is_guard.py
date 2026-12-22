#!/usr/bin/env python3
"""Read-only dry run of the as-is equity sanity guard (enrichment_equity.
as_is_value_implausible, valuation/grading.equity_pct_for_ranking, distress_score.
_equity_info) through the SAME path score_board_streaming.py --apply uses in
production, not bare distress_score.score_board: verification verdicts are attached
(apply_verification), the HOT-downrank for a stale/sale-passed source runs, and the
hold logic (held_reason, hot_block_reasons) decides whether a row's STORED tier would
actually move or stay held. Scoring with distress_score alone skips all three, which
inflates "new HOT" counts with promotions that hold would have blocked (the audit
session's 2026-12-22 hand-read found 56 of 81 such raw promotions did not stand).

Compares the guard's OWN effect, not "today vs whenever the board was last scored":
every row is scored twice through this full pipeline with the exact same, current
code -- once with the guard active (the real as_is_value_implausible) and once with it
stubbed to always say "plausible" (the pre-guard behavior) -- and the two fresh
EFFECTIVE tiers (post-hold-resolution, i.e. what --apply would actually write) are
diffed against each other. Diffing against the board's stored distress_stack.tier
instead would also pick up every unrelated scoring change since the row was last
actually scored, which swamped the signal in an earlier version of this script (HOT
113->1,889 on VM3, almost none of it from the guard).

apply_verification() reloads and reparses the whole verification-ledger directory from
disk on every call (verification.ledger.load_all has no cache) -- the production
pipeline calls it once per ~5,000-row batch, so group the as-is-touched rows into
batches of the same size and call it once per batch per pass, not once per individual
parcel group: the first version of this fix called it once per small parcel group
(mostly 1 row), ~163,000 times for a whole-board pass, and never finished in under an
hour.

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
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path

os.environ.setdefault("LOG_LEVEL", "ERROR")  # keep per-group equity.done/distress_score.done noise off stdout

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))
sys.path.insert(0, str(REPO / "scripts"))

from foreclosure_scraper import board_db  # noqa: E402
from foreclosure_scraper import enrichment_equity  # noqa: E402
from foreclosure_scraper.distress_score import ScoreBoardError, score_board  # noqa: E402
from foreclosure_scraper.main import _setup_logging  # noqa: E402
from foreclosure_scraper.verification.apply import apply_verification  # noqa: E402
from score_board_streaming import (  # noqa: E402
    held_reason, hot_block_reasons, hydrate, plan, read_batch, HOT_HOLD, _stale_reason,
)

_setup_logging()  # honors LOG_LEVEL=ERROR set above -- keeps per-group info noise off stdout

_real_implausible = enrichment_equity.as_is_value_implausible
BATCH_ROWS = 5000  # matches score_board_streaming.py main()'s --batch-rows default


def _never_implausible(as_is_value, pct_as_is, assessed_value):
    return None


def _score_batch_fresh(raws, gids, today, suspicious):
    """raws/gids: parallel lists -- raws[i] is a raw doc, gids[i] says which original
    parcel group it came from. Rehydrates Listing objects and runs the same steps
    score_board_streaming.main() runs per batch, before its patch-write step:
    enrich_equity, apply_verification (ONE call for the whole batch -- this is what
    makes a whole-board pass finish in minutes instead of never), score_board, the
    stale/sale-passed HOT->WARM downrank, and hot_block_reasons computed per parcel
    group (by gid) the same way main()'s by_gid loop does it.
    Returns a list of (distress_stack, verification, hot_block_or_None) in the same
    order as raws."""
    lis, kept_gids = [], []
    for d, gid in zip(raws, gids):
        li = hydrate(d)
        if li is None:
            continue
        lis.append(li)
        kept_gids.append(gid)
    if not lis:
        return []
    enrichment_equity.enrich_equity(lis)
    apply_verification(lis)
    try:
        score_board(lis, previous_path=Path("/nonexistent/previous.json"), today=today,
                    suspicious_keys=suspicious)
    except ScoreBoardError:
        pass
    for li in lis:
        ds = li.raw.get("distress_stack")
        if isinstance(ds, dict) and ds.get("tier") == "HOT":
            found = _stale_reason(li, li.raw, today)
            if found:
                ds = copy.deepcopy(ds)
                ds.update(tier="WARM", downranked_stale=True, downranked_reason=found[0])
                li.raw["distress_stack"] = ds
    by_gid = defaultdict(list)
    for li, gid in zip(lis, kept_gids):
        by_gid[gid].append(li)
    hot_block = {}
    for grp in by_gid.values():
        first = next((b[0] for b in (hot_block_reasons(x, x.raw.get("distress_stack"), today) for x in grp) if b),
                     None)
        if first:
            for x in grp:
                hot_block[id(x)] = first
    return [(li.raw.get("distress_stack"), li.raw.get("verification"), hot_block.get(id(li))) for li in lis]


def _effective_tier(old_ds, new_ds, new_ver, hot_block, today):
    """What --apply would actually leave on the board for this row: the newly computed
    tier, unless held_reason or the HOT hold says to keep the stored one instead."""
    old_t = (old_ds or {}).get("tier")
    new_t = (new_ds or {}).get("tier")
    why = held_reason(old_ds, new_ds, new_ver, today)
    if not why and new_t == "HOT" and old_t != "HOT" and hot_block:
        why = HOT_HOLD + hot_block
    return (old_t or "COLD") if why else (new_t or "COLD"), bool(why)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--sample-groups", type=int, default=2000,
                     help="0 = whole board, no sampling (every group)")
    args = ap.parse_args(argv)

    conn = board_db.connect()
    groups, key_of, per_key, suspicious = plan(conn)
    print(json.dumps({"total_groups": len(groups), "suspicious_excluded": len(suspicious)}), flush=True)

    if args.sample_groups and args.sample_groups < len(groups):
        random.seed(0)
        groups = random.sample(groups, args.sample_groups)

    shared = board_db._Shared(conn)
    today = date.today()

    tier_without, tier_with = Counter(), Counter()
    transitions = Counter()
    held_without, held_with = 0, 0
    entering_hot, leaving_hot, flips = [], [], []
    touched_groups = 0
    conflict_rows = 0

    # Batch across groups so apply_verification (no internal cache; reloads the whole
    # ledger directory from disk every call) runs a handful of times, not once per
    # 1-row parcel group.
    batch_raws, batch_gids, batch_olds, batch_rowcount = [], [], [], 0
    gid_counter = 0

    def flush_batch():
        nonlocal batch_raws, batch_gids, batch_olds, batch_rowcount
        nonlocal touched_groups, conflict_rows, held_without, held_with
        if not batch_raws:
            return
        enrichment_equity.as_is_value_implausible = _never_implausible
        try:
            without_guard = _score_batch_fresh(copy.deepcopy(batch_raws), batch_gids, today, suspicious)
        finally:
            enrichment_equity.as_is_value_implausible = _real_implausible
        with_guard = _score_batch_fresh(copy.deepcopy(batch_raws), batch_gids, today, suspicious)

        for d, (old_ds, old_ver), (ds_without, ver_without, hb_without), (ds_with, ver_with, hb_with) in zip(
                batch_raws, batch_olds, without_guard, with_guard):
            old_tier, held_w1 = _effective_tier(old_ds, ds_without, ver_without, hb_without, today)
            new_tier, held_w2 = _effective_tier(old_ds, ds_with, ver_with, hb_with, today)
            held_without += held_w1
            held_with += held_w2
            old_band = (ds_without or {}).get("equity_band")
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
        batch_raws, batch_gids, batch_olds, batch_rowcount = [], [], [], 0

    for ids in groups:
        batch = read_batch(conn, shared, ids)
        if not batch:
            continue
        any_touched = False
        group_raws, group_olds = [], []
        for lid, d in batch:
            raw = d.get("raw") if isinstance(d.get("raw"), dict) else {}
            eq = raw.get("equity")
            calc = raw.get("calc")
            if isinstance(eq, dict) and eq.get("pct") is not None and isinstance(calc, dict) and calc.get("as_is_value"):
                any_touched = True
            group_raws.append(d)
            group_olds.append((raw.get("distress_stack"), raw.get("verification")))
        if not any_touched:
            continue
        touched_groups += 1
        gid_counter += 1
        for d, old_pair in zip(group_raws, group_olds):
            batch_raws.append(d)
            batch_gids.append(gid_counter)
            batch_olds.append(old_pair)
        batch_rowcount += len(group_raws)
        if batch_rowcount >= BATCH_ROWS:
            flush_batch()
    flush_batch()

    print(json.dumps({
        "entry_point": "score_board_streaming's own pipeline (apply_verification + score_board "
                        "+ stale/sale-passed HOT downrank + held_reason/hot_block_reasons holds), "
                        "not bare distress_score.score_board; apply_verification batched at "
                        f"{BATCH_ROWS} rows/call to match production, not called per parcel group",
        "groups_scored": len(groups),
        "groups_with_as_is_candidate": touched_groups,
        "rows_scored": sum(tier_without.values()),
        "rows_flagged_value_conflict": conflict_rows,
        "rows_held_WITHOUT_guard": held_without,
        "rows_held_WITH_guard": held_with,
        "tier_WITHOUT_guard": dict(tier_without),
        "tier_WITH_guard": dict(tier_with),
        "transitions": dict(transitions),
        "entering_hot_examples": entering_hot,
        "leaving_hot_examples": leaving_hot,
        "flip_examples": flips,
    }, indent=2), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
