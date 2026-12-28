#!/usr/bin/env python3
"""Dry run for the 2026-12-28 scoring items R1 to R3: tier moves per rule, on the board database.

Read only (the database is opened mode=ro; there is no --apply). Rows are streamed by parcel group
exactly as scripts/score_board_streaming.py reads them (same verdicts, county tax check, stale
downrank and holds), and each group a rule can touch is scored with the rule on and off, so a
move belongs to the rule and not to other changes waiting for a re-score.

  R1  late single-year or not-yet-due tax balance (already in the scorer): rows still ranked
  R2  distress_score.RULE_UNSCORED_ZERO_SCORE
  R3  distress_score.RULE_HOT_ONE_PROBLEM

    python scripts/r1_r3_rule_dry_run.py --new-hot-out <file.jsonl>
"""
from __future__ import annotations

import argparse
import copy
import json
import logging
import os
import sys
from collections import Counter
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import score_board_streaming as S  # noqa: E402  (puts this checkout's src on the path)

from foreclosure_scraper import board_db, distress_score as D  # noqa: E402

VARIANTS = {"base": (False, False), "R2": (True, False), "R3": (False, True), "all": (True, True)}
NO_PREVIOUS = Path("/nonexistent/previous.json")
TAX = {"tax_lien", "tax_sale", "tax_lien_chronic"}


