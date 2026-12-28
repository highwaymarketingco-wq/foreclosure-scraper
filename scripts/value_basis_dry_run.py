#!/usr/bin/env python3
"""Dry run of the value-basis rule (owner decision 2026-12-27, value_basis.py): the foreclosure
lane ranks on ARV, the distressed lane on as-is value only.

Reads board.db read-only in batches of parcels; writes nothing to the board (there is no --apply).
Every parcel with an equity block or an as-is value is run through the production path twice, with
the same stored facts and date: enrich_equity, then score_board.

  old  the `--base` revision's enrich_equity and scorer (default HEAD)
  new  this tree's

so every difference is this change, not drift since the board was last built. Stored calc blocks
are used as they are. The grade letter is compared separately, on a throwaway copy, with each
side's calc.compute + grade (main.py's regrade). The new rows are also scored through the
streaming rescore's light projection and compared with the full scorer. Parcels the production
scorer leaves standing (heir estate) are scored here too, the worst case. price_cut is off on both
sides (no prior snapshot). enrich_board_qa (cross-row retractions) is not run.

Writes data/value_basis_dryrun_<today>.tsv (git-ignored): every row whose re-scored or stored
band or tier differs, for an undo. Also reports what dropping county-contradicted comps would
change; it changes no comp.

    python scripts/value_basis_dry_run.py [--db board.db] [--today YYYY-MM-DD] [--base HEAD]

--stored is the other comparison: the whole branch against the tiers stored on the board, row for
row as `score_board_streaming.py --by-id --refresh-equity` would write them (see stored_report).
"""
from __future__ import annotations

import argparse
import importlib
import io
import json
import logging
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
from collections import Counter, defaultdict
from datetime import date, datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import structlog

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))

from foreclosure_scraper import distress_score as new_ds  # noqa: E402
from foreclosure_scraper.board_dedupe_stream import _light_listing_for_scoring  # noqa: E402
from foreclosure_scraper.dedupe import _norm_addr  # noqa: E402
from foreclosure_scraper.enrichment_comps import _median_ppsf  # noqa: E402
from foreclosure_scraper.enrichment_equity import debt_is_tax_balance, enrich_equity  # noqa: E402
from foreclosure_scraper.models import Listing  # noqa: E402
from foreclosure_scraper.valuation import calc as new_calc, grading as new_grading  # noqa: E402

LANES = ("foreclosure", "both", "distressed")
NOWHERE = Path("/nonexistent/listings.json")


def load_base(rev: str, into: str, pkg: str = "fs_base"):
    """The equity engine, scorer, grader and model of `rev`, importable beside this tree's as package `pkg`."""
    tar = subprocess.run(["git", "-C", str(REPO), "archive", rev, "src/foreclosure_scraper"],
                         check=True, capture_output=True).stdout
    with tarfile.open(fileobj=io.BytesIO(tar)) as t:
        t.extractall(into, filter="data")
    (Path(into) / "src" / "foreclosure_scraper").rename(Path(into) / "src" / pkg)
    sys.path.insert(0, str(Path(into) / "src"))
    # calc reads data/ relative to its own file (county ARV calibration): same tables on both sides
    if not (Path(into) / "data").exists():
        (Path(into) / "data").symlink_to(REPO / "data")
    mod = importlib.import_module
    return SimpleNamespace(ds=mod(f"{pkg}.distress_score"), Listing=mod(f"{pkg}.models").Listing,
                           equity=mod(f"{pkg}.enrichment_equity").enrich_equity,
                           calc=mod(f"{pkg}.valuation.calc"), grading=mod(f"{pkg}.valuation.grading"))


def letter(calc, grading, li) -> str:
    """The grade letter main.py's regrade would give, on a copy (grade mutates the row)."""
    row = li.model_copy(deep=True)
    try:
        return grading.grade(row, calc.compute(row)).overall or "unrated"
    except Exception:  # noqa: BLE001 - reported as its own bucket
        return "error"


def equity_shape(li) -> str:
    eq = li.raw.get("equity")
    if not isinstance(eq, dict):
        return "none"
    arv = "arv" if eq.get("value") is not None else "no-arv"
    return arv + ("+as-is" if eq.get("pct_as_is") is not None else "")


