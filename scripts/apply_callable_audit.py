#!/usr/bin/env python3
"""Take rows off the call list that the 2026-12-31 audit of the callable set showed should not be
on it. No network. Dry run by default; --apply writes, with an undo file.

  duplicate   a second row for one county tax account with the same owner: raw.call_duplicate_of
  number      a voter-file phone listed by 5+ surnames: owner_phone.do_not_dial
  ledger      the verification ledger holds a newer tax answer than the row: raw.verification
  other name  ids in --other-owner, read live: the tax bills name nobody the owner shares a
              name with: raw.tax_bill_other_owner
  gate        raw.call_ready recomputed for those rows (call_ready.py)

  python scripts/apply_callable_audit.py                       # dry run, writes the plan
  python scripts/apply_callable_audit.py --apply --plan FILE
  python scripts/apply_callable_audit.py --apply --undo FILE
"""
from __future__ import annotations

import argparse
import copy
import json
import re
import sqlite3
import sys
from collections import Counter
from datetime import date, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
from foreclosure_scraper import enrichment_voter_phone as V  # noqa: E402
from foreclosure_scraper.call_ready import call_ready, names_agree  # noqa: E402
from foreclosure_scraper.models import Listing, hold_identity  # noqa: E402
from foreclosure_scraper.verification.apply import apply_verification  # noqa: E402

TODAY = date.today()
CONTACT = ("A", "B", "C")          # the tiers a person calls or writes to
WRITTEN = ("call_duplicate_of", "owner_phone", "verification", "tax_bill_other_owner", "call_ready")


def rows(con):
    last = 0
    while True:
        got = con.execute("select id,dedupe_key,doc from listings where id>? order by id limit 10000",
                          (last,)).fetchall()
        if not got:
            return
        yield from got
        last = got[-1][0]


def _raw(rec: dict) -> dict:
    return rec.get("raw") if isinstance(rec.get("raw"), dict) else {}


def _tier(rec: dict):
    return (_raw(rec).get("call_ready") or {}).get("tier")


def _tax_record(raw: dict) -> dict:
    got = raw.get("verification")
    return next((v for v in got or [] if isinstance(v, dict) and v.get("signal") == "tax_lien"), {})


def account(rec: dict):
    """(state, county, tax account) of the row's confirmed county tax check, or None."""
    v = _tax_record(_raw(rec))
    parcel = (v.get("evidence") or {}).get("tax_parcel")
    if v.get("verdict") != "confirmed" or not parcel:
        return None
    return (rec.get("state"), str(rec.get("county") or "").lower(), str(parcel).strip().upper())


#: how the row's address compares with the one on its account's tax bills
_ADDRESS = {"match": 0, "conflict": 2}


def _keep_first(item) -> tuple:
    """Best row of a group first: call tier, then the address that agrees with the tax bills,
    then the one that says where the property is."""
    i, rec = item
    relation = (_tax_record(_raw(rec)).get("evidence") or {}).get("address_relation")
    return (CONTACT.index(_tier(rec)) if _tier(rec) in CONTACT else len(CONTACT),
            _ADDRESS.get(relation, 1), not rec.get("parcel_id"), not rec.get("street_address"), -i)


def duplicates(group: list) -> dict:
    """{id to hold: id to keep} for the rows of one tax account. A row whose owner does not
    agree with the kept row's is left alone."""
    if len(group) < 2:
        return {}
    group = sorted(group, key=_keep_first)
    keep_id, keep = group[0]
    return {i: keep_id for i, rec in group[1:]
            if names_agree(rec.get("owner_name"), keep.get("owner_name")) is True}


def shared_voter_rows(candidates: dict, voter_dir: Path) -> set:
    """Ids among {id: record} whose voter-file number is a shared number, not yet blocked."""
    held: dict = {}
    for i, rec in candidates.items():
        op = _raw(rec).get("owner_phone")
        if isinstance(op, dict) and str(op.get("source") or "").startswith("ncsbe") \
                and not op.get("do_not_dial"):
            held.setdefault(re.sub(r"\D", "", str(op.get("phone") or ""))[-10:], []).append(i)
    held.pop("", None)
    return {i for d in V.shared_numbers(voter_dir, set(held)) for i in held[d]}


