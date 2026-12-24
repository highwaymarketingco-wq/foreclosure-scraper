#!/usr/bin/env python3
"""Take back county tax checks that two defects attached to the wrong rows (found 2026-12-24).

  rowan      verifier tax_lien_rowan v1 cached the bill page by result position, so later parcels
             of a run got the first parcel's bills. A Rowan row whose check carries the same
             per-year figures as a check on ANOTHER parcel is cleared (one row per set was right,
             and it cannot be told which; the fixed verifier asks them all again).
  shared_key verifier tax_lien_ptscloud: parcel-less roll rows shared one ledger key, so one
             parcel's answer was stamped on many rows. A parcel-less row whose check names a tax
             parcel that is none of the row's own numbers is cleared.

BOARD (default): by row id, undo first. The tax_lien record leaves raw['verification'], the
county-check note goes, a balance the check wrote (basis county_site_verified) goes with what was
derived from it, and the row's own roll balance is read back by enrichment_tax_owed. A row a
wrong "paid" answer emptied gets its own roll balance back the same way. raw['tax_check_cleared']
says what was taken and why. No score is written.

LEDGER (--ledger): the affected entries' `latest` moves to `superseded` (kept, not deleted) with a
`recheck` note, the way ledger case-migration already does. Run it on each machine's own ledger.

  scripts/clear_wrong_tax_checks.py [--ids-out F] [--ids F] [--apply]
  scripts/clear_wrong_tax_checks.py --ledger [--apply]
  scripts/clear_wrong_tax_checks.py --undo UNDO.jsonl [--apply]
"""
from __future__ import annotations

import argparse
import copy
import json
import sqlite3
import sys
from collections import Counter, defaultdict
from datetime import date, datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))

from foreclosure_scraper import board_db  # noqa: E402
from foreclosure_scraper.board_db import DELETE_RAW_FIELD  # noqa: E402

NOTE = "tax_check_cleared"
DECISIVE = ("confirmed", "stale", "refuted")
ROWAN, PTS = "tax_lien_rowan", "tax_lien_ptscloud"
ADVERTISED = "owner_and_advertised_amount"
#: a cloud-roll answer about one parcel filed under more row: keys than this is one answer handed
#: to many roll lines (2026-11-14, checker v4: 5,164 keys in seven counties hold one Guilford parcel)
MANY_ROWS = 20
WHY = {"many_rows": "one parcel's answer was filed under many roll lines' keys",
       "rowan": "the Rowan checker gave this parcel another parcel's bill page (cache defect, fixed in v2)",
       "shared_key": "the check was of another row's parcel (parcel-less rows shared one ledger key)"}
#: keys the board patch may touch; everything else on the row is left exactly as it is
TOUCHED = ("verification", "tax_county_check", "tax_owed", "tax_aging_surfaced", "tax_aging_high",
           "tax_big_old", "tax_not_yet_late", "two_year_delinquent", "amount_owed", NOTE)


def num(v) -> str:
    return "".join(ch for ch in str(v or "") if ch.isalnum()).upper()


def tax_record(raw: dict):
    for r in raw.get("verification") or []:
        if isinstance(r, dict) and r.get("signal") == "tax_lien":
            return r
    return None


def figures(rec: dict) -> str:
    ev = rec.get("evidence") if isinstance(rec.get("evidence"), dict) else {}
    return json.dumps([ev.get("delinquent_by_year"), ev.get("not_yet_delinquent_due"), ev.get("latest_levy_year"),
                       ev.get("bills_checked")], sort_keys=True, default=str)


def own_numbers(row: dict) -> set[str]:
    """Every number that is this row's own: the board parcel and the roll numbers on its blocks."""
    out = {num(row.get("parcel_id"))}
    raw = row.get("raw") or {}
    for name, blk in raw.items():
        if isinstance(blk, dict) and name not in ("tax_owed", "verification", "tax_county_check", NOTE):
            for f in ("parcel_raw", "parcel", "account", "account_number", "reid", "roll_parcel_in_description", "roll_parcel"):
                out.add(num(blk.get(f)))
    return out - {""}