def comps_without_refuted(raw: dict, now: datetime):
    """(comps, kept) when an unexpired county verdict contradicts at least one comp of this row."""
    comps = raw.get("comps")
    if not isinstance(comps, list) or not comps:
        return None
    for rec in raw.get("verification") or []:
        if not isinstance(rec, dict) or rec.get("signal") != "comps" or rec.get("verdict") != "refuted":
            continue
        if str(rec.get("expires_at") or "9999") < now.strftime("%Y-%m-%dT%H:%M:%SZ"):
            continue
        bad = {(_norm_addr(e.get("address")), e.get("board_price"), str(e.get("claimed_sold_date"))[:10])
               for e in (rec.get("evidence") or {}).get("comps") or []
               if e.get("status") in ("mismatch", "not_found")}
        kept = [c for c in comps if (_norm_addr(c.get("address")), c.get("sold_price"),
                                     str(c.get("sold_date"))[:10]) not in bad]
        if len(kept) < len(comps):
            return comps, kept
    return None


def connect(path: str) -> sqlite3.Connection:
    db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        db.execute("select 1 from listings limit 1")
    except sqlite3.OperationalError:
        if Path(path + "-wal").exists():
            raise
        db = sqlite3.connect(f"file:{path}?mode=ro&immutable=1", uri=True)
    return db


def score(module, rows: list, suspicious: frozenset, today: date, failed: Counter, tag: str) -> None:
    try:
        module.score_board(rows, previous_path=NOWHERE, today=today, suspicious_keys=suspicious,
                           leave_scored_sources=frozenset())
    except module.ScoreBoardError as exc:
        failed[tag] += exc.failed


def evidence_of(li, ds: dict) -> tuple:
    """What a new HOT row rests on: its own row facts and the parcel's counted stack."""
    eq = li.raw.get("equity") or {}
    own = ds.get("value_basis") != "arv" and "payoff_estimate_as_is" in eq
    src = eq.get("payoff_source_as_is" if own else "payoff_source")
    pay = eq.get("payoff_estimate_as_is" if own else "payoff_estimate")
    size = ("none" if pay is None else "<2k" if pay < 2000 else "2k-10k" if pay < 10000
            else "10k-50k" if pay < 50000 else "50k+")
    return (str(src), size, "evidenced" if ds.get("equity_evidenced") else "not-evidenced",
            str(getattr(li.listing_type, "value", li.listing_type)), str(li.source),
            "+".join(ds.get("categories") or []), ds.get("tier_floor") or "-")


# ---- the whole branch against the tiers STORED on the board (--stored) -------------------------

TIERS = ("HOT", "WARM", "COLD", "none")
#: steps from the stored tier to this branch's, each adding one thing; a moved row's reason is the
#: last step that changed its tier (the split depends on this order)
STEPS = ("stale stored score (main's code, re-run today)", "value basis", "other fixes on this branch",
         "unknown unpaid years", "vacant lot alone")


class _Everything:
    """Stands in for KEEP_SCORE_SOURCES to switch off the vacant-lot rule (it exempts those)."""

    def __contains__(self, _item) -> bool:
        return True