def with_ledger(recs: dict, ledger_dir) -> dict:
    """{id: new raw.verification} where the ledger's tax answer is newer than the row's."""
    objs = {}
    for i, rec in recs.items():
        try:
            objs[i] = Listing.model_validate(copy.deepcopy(rec))
        except ValueError:
            continue
    apply_verification(list(objs.values()), directory=ledger_dir)
    out = {}
    for i, li in objs.items():
        raw = li.raw if isinstance(li.raw, dict) else {}
        new, old = _tax_record(raw), _tax_record(_raw(recs[i]))
        if str(new.get("checked_at") or "") > str(old.get("checked_at") or ""):
            out[i] = raw["verification"]
    return out


def plan_rows(recs: dict, dupes: dict, shared: set, ledger: dict, today: date,
              other: dict | None = None, keys: dict | None = None) -> list:
    """[(id, {raw key: new}, {raw key: old}, [why])]. `recs` holds every row to be judged."""
    out = []
    for i, rec in recs.items():
        raw = _raw(rec)
        new: dict = {}
        why: list = []
        if i in dupes and not raw.get("call_duplicate_of"):
            new["call_duplicate_of"] = {"id": dupes[i], "reason": "same county tax account and owner",
                                        "held": hold_identity(rec),
                                        "keeper": hold_identity(recs[dupes[i]])}
            why.append("duplicate")
        if i in shared:
            new["owner_phone"] = {**raw["owner_phone"], "do_not_dial": True,
                                  "do_not_dial_reason": V.SHARED_REASON}
            why.append("shared number")
        if i in ledger:
            new["verification"] = ledger[i]
            why.append("newer tax answer")
        if other and i in other and other[i].get("owner") == rec.get("owner_name") \
                and other[i].get("key") in (None, (keys or {}).get(i)):
            stamp = {"row_owner": rec.get("owner_name"), "checked_on": other[i]["checked_on"]}
            if raw.get("tax_bill_other_owner") != stamp:
                new["tax_bill_other_owner"] = stamp
                why.append("bill in another name")
        judged = {**rec, "raw": {**raw, **new}}
        cr, was = call_ready(judged, today), raw.get("call_ready")
        if not new:
            continue
        if was and (cr["tier"], cr["unmet"]) != (was.get("tier"), was.get("unmet")):
            new["call_ready"] = cr
        if new:
            out.append((i, new, {k: raw.get(k) for k in new}, why))
    return out


def build(a) -> int:
    if a.plan and Path(a.plan).exists():
        print("a plan is already saved there; name another with --plan:", a.plan)
        return 2
    con = sqlite3.connect(f"file:{a.db}?mode=ro", uri=True, timeout=60)
    recs, keys, groups, voters = {}, {}, {}, {}
    for lid, key, doc in rows(con):
        if '"call_ready"' not in doc and '"owner_phone"' not in doc:
            continue
        rec = json.loads(doc)
        if isinstance(_raw(rec).get("owner_phone"), dict):
            voters[lid] = rec
        if _tier(rec) in CONTACT:
            recs[lid], keys[lid] = rec, key
            if acct := account(rec):
                groups.setdefault(acct, []).append((lid, rec))
    dupes = {}
    for group in groups.values():
        dupes.update(duplicates(group))
    shared = shared_voter_rows(voters, Path(a.data_dir) / "ncvoter")
    for lid in shared - set(recs):
        recs[lid] = voters[lid]
        keys[lid] = con.execute("select dedupe_key from listings where id=?", (lid,)).fetchone()[0]
    ledger = with_ledger({i: r for i, r in recs.items() if _tier(r) in ("A", "B")},
                         Path(a.ledger_dir) if a.ledger_dir else None)
    other = {int(k): v for k, v in json.loads(Path(a.other_owner).read_text()).items()} \
        if a.other_owner else {}
    for lid in set(other) - set(recs):
        got = con.execute("select dedupe_key,doc from listings where id=?", (lid,)).fetchone()
        if got:
            keys[lid], recs[lid] = got[0], json.loads(got[1])
    found = plan_rows(recs, dupes, shared, ledger, TODAY, other, keys)
    out = Path(a.plan or ROOT / "data" / "plans" / f"callable_audit_{TODAY}.jsonl")
    out.parent.mkdir(parents=True, exist_ok=True)
    if out.exists():
        print("a plan is already saved there; name another with --plan:", out)
        return 2
    counts: Counter = Counter()
    with open(out, "w") as f:
        for lid, new, old, why in found:
            counts["rows to write"] += 1
            counts.update(f"why: {w}" for w in why)
            if "call_ready" in new:
                counts[f"tier {old['call_ready']['tier']} -> {new['call_ready']['tier']}"] += 1
            f.write(json.dumps({"id": lid, "key": keys[lid], "new": new, "old": old, "why": why}) + "\n")
    if a.ids_out:
        Path(a.ids_out).write_text(json.dumps([e[0] for e in found]))
    for k, v in sorted(counts.items()):
        print(f"{v:>7,}  {k}")
    print("dry run; plan:", out)
    return 0