def shared_key_victim(row: dict, rec: dict) -> bool:
    """A parcel-less row whose ptscloud check names a tax parcel that is not one of its numbers.
    A check that followed the row's address, or found the parcel by this row's owner and exact
    advertised amount with the owner agreeing, is the row's own."""
    if rec.get("verifier") != PTS or rec.get("verdict") not in DECISIVE or num(row.get("parcel_id")):
        return False
    ev = rec.get("evidence") if isinstance(rec.get("evidence"), dict) else {}
    tp = num(ev.get("tax_parcel"))
    if not tp or tp in own_numbers(row):
        return False
    if ev.get("tax_parcel_from") == "address_search" and ev.get("address_relation") == "match":
        return False
    if ev.get("tax_parcel_from") == ADVERTISED:
        return False            # found by owner and advertised amount, not by a number: see plan_board
    return True


def cleared_raw(row: dict, rec: dict, why: str, today: date) -> dict:
    """The row's raw after the check is taken back (a copy)."""
    from foreclosure_scraper import enrichment_tax_owed as E, tax_binding as T
    from foreclosure_scraper.models import Listing
    d = copy.deepcopy(row)
    raw = d["raw"]
    raw["verification"] = [r for r in raw.get("verification") or [] if r is not tax_record(raw)]
    if not raw["verification"]:
        raw.pop("verification")
    raw.pop("tax_county_check", None)
    to = raw.get("tax_owed")
    wrote = isinstance(to, dict) and to.get("basis") == T.VERIFIED_SOURCE
    emptied = rec.get("verdict") in ("stale", "refuted") and not isinstance(to, dict)
    if wrote:
        tyd = raw.get("two_year_delinquent")           # a scraper's or enricher's own, not the check's
        raw.pop("tax_owed", None)
        T.drop_derived_tax(raw, drop_owed=True)
        if tyd is not None:
            raw["two_year_delinquent"] = tyd
    if wrote or emptied:
        li = Listing(**d)
        E.enrich_tax_owed([li])
        raw = d["raw"] = li.raw
    raw[NOTE] = {"at": today.isoformat(), "why": WHY[why], "verifier": rec.get("verifier"),
                 "verdict_was": rec.get("verdict"), "checked_at": rec.get("checked_at")}
    return raw


def plan_board(ro, only=None):
    from foreclosure_scraper.board_db import _Shared
    sh = _Shared(ro)
    cand, sets, adv = [], defaultdict(set), defaultdict(list)
    q = ("select id, dedupe_key, doc, shared_refs from listings where state='NC' and "
         "json_extract(doc,'$.raw.verification') is not null and "
         "(county='Rowan' or parcel_id is null or parcel_id='')")
    for i, key, doc, refs in ro.execute(q):
        d = json.loads(doc)
        rec = tax_record(d.get("raw") or {})
        if not rec or rec.get("verdict") not in DECISIVE or rec.get("verifier") not in (ROWAN, PTS):
            continue
        if refs:
            d = sh.inflate(d, refs)
            rec = tax_record(d["raw"])
        if rec.get("verifier") == ROWAN:
            if rec.get("verifier_version") not in (None, "v1"):
                continue
            ev = rec.get("evidence") or {}
            sets[figures(rec)].add(num(ev.get("tax_parcel")) or f"row{i}")
        elif not num(d.get("parcel_id")) and (rec.get("evidence") or {}).get("tax_parcel_from") == ADVERTISED:
            # one answer found by ONE row's owner and advertised amount: when two or more rows
            # carry it, it was shared through the key and it cannot be told whose it is
            adv[(num((rec.get("evidence") or {}).get("tax_parcel")), rec.get("checked_at"))].append(i)
        cand.append((i, key, d, rec))
    shared_adv = {i for v in adv.values() if len(v) > 1 for i in v}
    out = []
    for i, key, d, rec in cand:
        if only is not None and i not in only:
            continue
        if rec.get("verifier") == ROWAN:
            if len(sets[figures(rec)]) > 1:
                out.append((i, key, d, rec, "rowan"))
        elif shared_key_victim(d, rec) or i in shared_adv:
            out.append((i, key, d, rec, "shared_key"))
    return out