def stored_report(args) -> int:
    """Every row, scored as scripts/score_board_streaming.py --refresh-equity would write it
    (verdicts, county tax check, equity, scorer, pipeline HOT downrank, holds, heir-estate parcels
    left standing), compared with the stored tier. Reads the board read-only; writes only data/."""
    import os
    sys.path.insert(0, str(REPO / "scripts"))
    import score_board_streaming as sbs
    from foreclosure_scraper import board_db
    from foreclosure_scraper.config import in_scope

    os.environ["BOARD_DB"] = str(Path(args.db).resolve())
    os.environ["VERIFICATION_LEDGER_DIR"] = str(Path(args.ledger_dir).resolve())
    tmp = tempfile.TemporaryDirectory()
    main_code = load_base(args.base, tmp.name + "/main", "fs_base")
    basis_code = load_base(args.basis_rev, tmp.name + "/basis", "fs_basis")
    conn = connect(args.db)
    shared = board_db._Shared(conn)
    n_led, led_at = sbs.ledger_newest(Path(args.ledger_dir))
    board_at = sbs.board_newest_verdict(conn)
    print(f"ledger: {args.ledger_dir} records={n_led} newest={led_at} board newest={board_at} "
          f"stale={sbs.ledger_is_stale(led_at, board_at)}")

    stored, county, key_by = {}, {}, {}
    for lid, st, co, key, tier in conn.execute(
            "select id, state, county, dedupe_key, json_extract(doc,'$.raw.distress_stack.tier') from listings"):
        stored[lid] = tier or "none"
        county[lid] = (st, co)
        key_by[lid] = key
    groups, key_of, _per_key, suspicious = sbs.plan(conn, exclude_sources=sbs.excluded_sources())
    if args.sample_groups:
        import random
        groups = random.Random(1).sample(groups, args.sample_groups)
    scored_ids = {x for g in groups for x in g}
    print(f"rows={len(stored)} scored={len(scored_ids)} left standing (heir-estate parcels)={len(stored) - len(scored_ids)}")

    def batches(gs):
        ids, gid_of = [], {}
        for i, g in enumerate(gs):
            ids += g
            gid_of.update({x: i for x in g})
            if len(ids) >= args.batch:
                yield ids, gid_of
                ids, gid_of = [], {}
        if ids:
            yield ids, gid_of

    def prepare(ids):
        """(rows, id -> row id, records, stored blocks) with verdicts and county tax applied."""
        recs = dict(sbs.read_batch(conn, shared, ids))
        lis, lid_of, old = [], {}, {}
        for lid, rec in recs.items():
            raw0 = rec.get("raw") or {}
            old[lid] = json.dumps({"distress_stack": raw0.get("distress_stack"), "equity": raw0.get("equity")},
                                  default=str)
            li = sbs.hydrate(rec)
            if li is None:
                continue
            lis.append(li)
            lid_of[id(li)] = lid
        sbs.apply_verification(lis)
        sbs.restore_county_tax(lis, Counter())
        return lis, lid_of, recs, old

    def run(lis, lid_of, gid_of, old, ds_mod, equity, failed):
        """{row id: (final tier, stack, held reason)} for one code version on prepared rows."""
        for li in lis:
            try:
                equity([li])
            except Exception:  # noqa: BLE001 - counted; the stored block stays
                failed["equity"] += 1
        try:
            ds_mod.score_board(lis, previous_path=NOWHERE, today=args.today, suspicious_keys=suspicious,
                               leave_scored_sources=())
        except ds_mod.ScoreBoardError as exc:
            failed["groups"] += exc.failed
        for li in lis:
            ds = li.raw.get("distress_stack")
            if isinstance(ds, dict) and ds.get("tier") == "HOT":
                found = sbs._stale_reason(li, li.raw, args.today)
                if found:
                    li.raw["distress_stack"] = {**ds, "tier": "WARM", "downranked_reason": found[0]}
        block = {}
        for li in lis:
            why = sbs.hot_block_reasons(li, li.raw.get("distress_stack"), args.today)
            if why:
                block.setdefault(gid_of[lid_of[id(li)]], why[0])
        out = {}
        for li in lis:
            lid = lid_of[id(li)]
            was = json.loads(old[lid])["distress_stack"]
            ds = li.raw.get("distress_stack")
            ot = stored[lid]
            why = None
            if ds is not None:
                why = sbs.held_reason(was, ds, li.raw.get("verification"), args.today)
                if not why and ds.get("tier") == "HOT" and ot != "HOT" and gid_of[lid] in block:
                    why = sbs.HOT_HOLD + block[gid_of[lid]]
            out[lid] = (ot if (ds is None or why) else ds.get("tier") or "none", ds or {}, why)
        return out

    final = dict(stored)
    lane, detail, held, failed = {}, {}, Counter(), Counter()
    today_s = args.today.isoformat()
    done = 0
    for ids, gid_of in batches(groups):
        lis, lid_of, _recs, old = prepare(ids)
        meta = {lid_of[id(li)]: (str(li.source), str(getattr(li.listing_type, "value", li.listing_type))) for li in lis}
        res = run(lis, lid_of, gid_of, old, new_ds, enrich_equity, failed)
        eqs = {lid_of[id(li)]: li.raw.get("equity") or {} for li in lis}
        for lid, (t, ds, why) in res.items():
            final[lid] = t
            lane[lid] = {"arv": "foreclosure", "both": "both"}.get(ds.get("value_basis"), "distressed")
            if why:
                held[why] += 1
            if t != stored[lid] or "HOT" in (t, stored[lid]):
                detail[lid] = {"src": meta[lid][0], "type": meta[lid][1], "ds": ds, "held": why,
                               "payoff": (eqs[lid].get("payoff_source_as_is") if ds.get("value_basis") != "arv"
                                          else eqs[lid].get("payoff_source")), "old": old[lid]}
        done += len(ids)
        if done % 100000 < len(ids):
            print(f"  scored {done}", file=sys.stderr, flush=True)

    # second pass: only the parcels with a moved or HOT row, once per step
    chain = defaultdict(list)
    hot_or_moved = set(detail)
    sel = [g for g in groups if not hot_or_moved.isdisjoint(g)]
    real_keep = new_ds.KEEP_SCORE_SOURCES
    for ids, gid_of in batches(sel):
        steps = []
        for name in ("main", "basis", "fixes", "unknown"):
            lis, lid_of, _recs, old = prepare(ids)
            if name in ("main", "basis"):
                code = main_code if name == "main" else basis_code
                rows, ids_of = [], {}
                for li in lis:
                    other = code.Listing.model_validate(
                        {k: v for k, v in li.model_dump(mode="json").items() if k != "raw"})
                    other.raw = li.raw
                    rows.append(other)
                    ids_of[id(other)] = lid_of[id(li)]
                steps.append(run(rows, ids_of, gid_of, old, code.ds, code.equity, Counter()))
            else:
                new_ds.KEEP_SCORE_SOURCES = _Everything()
                os.environ["TAX_UNKNOWN_YEARS_HOLD"] = "0" if name == "fixes" else "1"
                try:
                    steps.append(run(lis, lid_of, gid_of, old, new_ds, enrich_equity, Counter()))
                finally:
                    new_ds.KEEP_SCORE_SOURCES = real_keep
                    os.environ.pop("TAX_UNKNOWN_YEARS_HOLD", None)
        for lid in ids:
            if lid in hot_or_moved:
                chain[lid] = [stored[lid]] + [s[lid][0] if lid in s else stored[lid] for s in steps] + [final[lid]]

    def reason(lid):
        c = chain[lid]
        hits = [STEPS[i - 1] for i in range(1, len(c)) if c[i] != c[i - 1]]
        return hits[-1] if hits and c[-1] != c[0] else ("held: " + detail[lid]["held"] if detail[lid]["held"] else "no change")

    data = REPO / "data"
    data.mkdir(exist_ok=True)
    moves_path = data / f"stored_dryrun_{today_s}.tsv"
    undo_path = data / f"stored_dryrun_{today_s}_undo.jsonl"
    with moves_path.open("w") as mf, undo_path.open("w") as uf:
        mf.write("id\tdedupe_key\tstate\tcounty\tlane\tin18\tstored\tafter\treason\tchain\n")
        for lid in sorted(hot_or_moved):
            if final[lid] == stored[lid] and stored[lid] != "HOT":
                continue
            st, co = county[lid]
            mf.write("\t".join(str(x) for x in (lid, key_by[lid], st, co, lane.get(lid, "distressed"),
                     int(bool(in_scope(co, st))), stored[lid], final[lid], reason(lid), ">".join(chain[lid]))) + "\n")
            if final[lid] != stored[lid]:
                uf.write(json.dumps({"id": lid, "key": key_by[lid], "raw": json.loads(detail[lid]["old"])}) + "\n")

    def count(title, pred):
        now, after = Counter(), Counter()
        for lid in stored:
            if pred(lid):
                now[stored[lid]] += 1
                after[final[lid]] += 1
        print(f"  {title:34s} " + "  ".join(f"{t} {now[t]}->{after[t]}" for t in TIERS))

    in18 = {lid: bool(in_scope(co, st)) for lid, (st, co) in county.items()}
    print("\nROWS, stored tier now -> after (lane = this branch's lane; heir-estate and unread rows count as distressed)")
    count("all rows", lambda i: True)
    for ln in LANES:
        count(f"lane {ln}", lambda i, ln=ln: lane.get(i, "distressed") == ln)
    count("18 foreclosure counties", lambda i: in18[i])
    for ln in LANES:
        count(f"18 counties, lane {ln}", lambda i, ln=ln: in18[i] and lane.get(i, "distressed") == ln)
    count("outside the 18", lambda i: not in18[i])
    mv, mv18 = Counter(), Counter()
    for lid in hot_or_moved:
        if final[lid] != stored[lid]:
            mv[(reason(lid), stored[lid], final[lid])] += 1
            if in18[lid]:
                mv18[(reason(lid), stored[lid], final[lid])] += 1
    for title, c in (("MOVES by reason", mv), ("MOVES by reason, 18 counties", mv18)):
        print(f"\n{title} (rows, reason, from, to); total {sum(c.values())}")
        for k, v in sorted(c.items(), key=lambda x: (x[0][0], -x[1])):
            print("  ", v, " | ".join(k))
    print("\nheld (stored score kept):", dict(held), " failures:", dict(failed))

    was_hot = sorted(i for i in stored if stored[i] == "HOT")
    fate = defaultdict(list)
    for i in was_hot:
        if i not in detail:
            fate[(stored[i], "left standing: heir-estate parcel or not read")].append(i)
        else:
            fate[(final[i], reason(i) if final[i] != "HOT" else "stays")].append(i)
    print(f"\nCURRENT HOT ROWS ({len(was_hot)})")
    for (t, why), ids in sorted(fate.items()):
        print(f"  -> {t} [{why}] {len(ids)}: {ids}")

    new_hot = sorted(i for i in detail if final[i] == "HOT" and stored[i] != "HOT")
    print(f"\nNEW HOT ROWS ({len(new_hot)})")
    for i in new_hot:
        d, ds = detail[i], detail[i]["ds"]
        print(f"  {i} {county[i][1]} {county[i][0]} {lane[i]} was {stored[i]} | {d['src']} {d['type']} | signals "
              f"{ds.get('signals')} stack {ds.get('stack')} score {ds.get('score')} band {ds.get('equity_band')} "
              f"evidenced {ds.get('equity_evidenced')} payoff {d['payoff']} floor {ds.get('tier_floor')} | {reason(i)}")
    print(f"\nmoves file {moves_path}\nundo list  {undo_path}")
    tmp.cleanup()
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--db", default=str(REPO / "board.db"))
    ap.add_argument("--today", type=date.fromisoformat, default=date.today())
    ap.add_argument("--base", default="HEAD", help="git revision of the old scorer")
    ap.add_argument("--batch", type=int, default=3000, help="rows per scoring batch")
    ap.add_argument("--stored", action="store_true", help="compare the whole branch with the stored tiers")
    ap.add_argument("--sample-groups", type=int, default=0, help="--stored: a random sample, to try it out")
    ap.add_argument("--basis-rev", default="395d01b99", help="--stored: the revision with the value basis only")
    ap.add_argument("--ledger-dir", default=str(REPO / "docs" / "handoff" / "verification"))
    args = ap.parse_args()
    structlog.configure(wrapper_class=structlog.make_filtering_bound_logger(logging.CRITICAL))
    if args.stored:
        if args.base == "HEAD":
            args.base = "main"
        return stored_report(args)
    now = datetime.now(timezone.utc)
    db = connect(args.db)

    tmp = tempfile.TemporaryDirectory()
    base = load_base(args.base, tmp.name)

    addresses = defaultdict(set)
    for key, street in db.execute(
            "select dedupe_key, json_extract(doc,'$.street_address') from listings "
            "where dedupe_key like 'parcel:%'"):
        a = _norm_addr(street)
        if a:
            addresses[key].add(a)
    suspicious = frozenset(k for k, v in addresses.items() if len(v) >= 4)
    addresses.clear()

    # every row's group key on disk; a parcel is affected when any of its rows has an equity block
    work = sqlite3.connect(f"{tmp.name}/w.db")
    work.execute("create table r (gk text, id int, eq int)")
    n_rows = 0
    for rid, key, state, county, pid, has_eq in db.execute(
            "select id, dedupe_key, state, county, parcel_id, instr(doc, '\"equity\"') > 0 or instr(doc, '\"as_is_value\"') > 0 "
            "from listings"):
        n_rows += 1
        k = new_ds._parcel_key(SimpleNamespace(state=state, county=county, parcel_id=pid,
                                               dedupe_key=lambda k=key: k), suspicious)
        work.execute("insert into r values (?,?,?)",
                     (f"id:{rid}" if k.startswith("id:") else k, rid, has_eq))
    work.execute("create index ix on r(gk)")
    work.commit()

    out = REPO / "data" / f"value_basis_dryrun_{args.today.isoformat()}.tsv"
    out.parent.mkdir(exist_ok=True)
    f = out.open("w")
    f.write("id\tdedupe_key\tstate\tcounty\tlane\tstored_band\tstored_tier\told_band\tnew_band\t"
            "old_tier\tnew_tier\tfc_band\told_letter\tnew_letter\n")

    totals, comps, failed = Counter(), Counter(), Counter()
    band_moves, tier_moves, tiers_old, tiers_new = Counter(), Counter(), Counter(), Counter()
    new_hot, lost_hot, new_warm = Counter(), Counter(), Counter()
    mismatch, letter_moves, block_moves, letters_n = Counter(), Counter(), Counter(), Counter()

    def run(ids: list) -> None:
        marks = ",".join("?" * len(ids))
        recs = db.execute(f"select id, dedupe_key, county, state, doc from listings where id in ({marks}) "
                          "order by id", ids).fetchall()
        old_rows, new_rows, light_rows, meta = [], [], [], []
        for rid, key, county, state, doc in recs:
            try:
                new = Listing.model_validate_json(doc)
                old = base.Listing.model_validate_json(doc)
            except Exception:  # noqa: BLE001 - counted, not scored
                totals["unreadable"] += 1
                continue
            stored = new.raw.get("distress_stack") or {}
            cw = comps_without_refuted(new.raw, now)
            try:
                base.equity([old])
                enrich_equity([new])
            except Exception:  # noqa: BLE001 - counted, not scored
                totals["equity_failed"] += 1
                continue
            grades = (letter(base.calc, base.grading, old), letter(new_calc, new_grading, new))
            rec = json.loads(doc)
            rec["raw"] = new.raw
            light = _light_listing_for_scoring(rec)
            old_rows.append(old)
            new_rows.append(new)
            light_rows.append(light)
            meta.append((rid, key, county, state, {x: stored.get(x) for x in ("equity_band", "tier")}, cw, grades))
        score(base.ds, old_rows, suspicious, args.today, failed, "old")
        score(new_ds, new_rows, suspicious, args.today, failed, "new")
        score(new_ds, light_rows, suspicious, args.today, failed, "light")
        for old, new, light, (rid, key, county, state, stored, cw, (ga, gb)) in zip(old_rows, new_rows, light_rows, meta):
            a, b = old.raw.get("distress_stack"), new.raw.get("distress_stack")
            c = light.raw.get("distress_stack")
            if b != c:
                for x in set(b or {}) | set(c or {}):
                    if (b or {}).get(x) != (c or {}).get(x):
                        mismatch[x] += 1
                mismatch["rows"] += 1
                print("  full/streaming differ:", rid, county, state, {x: ((b or {}).get(x), (c or {}).get(x))
                      for x in set(b or {}) | set(c or {}) if (b or {}).get(x) != (c or {}).get(x)})
            if not a or not b:
                continue
            lane = {"arv": "foreclosure", "both": "both"}.get(b.get("value_basis"), "distressed")
            totals[lane] += 1
            letters_n[(lane, "old_unrated")] += ga == "unrated"
            letters_n[(lane, "new_unrated")] += gb == "unrated"
            if ga != gb:
                letter_moves[(lane, ga, gb)] += 1
            if equity_shape(old) != equity_shape(new):
                block_moves[(lane, equity_shape(old), equity_shape(new))] += 1
            tiers_old[(lane, a["tier"])] += 1
            tiers_new[(lane, b["tier"])] += 1
            if cw:
                was, kept = cw
                comps[(lane, "rows")] += 1
                comps[(lane, "left_0" if not kept else "left_1" if len(kept) == 1 else "left_2plus")] += 1
                before, after = _median_ppsf(was), _median_ppsf(kept)
                if before != after:
                    comps[(lane, "median_ppsf_changes" if after else "median_ppsf_gone")] += 1
            bm = a.get("equity_band") != b.get("equity_band")
            tm = a["tier"] != b["tier"]
            if bm:
                band_moves[(lane, a.get("equity_band") or "none", b.get("equity_band") or "none")] += 1
            if tm:
                tier_moves[(lane, a["tier"], b["tier"])] += 1
                if b["tier"] == "HOT":
                    new_hot[(lane, *evidence_of(new, b))] += 1
                    totals["new_hot_on_tax_balance_evidence"] += bool(
                        b.get("equity_evidenced")
                        and debt_is_tax_balance(new, (new.raw.get("equity") or {}).get("payoff_source_as_is")))
                if a["tier"] == "HOT":
                    lost_hot[(lane, b["tier"], *evidence_of(new, b))] += 1
                if a["tier"] == "COLD" and b["tier"] == "WARM":
                    new_warm[(lane, *evidence_of(new, b)[:3], str(b.get("equity_band")))] += 1
            if str(new.source) in new_ds.KEEP_SCORE_SOURCES:
                totals["heir_rows"] += 1
                totals["heir_hot_old"] += a["tier"] == "HOT"
                totals["heir_hot_new"] += b["tier"] == "HOT"
                totals["heir_tier_changes"] += tm
            sb = stored.get("equity_band") != b.get("equity_band")
            st = stored.get("tier") != b["tier"]
            totals["stored_tier_differs"] += st
            if bm or tm or sb or st or ga != gb:
                f.write("\t".join(str(x or "") for x in (
                    rid, key, state, county, lane, stored.get("equity_band"), stored.get("tier"),
                    a.get("equity_band"), b.get("equity_band"), a["tier"], b["tier"],
                    b.get("equity_band_fc"), ga, gb)) + "\n")

    batch: list = []
    group, cur, hit = [], None, False
    for gk, rid, has_eq in work.execute("select gk, id, eq from r order by gk, id"):
        if gk != cur and group:
            if hit:
                batch += group
                totals["parcels"] += 1
                if len(batch) >= args.batch:
                    run(batch)
                    batch = []
            group, hit = [], False
        cur = gk
        group.append(rid)
        hit = hit or bool(has_eq)
    if group and hit:
        batch += group
        totals["parcels"] += 1
    if batch:
        run(batch)
    f.close()

    def table(title: str, c: Counter) -> None:
        print(title)
        for k, v in sorted(c.items(), key=lambda x: (-x[1], str(x[0]))):
            print("  ", v, *k)

    print(f"DRY RUN today={args.today} base={args.base} board rows={n_rows} "
          f"affected parcels={totals['parcels']} unreadable={totals['unreadable']} undo list={out}")
    print("scored rows by lane:", {k: totals[k] for k in LANES})
    print("group failures:", dict(failed))
    print("full scorer vs streaming projection, differing rows by field:", dict(mismatch) or "none")
    print("tiers old:", {l: {t: tiers_old[(l, t)] for t in ("HOT", "WARM", "COLD")} for l in LANES})
    print("tiers new:", {l: {t: tiers_new[(l, t)] for t in ("HOT", "WARM", "COLD")} for l in LANES})
    print("equity failures:", totals["equity_failed"])
    print("grade letters unrated, by lane:", {k: v for k, v in sorted(letters_n.items())})
    table("grade letter moves (count, lane, old, new):", letter_moves)
    table("equity block moves after enrich_equity (count, lane, old, new):", block_moves)
    table("band moves (count, lane, old, new):", band_moves)
    table("tier moves (count, lane, old, new):", tier_moves)
    print(f"NEW HOT rows: {sum(new_hot.values())}; of them evidenced only by a tax balance: "
          f"{totals['new_hot_on_tax_balance_evidence']}")
    table("new HOT (count, lane, payoff source, payoff size, evidenced, type, source, categories, floor):",
          new_hot)
    table("rows leaving HOT (count, lane, new tier, payoff source, size, evidenced, type, source, "
          "categories, floor):", lost_hot)
    table("COLD to WARM (count, lane, payoff source, payoff size, evidenced, band):", new_warm)
    print("heir-estate rows (production leaves them standing):",
          {k: totals[k] for k in ("heir_rows", "heir_hot_old", "heir_hot_new", "heir_tier_changes")})
    print("rows whose tier on the board today differs from the new re-score (includes drift):",
          totals["stored_tier_differs"])
    print("comps a county verdict contradicts, if they were excluded (nothing is changed), by lane:")
    for lane in LANES:
        print("  ", lane, {k: v for (l, k), v in sorted(comps.items()) if l == lane})
    tmp.cleanup()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