def score(lis, cats, variant, today, suspicious):
    """{id(listing): stack} of one group under one variant, with the pipeline's stale downrank."""
    D.RULE_UNSCORED_ZERO_SCORE, D.RULE_HOT_ONE_PROBLEM = VARIANTS[variant]
    for li in lis:
        li.raw.pop("distress_stack", None)
        li.raw.pop("board_category", None)
        if cats[id(li)] is not None:
            li.raw["board_category"] = cats[id(li)]
    try:
        D.score_board(lis, previous_path=NO_PREVIOUS, today=today, suspicious_keys=suspicious,
                      leave_scored_sources=())
    except D.ScoreBoardError:
        pass
    out = {}
    for li in lis:
        ds = li.raw.get("distress_stack") or {}
        if ds.get("tier") == "HOT" and S._stale_reason(li, li.raw, today):
            ds = {**ds, "tier": "WARM", "downranked_stale": True}
        out[id(li)] = ds
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--as-of", default="")
    ap.add_argument("--ledger-dir", default="")
    ap.add_argument("--new-hot-out", default="")
    ap.add_argument("--batch-rows", type=int, default=5000)
    ap.add_argument("--limit-groups", type=int, default=0)
    args = ap.parse_args(argv)
    if args.ledger_dir:
        os.environ["VERIFICATION_LEDGER_DIR"] = str(Path(args.ledger_dir).resolve())
    logging.disable(logging.CRITICAL)
    try:
        import structlog
        structlog.configure(wrapper_class=structlog.make_filtering_bound_logger(logging.CRITICAL))
    except ImportError:
        pass
    today = date.fromisoformat(args.as_of) if args.as_of else date.today()
    conn = S.open_board(False)
    groups, _key_of, _per_key, suspicious = S.plan(conn, exclude_sources=S.excluded_sources())
    if args.limit_groups:
        groups = groups[:args.limit_groups]
    shared = board_db._Shared(conn)
    c: Counter = Counter()
    moves = {r: Counter() for r in ("R2", "R3", "all")}
    stored_moves: Counter = Counter()
    hot_by: Counter = Counter()
    fh = open(args.new_hot_out, "w") if args.new_hot_out else None
    i = 0
    while i < len(groups):
        batch, ids = [], []
        while i < len(groups) and len(ids) < args.batch_rows:
            batch.append(groups[i])
            ids.extend(groups[i])
            i += 1
        lis_by_id, stored = {}, {}
        for lid, rec in S.read_batch(conn, shared, ids):
            li = S.hydrate(rec)
            if li is None:
                continue
            lis_by_id[lid] = li
            stored[lid] = (copy.deepcopy(li.raw.get("distress_stack")), li.raw.get("board_category"))
        lis = list(lis_by_id.values())
        S.apply_verification(lis)
        S.restore_county_tax(lis, Counter())
        for g in batch:
            grp = [lis_by_id[x] for x in g if x in lis_by_id]
            if not grp:
                continue
            gids = [x for x in g if x in lis_by_id]
            cats = {id(lis_by_id[x]): stored[x][1] for x in gids}
            new = score(grp, cats, "all", today, suspicious)
            labelled = {id(li): li.raw.get("board_category") for li in grp}
            years = {id(li): D.tax_years_standing(li, today) for li in grp}
            touched = any(D.unscored_category(li) or new[id(li)].get("tier") == "HOT" for li in grp)
            res = {v: (score(grp, cats, v, today, suspicious) if touched else new)
                   for v in ("base", "R2", "R3")}
            res["all"] = new
            block = next((b[0] for b in (S.hot_block_reasons(li, new[id(li)], today) for li in grp) if b), None)
            for lid in gids:
                li = lis_by_id[lid]
                k = id(li)
                c["rows"] += 1
                old_ds = stored[lid][0]
                ot = (old_ds or {}).get("tier") or "none"
                base = res["base"][k]
                bt = base.get("tier") or "none"
                for v in ("R2", "R3", "all"):
                    nt = res[v][k].get("tier") or "none"
                    if v != "R2" and nt == "HOT" and bt != "HOT" and block:
                        nt = bt                                    # the apply pass holds it
                    moves[v][(bt, nt)] += 1
                now = new[k]
                nt = now.get("tier") or "none"
                why = S.held_reason(old_ds, now, li.raw.get("verification"), today)
                if not why and nt == "HOT" and ot != "HOT" and block:
                    why = S.HOT_HOLD + block
                stored_moves[(ot, ot if why else nt)] += 1
                # R1: late single-year or not-yet-due rows still ranked, and what ranks them
                st = years[k]
                if st and st[0] in ("one_year_late", "not_due") and nt in ("HOT", "WARM"):
                    sig = set(now.get("signals") or [])
                    c[f"R1 {st[0]} rows at {nt}"] += 1
                    if sig & TAX:
                        c[f"R1 {st[0]} at {nt}: parcel keeps a tax signal (exemption or 2+ year sibling)"] += 1
                    if "recorded_debt" in sig:
                        c[f"R1 {st[0]} at {nt}: parcel keeps recorded debt"] += 1
                # R2
                cat = D.unscored_category(li)
                if cat:
                    if res["base"][k].get("score"):
                        c[f"R2 scored before, {cat}"] += 1
                    if now.get("score"):
                        c[f"R2 still scored after, {cat}"] += 1
                    if cat == "bank_owned" and cats[k] is None and labelled[k] == "bank_owned":
                        c["R2 REO rows labelled"] += 1
                    if cat == "registry_site" and res["base"][k].get("score"):
                        c[f"R2 registry_site scored, property_kind {getattr(li.property_kind, 'value', li.property_kind)}"] += 1
                # R3
                if res["R3"][k].get("tier") == "HOT" and bt != "HOT":
                    if block:
                        c["R3 would be HOT, held by the apply pass: " + block] += 1
                        continue
                    if nt != "HOT":
                        continue                                   # zeroed by R2
                    sig = tuple(now.get("signals") or [])
                    hot_by["state " + str(li.state)] += 1
                    hot_by["signals " + "+".join(sig)] += 1
                    hot_by["from " + bt] += 1
                    hot_by[f"stack {now.get('stack')}"] += 1
                    stg = (li.raw.get("sc_tax_stage") or {}).get("stage") if li.state == "SC" else None
                    if stg:
                        hot_by["SC stage " + stg] += 1
                    if fh:
                        fh.write(json.dumps({"id": lid, "state": li.state, "county": li.county,
                                             "source": li.source, "from": bt, "signals": sig,
                                             "stored_tier": ot, "held": bool(why),
                                             "equity_band": now.get("equity_band")}) + "\n")
                elif res["base"][k].get("tier") == "HOT" and res["R3"][k].get("tier") != "HOT":
                    c["R3 HOT lost (must be 0)"] += 1
        if i // 20000 != (i - len(batch)) // 20000:
            print(f"  {c['rows']:,} rows", flush=True)
    if fh:
        fh.close()
    print(f"as of {today}. DRY RUN: nothing written.")
    for k in sorted(c):
        print(f"  {k}: {c[k]:,}")
    for name, m in (("base -> R2 only", moves["R2"]), ("base -> R3 only", moves["R3"]),
                    ("base -> all rules", moves["all"]), ("stored -> all rules (what --apply writes)", stored_moves)):
        print(name + ", tier moves:")
        for (a, b), n in sorted(m.items(), key=lambda x: -x[1]):
            if a != b:
                print(f"  {a} -> {b}: {n:,}")
        print("  tiers after: " + ", ".join(f"{t} {sum(n for (_a, b), n in m.items() if b == t):,}"
                                            for t in ("HOT", "WARM", "COLD")))
    print("new HOT from R3, by:")
    for k, n in hot_by.most_common(45):
        print(f"  {k}: {n:,}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