def supersede(led, stamp: str, left_keys=frozenset()) -> Counter:
    """Move the affected entries' latest to superseded. Rowan: every decisive v1 answer whose
    figures another parcel's entry shares. Shared key: a decisive ptscloud answer under one of
    `left_keys`, the old row: keys that board rows have moved away from (carry_over): no row is
    keyed there any more, and the answer was stamped on rows it was not about. Any other row:
    entry is left exactly as it is."""
    n = Counter()
    sets = defaultdict(set)
    for k, e in led.rows.items():
        lat = e.get("latest") or {}
        if lat.get("verifier") == ROWAN and lat.get("verdict") in DECISIVE and lat.get("verifier_version") in (None, "v1"):
            sets[figures(lat)].add(k)
    per_parcel = Counter()
    for k, e in led.rows.items():
        lat = e.get("latest") or {}
        if lat.get("verifier") == PTS and lat.get("verdict") in DECISIVE and str(k).startswith("row:"):
            per_parcel[num((lat.get("evidence") or {}).get("tax_parcel"))] += 1
    for k, e in led.rows.items():
        lat = e.get("latest") or {}
        if lat.get("verdict") not in DECISIVE:
            continue
        why = None
        if lat.get("verifier") == ROWAN and lat.get("verifier_version") in (None, "v1") and len(sets[figures(lat)]) > 1:
            why = "rowan"
        elif lat.get("verifier") == PTS and k in left_keys:
            why = "shared_key"
        elif lat.get("verifier") == ROWAN and lat.get("verifier_version") in (None, "v1") and k in left_keys:
            why = "rowan"             # the board shows these figures on another parcel's row too
        elif lat.get("verifier") == PTS and str(k).startswith("row:") and \
                per_parcel[num((lat.get("evidence") or {}).get("tax_parcel"))] > MANY_ROWS and \
                num((lat.get("evidence") or {}).get("tax_parcel")):
            why = "many_rows"
        if why:
            e["superseded"] = e.pop("latest")
            e["recheck"] = {"reason": WHY[why], "marked_at": stamp}
            n[f"{why}: {e['superseded'].get('verdict')}"] += 1
    return n


def wrong_entry_for(led, d: dict, why: str, rec: dict = None):
    """The ledger entry key the apply step would still attach to this planned row with the same
    wrong answer, or None. (A row keyed by its case or address, or a row: key that did not change,
    is not reached by carry_over.)"""
    from foreclosure_scraper.verification import core as c
    ek, e = led.find(c.row_keys(d), address=d.get("street_address"))
    lat = (e or {}).get("latest") or {}
    if lat.get("verdict") not in DECISIVE:
        return None
    if why == "rowan":
        # the SAME answer the row carries; a different v1 answer in the ledger is not this stamp
        return ek if lat.get("verifier") == ROWAN and lat.get("verifier_version") in (None, "v1") \
            and (rec is None or figures(lat) == figures(rec)) else None
    tp = num((lat.get("evidence") or {}).get("tax_parcel"))
    return ek if lat.get("verifier") == PTS and tp and tp not in own_numbers(d) else None


def old_fingerprint(row: dict) -> str:
    """core._fingerprint as it was before 2026-12-24 (no roll numbers, no owner)."""
    import hashlib
    from foreclosure_scraper.verification import core as c
    vals = {k: c._get(row, k) for k in c._IDENTITY_FIELDS if k != "parcel_id"}
    blob = json.dumps(vals, sort_keys=True, separators=(",", ":"),
                      default=lambda o: o.isoformat() if hasattr(o, "isoformat") else str(o))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:32]


