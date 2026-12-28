#!/usr/bin/env python3
"""Apply the absentee-estate floor to the parcel groups the scoring pass leaves standing. Dry run
unless --apply.

WHY: owner, 2026-12-24: heir-estate parcels (score_board_streaming.DEFAULT_EXCLUDED_SOURCES,
distress_score.KEEP_SCORE_SOURCES) are not re-scored and keep their WARM. Owner, 2026-12-28: an
estate property whose owner's mail goes elsewhere is WARM, "death not verified", on solid proof.
The standing parcels stored as COLD never met that second rule.

WHAT: only those parcel groups are read, and scored with the same verdicts, county tax check and
equity refresh as `score_board_streaming.py --by-id --refresh-equity`. A row is written only when
its stored tier is COLD and the new stack is WARM because of the estate floor (tier_floor ==
estate_absentee), and only these stack fields change: tier, tier_floor, estate_proof, labels (the
floor's one label is appended). Nothing is lowered; WARM and HOT rows are never touched. Left
alone, and counted: a row marked not a lead (raw.not_a_lead_reason: the full scorer can raise it
through its parcel group, this script never writes it), an expired paid/refuted verdict (the
pass's own hold), a stored stack that carries a COLD blocker, and a stored stack that does not
itself say the mail goes elsewhere (a later equity retraction re-derives the tier from the stored
stack and would put it back to COLD).
A second run finds nothing: the rows are WARM.

    python scripts/estate_floor_standing.py --ledger-dir DIR            # dry run
    python scripts/estate_floor_standing.py --ledger-dir DIR --docs-dir DOCS --apply
    python scripts/estate_floor_standing.py --restore UNDO.jsonl        # dry run; add --apply
"""
from __future__ import annotations

import argparse
import copy
import importlib.util
import json
import os
import sys
import time
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))

_spec = importlib.util.spec_from_file_location("score_board_streaming", REPO / "scripts" / "score_board_streaming.py")
sbs = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sbs)

from foreclosure_scraper import board_db, distress_score as D  # noqa: E402

FLOOR = "estate_absentee"
FIELDS = ("tier", "tier_floor", "estate_proof", "labels")
OWNER = "estate_floor_standing"


def standing_plan(conn, min_addresses: int = 4):
    """One light pass: (groups of row ids the scoring pass leaves out by default, id -> key,
    over-shared keys, newest verdict time on the board). The grouping is score_board_streaming.plan's."""
    left_out = sbs.excluded_sources()
    addrs, rows, newest = defaultdict(set), [], ""
    for lid, st, co, pid, key, addr, src, ver in conn.execute(
            "SELECT id, state, county, parcel_id, dedupe_key, json_extract(doc,'$.street_address'), source, "
            "json_extract(doc,'$.raw.verification') FROM listings"):
        rows.append((lid, st, co, pid, key, src in left_out))
        a = sbs._norm_addr(addr)
        if a and key:
            addrs[key].add(a)
        if ver and ver[0] == "[":
            for r in json.loads(ver):
                if isinstance(r, dict):
                    newest = max(newest, str(r.get("checked_at") or ""))
    suspicious = frozenset(k for k, v in addrs.items() if k.startswith("parcel:") and len(v) >= min_addresses)
    del addrs
    by_group, standing_groups, singles = defaultdict(list), set(), []
    for lid, st, co, pid, key, out in rows:
        g = None if key in suspicious else sbs.group_key(st, co, pid)
        if g:
            by_group[g].append(lid)
            if out:
                standing_groups.add(g)
        elif out:
            singles.append([lid])
    groups = singles + [v for g, v in by_group.items() if g in standing_groups]
    wanted = {x for g in groups for x in g}
    key_of = {r[0]: r[4] for r in rows if r[0] in wanted}
    return groups, key_of, suspicious, newest