def write(path: str, undoing: bool) -> int:
    """Apply a plan, or put back an undo file. A row is written only while it still holds what the
    plan (or the apply) saw."""
    from foreclosure_scraper.board_db import DELETE_RAW_FIELD
    from foreclosure_scraper.web_artifact import board_lock, patch_rows_by_id
    entries = [json.loads(line) for line in open(path)]
    counts: Counter = Counter()
    (ROOT / "data" / "undo").mkdir(parents=True, exist_ok=True)
    undo_path = ROOT / "data" / "undo" / f"callable_audit_{datetime.now():%Y%m%dT%H%M%S}.jsonl"
    patches: dict = {}
    with board_lock(str(ROOT), owner="callable_audit", wait=2400, poll=10, exclusive=True):
        con = sqlite3.connect(f"file:{ROOT / 'board.db'}?mode=ro", uri=True, timeout=60)
        done = []
        for e in entries:
            r = con.execute("select dedupe_key,doc from listings where id=?", (e["id"],)).fetchone()
            raw = (json.loads(r[1]).get("raw") or {}) if r else {}
            seen = e["new" if undoing else "old"]
            if not r or r[0] != e["key"] or any(raw.get(k) != v for k, v in seen.items()):
                counts["left: row gone or changed"] += 1
                continue
            want = e["old" if undoing else "new"]
            patches[e["id"]] = {"_expect_key": e["key"], "raw": {
                k: DELETE_RAW_FIELD if v is None else v for k, v in want.items() if k in WRITTEN}}
            done.append(e)
        con.close()
        if patches:
            if not undoing:
                with open(undo_path, "x") as u:
                    u.writelines(json.dumps(e) + "\n" for e in done)
            res = patch_rows_by_id(patches, {"notes": "callable_audit"}, str(ROOT / "docs"))
            counts.update({k: int(res.get(k) or 0) for k in ("applied", "stale", "not_found")})
    print(dict(counts))
    if patches and not undoing:
        print("undo file:", undo_path)
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--plan", help="plan file to write (dry run) or apply")
    ap.add_argument("--undo", metavar="FILE")
    ap.add_argument("--db", default=str(ROOT / "board.db"), help="board to read (dry run only)")
    ap.add_argument("--data-dir", default=str(ROOT / "data"))
    ap.add_argument("--ledger-dir", help="default docs/handoff/verification")
    ap.add_argument("--other-owner", help="JSON {row id: {key, owner, checked_on}} read live")
    ap.add_argument("--ids-out", help="also write the plan's row ids here")
    a = ap.parse_args()
    if not a.apply:
        if a.undo:
            ap.error("--undo writes: add --apply")
        return build(a)
    if not (a.plan or a.undo):
        ap.error("--apply needs --plan FILE or --undo FILE")
    if Path(a.db).resolve() != (ROOT / "board.db").resolve():
        ap.error("--db is for a dry run only")
    return write(a.undo or a.plan, bool(a.undo))


if __name__ == "__main__":
    raise SystemExit(main())