def carry_over(led, ro, stamp: str) -> tuple[Counter, set]:
    """The fingerprint fix re-keys every parcel-less row that has a roll number. An answer filed
    under the old key that IS about this row (its tax parcel is one of the row's own numbers) is
    copied to the row's new key, so the county is not asked again for nothing. Returns the
    counts and the old keys rows moved away from (for supersede())."""
    from foreclosure_scraper.board_db import _Shared
    from foreclosure_scraper.verification import core as c
    sh = _Shared(ro)
    n, left = Counter(), set()
    for doc, refs in ro.execute("select doc, shared_refs from listings where state='NC' and "
                                "(parcel_id is null or parcel_id='')"):
        d = json.loads(doc)
        if not c.row_keys(d)[0].startswith("row:"):
            continue
        if refs:
            d = sh.inflate(d, refs)
        new = c.row_keys(d)[0]
        old = "row:" + old_fingerprint(d)
        if new == old:
            continue
        e = led.rows.get(old)
        lat = (e or {}).get("latest") or (e or {}).get("superseded") or {}
        if e is not None:
            left.add(old)
        if lat.get("verifier") != PTS:
            n["re-keyed row: no cloud-roll answer under the old key"] += 1
            continue
        ev = lat.get("evidence") if isinstance(lat.get("evidence"), dict) else {}
        if new in led.rows:
            n["re-keyed row: its new key already has an answer"] += 1
        elif num(ev.get("tax_parcel")) and num(ev.get("tax_parcel")) in own_numbers(d):
            ne = copy.deepcopy(e)
            if "latest" not in ne:                      # a re-run after the old entry was superseded
                ne["latest"] = ne.pop("superseded")
                ne.pop("recheck", None)
            ne["keys"] = [new]
            ne["row"] = c.row_summary(d)                # the old entry's summary may be another row's
            ne["row"].pop("owner_name", None)           # the ledger is public: never a name (the sweep
            #                                             redacts it; this line forgot to, 4,777 entries)
            ne["migrated"] = {"from": old, "how": "fingerprint with roll numbers", "at": stamp}
            led.rows[new] = ne
            n[f"answer carried to the row's new key ({lat.get('verdict')})"] += 1
        else:
            n[f"re-keyed row: old answer is not about it, to be asked again (was {lat.get('verdict')})"] += 1
    led._index = None
    return n, left


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--ledger", action="store_true")
    ap.add_argument("--sweep-has-no-tax-signal", action="store_true",
                    help="with --ledger --apply: go ahead although a sweep holds the run lock, because "
                         "that sweep was started without --signal tax_lien and so never loads or "
                         "writes the tax ledger (check its command line first)")
    ap.add_argument("--wait-sweep-lock", type=int, default=0, metavar="SECONDS",
                    help="with --ledger --apply: wait this long for a running sweep to end")
    ap.add_argument("--undo", default="")
    ap.add_argument("--ids", default="")
    ap.add_argument("--ids-out", default="")
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args(argv)
    today = date.today()

    if args.ledger:
        from foreclosure_scraper.verification import ledger as L
        led = L.Ledger.load("tax_lien", strict=True)
        before = len(led.rows)
        stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        ro = sqlite3.connect(f"file:{board_db.db_path()}?mode=ro", uri=True)
        direct = Counter()
        pre = set()
        for i, key, d, rec, why in plan_board(ro):       # before the board step: rows still stamped
            ek = wrong_entry_for(led, d, why, rec)
            if ek:
                pre.add(ek)
                direct[str(ek).split(":")[0]] += 1
        print("  planned rows whose own ledger key holds the answer being taken back:", dict(direct))
        moved, left = carry_over(led, ro, stamp)
        left |= pre
        for k, v in sorted(moved.items()):
            print(f"  {v:6d}  {k}")
        n = supersede(led, stamp, left)
        print(("APPLY" if args.apply else "DRY RUN"), "| ledger entries", before, "| to supersede", sum(n.values()))
        for k, v in sorted(n.items()):
            print(f"  {v:6d}  {k}")
        if args.apply and (n or moved):
            import fcntl
            lock = REPO / "logs" / ".verification_sweep.lock"      # the sweep's own run lock
            lock.parent.mkdir(parents=True, exist_ok=True)
            with open(lock, "w") as fh:
                import time
                end = time.monotonic() + args.wait_sweep_lock
                while True:
                    try:
                        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                        got = True
                        break
                    except OSError:
                        got = False
                        if time.monotonic() >= end:
                            break
                        time.sleep(15)
                if not got:
                    if not args.sweep_has_no_tax_signal:
                        print("REFUSED: a verification sweep is running here (it would write its own "
                              "copy of the ledger back). Run again when it has ended.")
                        return 2
                    print("a sweep holds the run lock; going ahead (it has no tax signal)")
                disk = L.Ledger.load("tax_lien", strict=True)
                led.merge_from(disk)                               # anything written since the load
                led.save()
            print("ledger saved; entries now", len(L.Ledger.load("tax_lien", strict=True).rows))
        return 0

    ro = sqlite3.connect(f"file:{board_db.db_path()}?mode=ro", uri=True)
    plan, undo, n, planned = {}, [], Counter(), []
    if args.undo:
        for line in open(args.undo):
            u = json.loads(line)
            row = ro.execute("select dedupe_key, doc from listings where id=?", (u["id"],)).fetchone()
            now = (json.loads(row[1]).get("raw") or {}) if row else {}
            if not row or row[0] != u["key"] or NOTE not in now:
                n["left: row gone, re-keyed or no longer cleared"] += 1
                continue
            if "after" in u and {k: now[k] for k in TOUCHED if k in now} != json.loads(json.dumps(u["after"], default=str)):
                n["left: changed since the cleanup (e.g. checked again)"] += 1
                continue
            plan[u["id"]] = {"_expect_key": u["key"],
                             "raw": {k: (u["before"][k] if k in u["before"] else DELETE_RAW_FIELD) for k in TOUCHED}}
            n["put back"] += 1
    else:
        only = set(json.load(open(args.ids))) if args.ids else None
        planned = plan_board(ro, only)
        for i, key, d, rec, why in planned:
            raw = d["raw"]
            new = cleared_raw(d, rec, why, today)
            patch = {k: (new[k] if k in new else DELETE_RAW_FIELD) for k in TOUCHED if k in new or k in raw}
            patch = {k: v for k, v in patch.items() if v is DELETE_RAW_FIELD or raw.get(k) != v}
            plan[i] = {"_expect_key": key, "raw": patch}
            undo.append({"id": i, "key": key, "why": why, "before": {k: raw[k] for k in TOUCHED if k in raw},
                         "after": {k: new[k] for k in TOUCHED if k in new}})
            to0, to1 = raw.get("tax_owed"), new.get("tax_owed")
            bal = ("own roll balance back" if isinstance(to1, dict) else "no balance on the row now") \
                if to0 != to1 else "balance untouched"
            tier = ((raw.get("distress_stack") or {}).get("tier")) or "-"
            n[f"{why} | {d.get('county')} | was {rec.get('verdict')} | {bal} | stored tier {tier}"] += 1
    again = 0
    if not args.undo and plan:
        from foreclosure_scraper.verification import ledger as L
        led = L.Ledger.load("tax_lien", strict=True)
        again = sum(1 for i, key, d, rec, why in planned if wrong_entry_for(led, d, why, rec))
        print("rows this machine's ledger would stamp with the same answer again:", again)
    print(("APPLY" if args.apply else "DRY RUN"), "| rows to write", len(plan))
    for k, v in sorted(n.items(), key=lambda x: (x[0].split(" | ")[0], -x[1])):
        print(f"  {v:6d}  {k}")
    if args.ids_out:
        json.dump(sorted(plan), open(args.ids_out, "w"))
    if not args.apply or not plan:
        return 0
    if again:
        print("REFUSED: run --ledger --apply on this machine first; the next scoring or pipeline "
              "pass would put", again, "of these answers back.")
        return 2
    from foreclosure_scraper.web_artifact import patch_rows_by_id
    if not args.undo:
        up = REPO / "data" / "undo" / f"tax_check_cleared_undo_{today.isoformat()}_{len(plan)}.jsonl"
        if up.exists():
            print("REFUSED: undo file exists:", up)
            return 2
        up.parent.mkdir(parents=True, exist_ok=True)
        with open(up, "w") as fh:
            for u in undo:
                fh.write(json.dumps(u, default=str) + "\n")
        assert sum(1 for _ in open(up)) == len(plan)
        print("undo written:", up, "| lines", len(undo))
    res = patch_rows_by_id(plan, {NOTE: f"{len(plan)} ids"}, docs_dir=REPO / "docs")
    print("patched:", {k: res.get(k) for k in ("applied", "stale", "not_found")})
    conn = board_db.connect()
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    conn.close()
    ro2 = sqlite3.connect(f"file:{board_db.db_path()}?mode=ro", uri=True)
    v = Counter()
    for i, p in plan.items():
        raw = json.loads(ro2.execute("select doc from listings where id=?", (i,)).fetchone()[0]).get("raw") or {}
        ok = all((k not in raw) if val is DELETE_RAW_FIELD else (raw.get(k) == val) for k, val in p["raw"].items())
        v["stored as planned" if ok else "DIFFERENT"] += 1
    print("read back:", dict(v))
    return 0 if not v.get("DIFFERENT") else 3


if __name__ == "__main__":
    raise SystemExit(main())