def stored_blocker(ds: dict) -> str | None:
    """A COLD blocker the STORED stack carries, or None."""
    for k in ("stale_reason", "scope_capped", "surviving_senior_debt_risk", "unscored_category",
              "distress_excluded", "downranked_stale", "tier_withheld"):
        if ds.get(k):
            return k
    if (ds.get("sc_sold") or {}).get("status") in D.SOLD_OUT_OF_DISTRESS:
        return "sc_sold"
    return None


def decide(old, new, verification, today: date, *, not_a_lead=None):
    """(stack to write, None), (None, why the row is left alone), or (None, None) when the estate
    floor is not what would raise this row."""
    if not isinstance(old, dict) or old.get("tier") != "COLD":
        return None, None
    if not isinstance(new, dict) or new.get("tier") != "WARM" or new.get("tier_floor") != FLOOR \
            or not new.get("estate_proof"):
        return None, None
    if not_a_lead:
        return None, "row marked not a lead"
    why = sbs.held_reason(old, new, verification, today)
    if why:
        return None, why
    why = stored_blocker(old)
    if why:
        return None, f"stored stack carries a COLD blocker: {why}"
    # a stored out_of_state the new scoring no longer finds came from a street suffix read as a state
    if not (old.get("absentee") or (old.get("out_of_state") and new.get("out_of_state"))):
        return None, "stored stack does not say the mail goes elsewhere"
    out = copy.deepcopy(old)
    if out.get("out_of_state") and not new.get("out_of_state"):
        out["out_of_state"] = False
    labels = [x for x in out.get("labels") or [] if x != D.LABEL_DEATH_NOT_VERIFIED]
    out.update(tier="WARM", tier_floor=FLOOR, estate_proof=list(new["estate_proof"]),
               labels=[*labels, D.LABEL_DEATH_NOT_VERIFIED])
    # what every later re-derivation of the stored stack must also say
    eq = out.get("equity_band")
    if D._derive_tier(copy.deepcopy(out), eq in ("high", "med"), bool(out.get("equity_evidenced")) if eq else None) != "WARM":
        return None, "the stored stack would not derive to WARM"
    return out, None


def reverted(cur, old):
    """`cur` with the four fields put back as in `old`, or None when the row is no longer as this
    script left it (something else re-scored it since)."""
    if not isinstance(cur, dict) or cur.get("tier") != "WARM" or cur.get("tier_floor") != FLOOR:
        return None
    out = copy.deepcopy(cur)
    for k in FIELDS:
        if k in old:
            out[k] = old[k]
        else:
            out.pop(k, None)
    return out


def score_groups(conn, shared, groups, suspicious, today, *, verify: bool, c: Counter):
    """[(row id, listing, stored stack, newly scored stack)] for whole parcel groups, prepared as
    score_board_streaming does with --refresh-equity. A group with an unreadable row is left out."""
    recs = dict(sbs.read_batch(conn, shared, [x for g in groups for x in g]))
    lis, meta = [], []
    for g in groups:
        rows = [(x, sbs.hydrate(recs[x])) for x in g if x in recs]
        if any(li is None for _, li in rows):
            c["parcel group left out: a row could not be read as a listing"] += 1
            continue
        for lid, li in rows:
            meta.append((lid, li, copy.deepcopy(li.raw.get("distress_stack"))))
            lis.append(li)
    if verify:
        sbs.apply_verification(lis)
    sbs.restore_county_tax(lis, Counter())
    sbs.refresh_equity(lis, c)
    try:
        sbs.score_board(lis, previous_path=Path("/nonexistent/previous.json"), today=today,
                        suspicious_keys=suspicious, leave_scored_sources=())
    except sbs.ScoreBoardError as exc:
        c["parcel groups the scorer failed on (not written)"] += len(getattr(exc, "failures", []) or [1])
    return [(lid, li, old, li.raw.get("distress_stack")) for lid, li, old in meta]


