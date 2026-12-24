#!/usr/bin/env python3
"""Take back check results that were about ANOTHER row: another address of a shared parcel id, or
(SC homestead) another owner's parcel.

Two defects, found 2026-12-24:

  other_address  code_enforcement and elderly_disabled answers are about one address (and, for the
                 SC homestead check, one owner), but their ledgers were keyed by parcel only, so
                 every row of a parcel id carried the answer of whichever row was checked. Parcel
                 ids snapped from a map point are shared by up to 69 addresses. ledger.py now
                 scopes both signals by address (ADDRESS_SCOPED_SIGNALS); this takes the records
                 off the rows they were not about. The ledger entries stay: each is right for the
                 address it was checked for.
  other_owner, placeholder_parcel, several_parcels_one_id
                 elderly_disabled_sc_homestead v1 answered `stale` (which suppresses the signal)
                 when the parcel it found had no homestead flag, even when that parcel's owner was
                 not the row's owner, when the row's parcel id was the placeholder '0', and from
                 whichever parcel came first when several answer one id. v2 fixes all three. These
                 entries are wrong for every row, so the ledger step supersedes them.

  other_comp_set a comps verdict on a row whose comps are a different set (ledger keyed by property;
                 apply.py now compares the set). Badge only. The ledger entries stay.

  --ledger [--apply]   elderly_disabled ledger: other_owner entries, latest -> superseded (kept)
  (default) [--apply]  the board, by row id, undo first: the record leaves raw['verification'] and
                       raw['check_cleared'][signal] says what was taken. No score is written.
                       Refuses while this machine's ledger code or entries would stamp the same
                       answer again.
  --undo UNDO.jsonl [--apply]
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from collections import Counter
from datetime import date, datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))

from foreclosure_scraper import board_db  # noqa: E402
from foreclosure_scraper.board_db import DELETE_RAW_FIELD  # noqa: E402

NAME = "elderly_disabled_sc_homestead"
SIGNAL = "elderly_disabled"
SIGNALS = ("code_enforcement", "elderly_disabled")
COMPS = "comps"            # its records are compared by comp set (apply.answers_row), not by address
NOTE = "check_cleared"
WHY = "the parcel the check found belongs to another owner, so its missing flag says nothing about this row"
WHY_ADDRESS = "the answer was checked for another address that shares this row's parcel id"
WHYS = {"other_owner": WHY, "other_address": WHY_ADDRESS,
        "placeholder_parcel": "the row's parcel id is a placeholder ('0'), so the check read some other parcel",
        "several_parcels_one_id": "several parcels answer this parcel id and the check read whichever came first",
        "other_comp_set": "the verdict is about a comp set this row does not hold"}
TOUCHED = ("verification", NOTE)


SHARED: set = set()        # (county, parcel id) that 2+ board rows with this check share


def load_shared(ro) -> None:
    q = ("select lower(county), parcel_id, count(*) from listings where state='SC' and "
         "json_extract(doc,'$.raw.verification') like '%" + NAME + "%' group by 1, 2 having count(*) > 1")
    SHARED.update((c, str(p).strip()) for c, p, _ in ro.execute(q) if p)


def wrong(rec):
    """Why a v1 SC homestead `stale` says nothing about its row, or None."""
    ev = rec.get("evidence") if isinstance(rec, dict) and isinstance(rec.get("evidence"), dict) else {}
    if not (isinstance(rec, dict) and rec.get("verifier") == NAME and rec.get("verdict") == "stale"
            and rec.get("verifier_version") in (None, "v1")):
        return None
    pid = str(ev.get("parcel_id") or "").strip()
    if ev.get("owner_match") in ("different", "partial"):
        return "other_owner"
    if not pid.strip("0 -."):
        return "placeholder_parcel"          # the layer was asked for parcel '0'
    if (str(ev.get("county") or "").lower(), pid) in SHARED:
        return "several_parcels_one_id"      # v1 read whichever parcel the layer listed first
    return None


def other_address(leds, c, L, d, rec) -> bool:
    """`rec` is the latest answer of an entry at one of the row's keys that was checked for a
    different house-numbered address than the row's."""
    led = leds.get(rec.get("signal")) if isinstance(rec, dict) else None
    if led is None or not rec.get("checked_at"):
        return False
    _, own = led.find(c.row_keys(d), address=d.get("street_address"))
    if ((own or {}).get("latest") or {}).get("checked_at") == rec["checked_at"]:
        return False                                    # the row's own entry gave it this answer
    for k in c.row_keys(d):
        e = led.rows.get(k)
        if e is None or not L.address_conflict(d.get("street_address"), L._entry_address(e)):
            continue
        answers = [e.get("latest") or {}, e.get("superseded") or {}, *(e.get("history") or [])]
        if any(isinstance(x, dict) and x.get("checked_at") == rec["checked_at"] for x in answers):
            return True
    return False


