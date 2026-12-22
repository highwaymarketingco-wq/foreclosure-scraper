#!/usr/bin/env python3
"""Re-score the rows whose stored distress_stack still carries a divorce signal that the fixed
scorer no longer gives (the 2026-12-22 fix: the filing date comes only from the owner's own
case; see distress_score._divorce_signal and name_normalize.caption_case_agrees).

A row is in scope when the OLD rule scored its divorce (some case agrees on the middle initial
and the newest case of anyone on the row is within the window) and the fixed scorer does not.
Each such row's whole parcel group is re-scored with the real scorer
(distress_score._parcel_key / _score_group / _copy_ds / flip_outside_footprint, as
scripts/rescore_greenville_distress_correction.py does) and the new stack is patched through
web_artifact.patch_existing_rows under the board lock.

Only rows whose STORED stack lists a divorce are patched. Most in-scope rows have no stored
score at all (the full pipeline has not run since October), so nothing stored on them came
from the bug.

Because the stored stacks come from older scoring runs, a fresh score can differ for reasons
other than the divorce. The report separates the two: "from the fix" compares a fresh score
under the old divorce rule with a fresh score under the fixed one.

    python scripts/rescore_divorce_date_fix.py                 # dry run
    python scripts/rescore_divorce_date_fix.py --apply         # writes an undo file first
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter, defaultdict
from datetime import date, datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))

import foreclosure_scraper.distress_score as ds_mod  # noqa: E402
from foreclosure_scraper.board_stream import iter_board_rows  # noqa: E402
from foreclosure_scraper.dedupe import suspicious_parcel_keys  # noqa: E402
from foreclosure_scraper.distress_score import (  # noqa: E402
    _DIVORCE_PARTY_ROLES, _copy_ds, _divorce_signal, _parcel_key, _score_group, flip_outside_footprint,
)
from foreclosure_scraper.models import Listing, ListingType, PropertyKind  # noqa: E402
from foreclosure_scraper.name_normalize import party_middle_verdict  # noqa: E402
from foreclosure_scraper.signal_freshness import to_date  # noqa: E402
from foreclosure_scraper.web_artifact import _APPEND_SIG_FIELDS, BoardLockBusy, board_lock, patch_existing_rows  # noqa: E402

MARK = "divorce_date_rescore"
UNDO = REPO / "data" / "undo" / "divorce_date_rescore_2026-12-22.jsonl"
BOARD = REPO / "docs" / "listings.json.gz"


def old_rule_scored(dv: dict, owner, today: date) -> bool:
    cases = [c for c in dv.get("cases") or [] if isinstance(c, dict)]
    if party_middle_verdict(owner, [c.get("parties") for c in cases]) != "agrees":
        return False
    dates = []
    for c in cases:
        role = str(c.get("role") or "").strip().lower()
        if role and role not in _DIVORCE_PARTY_ROLES:
            continue
        d = to_date(c.get("filed_date"))
        if d:
            dates.append(d)
    return bool(dates) and (today - max(dates)).days / 365.25 <= ds_mod._DIVORCE_WINDOW_YEARS


def in_scope(rec: dict, today: date) -> bool:
    raw = rec.get("raw") if isinstance(rec.get("raw"), dict) else {}
    dv = raw.get("divorce")
    if not isinstance(dv, dict) or not dv.get("case_count"):
        return False
    owner = rec.get("owner_name")
    return old_rule_scored(dv, owner, today) and _divorce_signal(raw, today, owner) is None


def stored_divorce(stack) -> bool:
    """Does the stored stack carry a divorce (as a scored signal, or the enricher's category)?"""
    if not isinstance(stack, dict):
        return False
    cats = stack.get("categories")
    cats = list(cats) if isinstance(cats, (list, dict)) else []
    return "divorce" in (stack.get("signals") or []) or "divorce" in cats


def group_id(rec: dict):
    p = str(rec.get("parcel_id") or "").strip()
    if not p:
        return None
    return (str(rec.get("state") or "").upper(), str(rec.get("county") or "").strip().lower(), p)


def light_key(rec: dict):
    try:
        return Listing.model_construct(**{k: rec.get(k) for k in _APPEND_SIG_FIELDS}).dedupe_key()
    except Exception:  # noqa: BLE001
        return None


def hydrate(d: dict):
    fields = {k: v for k, v in d.items() if k in Listing.model_fields}
    for ef, enum in (("listing_type", ListingType), ("property_kind", PropertyKind)):
        if isinstance(fields.get(ef), str):
            try:
                fields[ef] = enum(fields[ef])
            except ValueError:
                fields.pop(ef, None)
    try:
        li = Listing.model_validate(fields)
    except Exception:  # noqa: BLE001
        return None
    li.raw = d.get("raw") or {}
    return li


def score_groups(groups, today, old_divorce: bool):
    """{id(listing): stack} for every active listing, scored with the fixed or the old rule."""
    keep = ds_mod.caption_case_agrees
    if old_divorce:
        ds_mod.caption_case_agrees = lambda *a, **k: True      # the old behaviour: any case dates it
    try:
        out = {}
        for group in groups:
            active = [li for li in group if not (li.raw or {}).get("sold_confirmed") and not flip_outside_footprint(li)]
            if active:
                st = _score_group(active, {}, today)
                for li in active:
                    out[id(li)] = _copy_ds(st)
        return out
    finally:
        ds_mod.caption_case_agrees = keep


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--as-of", default="")
    args = ap.parse_args(argv)
    sys.stdout.reconfigure(line_buffering=True)
    today = date.fromisoformat(args.as_of) if args.as_of else date.today()
    c: Counter = Counter()

    wanted, loose = set(), []
    for rec in iter_board_rows(BOARD):
        if in_scope(rec, today):
            c["rows in scope"] += 1
            g = group_id(rec)
            if g:
                wanted.add(g)
            else:
                loose.append(rec)
    members = defaultdict(list)
    key_count: Counter = Counter()
    for rec in iter_board_rows(BOARD):
        key_count[light_key(rec)] += 1
        g = group_id(rec)
        if g in wanted:
            members[g].append(rec)
    recs = [r for rs in members.values() for r in rs] + loose
    lis, rec_of = [], {}
    for r in recs:
        li = hydrate(r)
        if li is None:
            c["could not be read as a listing"] += 1
            continue
        lis.append(li)
        rec_of[id(li)] = r
    suspicious = suspicious_parcel_keys(lis)
    groups = defaultdict(list)
    for li in lis:
        groups[_parcel_key(li, suspicious)].append(li)
    groups = [g for g in groups.values() if any(in_scope(rec_of[id(li)], today) for li in g)]
    new = score_groups(groups, today, old_divorce=False)
    old = score_groups(groups, today, old_divorce=True)

    patches, undo = {}, []
    for g in groups:
        for li in g:
            if id(li) not in new:
                c["left alone: sold or outside the footprint"] += 1
                continue
            rec = rec_of[id(li)]
            raw = rec.get("raw") or {}
            stored = raw.get("distress_stack") or {}
            n, o = new[id(li)], old[id(li)]
            scope = in_scope(rec, today)
            c["rows in the affected parcel groups"] += 1
            if scope:
                c["in scope: stored stack lists divorce"] += stored_divorce(stored)
                c[f"in scope: tier from the fix {o.get('tier')} -> {n.get('tier')}"] += 1
                c["in scope: no signal left"] += not (n.get("signals") or [])
                c["in scope: stored tier already differed from a fresh score under the old rule"] += stored.get("tier") != o.get("tier")
            if n == stored:
                c["no change needed"] += 1
                continue
            if not stored_divorce(stored):
                # nothing stored here came from the bug: most of these rows have never been
                # scored at all, and giving them a first score is the pipeline's job, not this
                # correction's
                c["left alone: " + ("no stored score" if not stored else "stored score does not list a divorce")] += 1
                continue
            key = light_key(rec)
            if key is None or key_count[key] != 1:
                c["left alone: key shared with another row"] += 1
                continue
            c[f"to patch: stored tier {stored.get('tier')} -> {n.get('tier')}"] += 1
            patches[key] = {"raw": {"distress_stack": n, MARK: {
                "ts": datetime.now(timezone.utc).isoformat(), "tier_before": stored.get("tier"),
                "tier_after": n.get("tier"), "in_scope": scope}}}
            undo.append({"key": key, "raw": {"distress_stack": raw.get("distress_stack"), MARK: raw.get(MARK)}})
    for k in sorted(c):
        print(f"  {k}: {c[k]:,}")
    print(f"to patch: {len(patches):,} rows")
    if not args.apply:
        print("DRY RUN: nothing written.")
        return 0
    UNDO.parent.mkdir(parents=True, exist_ok=True)
    with open(UNDO, "w") as fh:
        for u in undo:
            fh.write(json.dumps(u, default=str) + "\n")
    print(f"undo file: {UNDO} ({len(undo):,} rows)")
    try:
        with board_lock(REPO, owner="rescore_divorce_date_fix", wait=1800, poll=10):
            res = patch_existing_rows(patches, {"rescore_divorce_date_fix": f"{len(patches)} rows"}, docs_dir=REPO / "docs")
    except BoardLockBusy as exc:
        print(f"{exc}: nothing written.")
        return 1
    print("patched:", {k: res.get(k) for k in ("patches", "matched", "applied", "not_found", "written")})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