def restore(path: str, docs: Path, apply: bool) -> int:
    first: dict = {}
    for line in open(path):
        u = json.loads(line)
        first.setdefault(u["id"], u)
    c: Counter = Counter()

    def plan_restore():
        conn = sbs.open_board(False)
        shared = board_db._Shared(conn)
        keys = {lid: k for i in range(0, len(first), 800)
                for lid, k in conn.execute("SELECT id, dedupe_key FROM listings WHERE id IN (%s)"
                                           % ",".join("?" * len(list(first)[i:i + 800])), list(first)[i:i + 800])}
        patches = {}
        for lid, rec in sbs.read_batch(conn, shared, list(first)):
            if keys.get(lid) != first[lid]["key"]:
                c["left alone: the key changed"] += 1
                continue
            back = reverted((rec.get("raw") or {}).get("distress_stack"), first[lid]["before"])
            if back is None:
                c["left alone: no longer as written"] += 1
                continue
            patches[lid] = {"_expect_key": first[lid]["key"], "raw": {"distress_stack": back}}
        c["left alone: row not found"] += len(first) - len(keys)
        conn.close()
        return patches

    if not apply:
        patches = plan_restore()
        print(f"rows in the undo file: {len(first):,} | would restore: {len(patches):,} | {dict(+c)}")
        print("DRY RUN: nothing written.")
        return 0
    if not board_db.routes(docs):
        print(f"REFUSED: the board database is not the one imported from {docs}; pass --docs-dir.")
        return 2
    # exclusive: an ordinary routed hold is SHARED, and another writer could change a stack
    # between the read and the whole-stack patch
    with sbs.board_lock(docs.parent, owner=f"{OWNER} restore", wait=1800, poll=10, exclusive=True):
        patches = plan_restore()
        res = sbs.patch_rows_by_id(patches, {f"{OWNER}_restore": f"{len(patches)} ids"}, docs_dir=docs) if patches else {}
    print(f"restored: {res.get('applied', 0):,} | {dict(+c)}")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--batch-rows", type=int, default=2000)
    ap.add_argument("--as-of", default="")
    ap.add_argument("--ledger-dir", default="")
    ap.add_argument("--allow-stale-ledger", action="store_true")
    ap.add_argument("--no-verification", action="store_true")
    ap.add_argument("--docs-dir", default="")
    ap.add_argument("--undo-dir", default=str(sbs.UNDO_DIR))
    ap.add_argument("--restore", default="")
    args = ap.parse_args(argv)
    if not board_db.enabled():
        print("REFUSED: this script reads the board database (BOARD_DB); it is not routed here.")
        return 2
    docs = Path(args.docs_dir).resolve() if args.docs_dir else REPO / "docs"
    if args.restore:
        return restore(args.restore, docs, args.apply)
    ledger = Path(args.ledger_dir or os.environ.get("VERIFICATION_LEDGER_DIR")
                  or REPO / "docs" / "handoff" / "verification").resolve()
    os.environ["VERIFICATION_LEDGER_DIR"] = str(ledger)
    if args.apply and not board_db.routes(docs):
        print(f"REFUSED: the board database is not the one imported from {docs}; pass --docs-dir.")
        return 2
    today = date.fromisoformat(args.as_of) if args.as_of else date.today()
    t0 = time.time()
    conn = sbs.open_board(False)
    groups, key_of, suspicious, board_at = standing_plan(conn)
    if not args.no_verification:
        n_led, led_at = sbs.ledger_newest(ledger)
        print(f"verification ledger: {ledger} | {n_led:,} records | newest verdict {led_at or 'none'} "
              f"| newest verdict on the board {board_at or 'none'}")
        if sbs.ledger_is_stale(led_at, board_at) and not args.allow_stale_ledger:
            print("REFUSED: this ledger is behind the newest verdict on the board (--ledger-dir, or "
                  "--allow-stale-ledger).")
            return 2
    total = sum(len(g) for g in groups)
    print(f"standing: {total:,} rows in {len(groups):,} parcel groups; plan {time.time() - t0:.0f}s")

    shared = board_db._Shared(conn)
    c: Counter = Counter()
    stored: Counter = Counter()
    by_county: Counter = Counter()
    proofs: Counter = Counter()
    groups_hit, written = set(), 0
    undo = Path(args.undo_dir) / f"{OWNER}_{time.strftime('%Y%m%dT%H%M%S')}.jsonl"

    def batches():
        batch, n = [], 0
        for g in groups:
            batch.append(g)
            n += len(g)
            if n >= args.batch_rows:
                yield batch
                batch, n = [], 0
        if batch:
            yield batch

    def one(batch):
        """Read, score and (with --apply) write one batch; with --apply the caller holds the lock."""
        nonlocal written
        group_of = {x: g[0] for g in batch for x in g}
        patches, lines = {}, []
        for lid, li, old, new in score_groups(conn, shared, batch, suspicious, today,
                                              verify=not args.no_verification, c=c):
            stored[(old or {}).get("tier") or "none"] += 1
            stack, why = decide(old, new, li.raw.get("verification"), today,
                                not_a_lead=li.raw.get("not_a_lead_reason"))
            if why:
                c[f"left alone: {why}"] += 1
            elif stack is None and (old or {}).get("tier") == "COLD" and (new or {}).get("tier") in ("WARM", "HOT"):
                c[f"left alone: a re-score would say {new['tier']} by another rule, not by the estate floor"] += 1
            if stack is None:
                continue
            if key_of.get(lid) is None:
                c["left alone: no key"] += 1
                continue
            by_county[(str(li.state or "?").upper(), str(li.county or "?").replace(" County", ""))] += 1
            proofs["+".join(stack["estate_proof"])] += 1
            groups_hit.add(group_of[lid])
            patches[lid] = {"_expect_key": key_of[lid], "raw": {"distress_stack": stack}}
            lines.append({"id": lid, "key": key_of[lid], "before": {k: old[k] for k in FIELDS if k in old}})
        if args.apply and patches:
            undo.parent.mkdir(parents=True, exist_ok=True)
            with open(undo, "a") as fh:
                fh.writelines(json.dumps(u) + "\n" for u in lines)
                fh.flush()
                os.fsync(fh.fileno())
            res = sbs.patch_rows_by_id(patches, {OWNER: f"{len(patches)} ids"}, docs_dir=docs)
            written += int(res.get("applied") or 0)
            c["stale or missing id, not written"] += int(res.get("stale") or 0) + int(res.get("not_found") or 0)

    for batch in batches():
        if not args.apply:
            one(batch)
            continue
        try:
            # read, score and write under one EXCLUSIVE hold, so no other writer changes a stack in
            # between (an ordinary routed hold is shared and would let one in)
            with sbs.board_lock(docs.parent, owner=OWNER, wait=1800, poll=10, exclusive=True):
                one(batch)
        except sbs.BoardLockBusy as exc:
            print(f"{exc}: stopped, nothing more written.")
            return 1

    print(f"as of {today}. {'APPLIED' if args.apply else 'DRY RUN: nothing written'}.")
    print("stored tier of the standing rows: " + ", ".join(f"{k} {v:,}" for k, v in stored.most_common()))
    for k in sorted(c):
        if c[k]:
            print(f"  {k}: {c[k]:,}")
    print(f"COLD -> WARM by the estate floor: {sum(by_county.values()):,} rows in {len(groups_hit):,} parcel groups")
    print("  by proof: " + ", ".join(f"{k} {v:,}" for k, v in proofs.most_common()))
    for state in sorted({s for s, _ in by_county}):
        counties = sorted(((co, n) for (s, co), n in by_county.items() if s == state), key=lambda x: (-x[1], x[0]))
        print(f"  {state}: {sum(n for _, n in counties):,} rows in {len(counties)} counties: "
              + ", ".join(f"{co} {n:,}" for co, n in counties))
    print(f"time {time.time() - t0:.0f}s; peak memory {sbs.rss_mb():,.0f} MB")
    if args.apply:
        print(f"rows written: {written:,}" + (f"; undo file: {undo}" if written else ""))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