def plan_board(ro, leds, c, L):
    from foreclosure_scraper.verification import apply as A
    meta = A._verifier_meta()
    q = ("select id, dedupe_key, doc from listings where "
         + " or ".join(f"json_extract(doc,'$.raw.verification') like '%\"{s}\"%'" for s in (*SIGNALS, COMPS)))
    for i, key, doc in ro.execute(q):
        d = json.loads(doc)
        recs = (d.get("raw") or {}).get("verification")
        if not isinstance(recs, list):
            continue
        bad = [(r, wrong(r) or "other_address") for r in recs
               if wrong(r) or other_address(leds, c, L, d, r)]
        bad += [(r, "other_comp_set") for r in recs
                if isinstance(r, dict) and r.get("signal") == COMPS and not A.answers_row(d, r, meta)]
        if bad:
            yield i, key, d, recs, bad


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--ledger", action="store_true")
    ap.add_argument("--sweep-has-no-such-signal", action="store_true",
                    help="with --ledger --apply: go ahead although a sweep holds the run lock, because it "
                         "was started without --signal elderly_disabled (check its command line first)")
    ap.add_argument("--undo", default="")
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args(argv)
    today = date.today().isoformat()
    from foreclosure_scraper.verification import core as c, ledger as L

    if not args.undo:
        _ro = sqlite3.connect(f"file:{board_db.db_path()}?mode=ro", uri=True)
        load_shared(_ro)
        _ro.close()
    if args.ledger:
        print("parcel ids shared by 2+ checked rows on this machine's board:", len(SHARED))
        if not SHARED:
            print("REFUSED: this board shows no shared parcel id, so several_parcels_one_id cannot be told here.")
            return 2
        led = L.Ledger.load(SIGNAL, strict=True)
        stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        n = Counter()
        for k, e in led.rows.items():
            why = wrong(e.get("latest"))
            if why:
                e["superseded"] = e.pop("latest")
                e["recheck"] = {"reason": WHYS[why], "marked_at": stamp}
                n[why] += 1
        print(("APPLY" if args.apply else "DRY RUN"), "| ledger entries", len(led.rows), "| to supersede", sum(n.values()))
        for k, v in sorted(n.items()):
            print(f"  {v:6d}  {k}")
        if args.apply and n:
            import fcntl
            lock = REPO / "logs" / ".verification_sweep.lock"
            lock.parent.mkdir(parents=True, exist_ok=True)
            with open(lock, "a") as fh:
                try:
                    fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                except OSError:
                    if not args.sweep_has_no_such_signal:
                        print("REFUSED: a verification sweep is running here. Run again when it has ended.")
                        return 2
                    print("a sweep holds the run lock; going ahead (it does not sweep this signal)")
                led.merge_from(L.Ledger.load(SIGNAL, strict=True))
                led.save()
            print("ledger saved")
        return 0

    ro = sqlite3.connect(f"file:{board_db.db_path()}?mode=ro", uri=True)
    plan, undo, n, again = {}, [], Counter(), 0
    if args.undo:
        for line in open(args.undo):
            u = json.loads(line)
            r = ro.execute("select dedupe_key, doc from listings where id=?", (u["id"],)).fetchone()
            now = (json.loads(r[1]).get("raw") or {}) if r else {}
            if not r or r[0] != u["key"] or {k: now[k] for k in TOUCHED if k in now} != u["after"]:
                n["left: row gone, re-keyed or changed since"] += 1
                continue
            plan[u["id"]] = {"_expect_key": u["key"],
                             "raw": {k: (u["before"][k] if k in u["before"] else DELETE_RAW_FIELD) for k in TOUCHED}}
            n["put back"] += 1
    else:
        missing = [s for s in SIGNALS if s not in L.ADDRESS_SCOPED_SIGNALS]
        if missing:
            print("REFUSED: this machine's ledger.py does not scope", missing, "by address; deploy it first.")
            return 2
        from foreclosure_scraper.verification import apply as _A
        if not hasattr(_A, "answers_row"):
            print("REFUSED: this machine's apply.py would show another comp set's verdict again; deploy it first.")
            return 2
        leds = {s: L.Ledger.load(s, strict=True) for s in SIGNALS}
        for i, key, d, recs, bad in plan_board(ro, leds, c, L):
            raw = d["raw"]
            gone = [id(r) for r, _ in bad]
            keep = [r for r in recs if id(r) not in gone]
            note = dict(raw.get(NOTE) or {})
            for r, why in bad:
                note[r["signal"]] = {"at": today, "why": WHYS[why],
                                     "reason": why, "verifier": r.get("verifier"), "verdict_was": r.get("verdict"),
                                     "checked_at": r.get("checked_at")}
                # would this machine's ledger hand the row the same answer again?
                if why == "other_comp_set":             # apply.answers_row keeps it off the row
                    n[f"{r.get('verifier')} | {why} | was {r.get('verdict')}"] += 1
                    continue
                _, e = leds[r["signal"]].find(c.row_keys(d), address=d.get("street_address"))
                last = (e or {}).get("latest") or {}
                again += bool(wrong(last) or (last.get("checked_at") == r.get("checked_at")
                                              and last.get("verifier") == r.get("verifier")))
                n[f"{r.get('verifier')} | {why} | was {r.get('verdict')} | stored tier "
                  f"{(raw.get('distress_stack') or {}).get('tier') or '-'}"] += 1
            after = {NOTE: note}
            if keep:
                after["verification"] = keep
            plan[i] = {"_expect_key": key, "raw": {"verification": keep if keep else DELETE_RAW_FIELD, NOTE: note}}
            undo.append({"id": i, "key": key, "before": {k: raw[k] for k in TOUCHED if k in raw}, "after": after})
        print("rows this machine's ledger would stamp with the same answer again:", again)
    print(("APPLY" if args.apply else "DRY RUN"), "| rows to write", len(plan))
    for k, v in sorted(n.items(), key=lambda x: -x[1]):
        print(f"  {v:6d}  {k}")
    if not args.apply or not plan:
        return 0
    if again:
        print("REFUSED: run --ledger --apply on this machine first (other_owner entries), and check "
              "that no entry at these rows' keys was re-recorded for them.")
        return 2
    from foreclosure_scraper.web_artifact import patch_rows_by_id
    if not args.undo:
        up = REPO / "data" / "undo" / f"check_cleared_undo_{today}_{len(plan)}.jsonl"
        if up.exists():
            print("REFUSED: undo file exists:", up)
            return 2
        up.parent.mkdir(parents=True, exist_ok=True)
        with open(up, "w") as fh:
            for u in undo:
                fh.write(json.dumps(u, default=str) + "\n")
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
