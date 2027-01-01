#!/usr/bin/env python3
"""R24: mark "deed out: yes" where records already held prove a new owner. No network. Dry run by
default; --apply writes raw.deed_out only, with an undo file. Rules: land_labels.py.

  python scripts/apply_deed_out_records.py                       # dry run, writes the plan
  python scripts/apply_deed_out_records.py --apply --plan FILE
  python scripts/apply_deed_out_records.py --apply --undo FILE
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from collections import Counter
from datetime import date, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
from foreclosure_scraper import land_labels as L  # noqa: E402
from foreclosure_scraper import parcel_cache  # noqa: E402

TODAY = date.today()


def rows(con):
    last = 0
    while True:
        got = con.execute("select id,dedupe_key,doc from listings where id>? order by id limit 10000",
                          (last,)).fetchall()
        if not got:
            return
        yield from got
        last = got[-1][0]


def parcel_key(county, parcel_id, state) -> tuple:
    return (state, str(county or "").lower(), parcel_cache._norm_id(parcel_id or ""))


def sales_index(con) -> dict:
    """County sale records with both parties, gathered from every row's comparable-sales block."""
    out: dict = {}
    for _lid, _key, doc in rows(con):
        rec = json.loads(doc)
        block = (rec.get("raw") or {}).get("recorded_sales") or {}
        if not block.get("parties_published"):
            continue
        for s in block.get("sales") or ():
            if s.get("parcel_id") and s.get("grantor"):
                k = parcel_key(rec.get("county"), s["parcel_id"], rec.get("state"))
                out.setdefault(k, {})[(s.get("sale_date"), s.get("grantor"))] = s
    return {k: list(v.values()) for k, v in out.items()}


def county_record(rec: dict) -> tuple:
    """(parcel_cache answer, the cache file's date)."""
    county, pid, state = rec.get("county"), rec.get("parcel_id"), rec.get("state")
    if not county or not pid:
        return None, ""
    try:
        got = parcel_cache.lookup_with_tier(county, pid, state)
        age = parcel_cache.cache_age_days(county, state)
    except (ValueError, sqlite3.Error):
        return None, ""
    when = date.fromordinal(TODAY.toordinal() - int(age)).isoformat() if age is not None else ""
    return got, when


def party_mailings(plan: list) -> set:
    """Plan entries whose old owner still holds another parcel that mails to the "new" owner's
    address: the same people under another name. One pass over each county cache."""
    want: dict = {}
    for e in plan:
        want.setdefault((e["county"], e["state"]), []).append(e)
    same = set()
    for (county, state), entries in want.items():
        path = parcel_cache._db_path(county, state)
        if not path.exists():
            continue
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        if "owner_mailing" in {r[1] for r in con.execute("pragma table_info(parcels)")}:
            marks = {e["mailing"]: [] for e in entries if e["mailing"]}
            for pid, owner, mail in con.execute("select id,owner,owner_mailing from parcels"):
                k = _mail(mail)
                if k in marks:
                    marks[k].append((pid, L._party_words(owner)))
            for e in entries:
                if e["new"]["basis"] == L.RECORD_BASES[0] and any(
                        pid != e["pid"] and w & e["claim"] for pid, w in marks.get(e["mailing"], [])):
                    same.add(e["id"])
        con.close()
    return same


def _mail(value) -> str:
    return " ".join(str(value or "").upper().replace(",", " ").split())


def evidence(rec: dict, sales: dict) -> dict | None:
    """The new raw.deed_out block, only when held records say "yes" and the row does not yet."""
    old = (rec.get("raw") or {}).get("deed_out") or {}
    # an applied "yes" with no strength on it is looked at again to get one
    unrated = old.get("basis") in L.RECORD_BASES \
        and (old.get("review") == L.NOT_SCREENED or "proof" not in old)
    if old.get("status") == "yes" and not unrated:
        return None
    county, as_of = county_record(rec)
    new = L.deed_out(rec, county=county, today=TODAY, county_as_of=as_of,
                     sales=sales.get(parcel_key(rec.get("county"), rec.get("parcel_id"),
                                                rec.get("state"))))
    return new if new and new["status"] == "yes" else None


def build(a) -> int:
    parcel_cache.CACHE_DIR = Path(a.data_dir) / "parcel_cache"
    con = sqlite3.connect(f"file:{a.db}?mode=ro", uri=True, timeout=60)
    sales = sales_index(con)
    out = Path(a.plan or ROOT / "data" / "plans" / f"deed_out_records_plan_{TODAY}.jsonl")
    out.parent.mkdir(parents=True, exist_ok=True)
    counts: Counter = Counter()
    found = []
    for lid, key, doc in rows(con):
        rec = json.loads(doc)
        new = evidence(rec, sales)
        if not new:
            continue
        hit = (county_record(rec)[0] or (None, None))[0] or {}
        found.append({"id": lid, "key": key, "rec": rec, "new": new, "county": rec.get("county"),
                      "state": rec.get("state"), "claim": L._claim_names(rec),
                      "pid": parcel_cache._norm_id(rec.get("parcel_id") or ""),
                      "mailing": _mail(hit.get("owner_mailing"))})
    same = party_mailings(found)
    hold = {int(x) for x in a.review_ids.split(",") if x.strip()}
    with open(out, "w") as f:
        for e in found:
            lid, key, rec, new = e["id"], e["key"], e["rec"], e["new"]
            if lid in same:
                counts["held back: old owner's other parcel mails to the new owner"] += 1
                continue
            raw = rec.get("raw") or {}
            if lid in hold:
                new = {**new, "proof": "review", "review": "held by hand after review"}
            counts["rows to mark yes"] += 1
            counts[f"proof: {new.get('proof')}"] += 1
            counts["HOT/WARM"] += L.hot_warm(raw)
            counts[f"basis: {new['basis']}"] += 1
            counts[f"county: {rec.get('county')} {rec.get('state')}"] += 1
            counts[f"was: {(raw.get('deed_out') or {}).get('status')}"] += 1
            f.write(json.dumps({"id": lid, "key": key, "new": new, "old": raw.get("deed_out")}) + "\n")
    if a.ids_out:
        Path(a.ids_out).write_text(json.dumps([json.loads(line)["id"] for line in open(out)]))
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
    undo_path = ROOT / "data" / "undo" / f"deed_out_records_{datetime.now():%Y%m%dT%H%M%S}.jsonl"
    with board_lock(str(ROOT), owner="deed_out_records", wait=2400, poll=10, exclusive=True):
        con = sqlite3.connect(f"file:{ROOT / 'board.db'}?mode=ro", uri=True, timeout=60)
        patches, done = {}, []
        for e in entries:
            r = con.execute("select dedupe_key,doc from listings where id=?", (e["id"],)).fetchone()
            now = (json.loads(r[1]).get("raw") or {}).get("deed_out") if r else None
            if not r or r[0] != e["key"] or now != (e["new"] if undoing else e["old"]):
                counts["left: row gone or changed"] += 1
                continue
            want = e["old"] if undoing else e["new"]
            patches[e["id"]] = {"_expect_key": e["key"],
                                "raw": {"deed_out": DELETE_RAW_FIELD if want is None else want}}
            done.append(e)
        con.close()
        if patches:
            if not undoing:
                with open(undo_path, "x") as u:
                    u.writelines(json.dumps(e) + "\n" for e in done)
            res = patch_rows_by_id(patches, {"notes": "deed_out_records"}, str(ROOT / "docs"))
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
    ap.add_argument("--ids-out", help="also write the plan's row ids here, for score_board_streaming --only-ids")
    ap.add_argument("--review-ids", default="", help="row ids to mark for review, not strong proof")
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
