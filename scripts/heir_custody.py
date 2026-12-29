#!/usr/bin/env python3
"""R35: search every recorded heir candidate against the county jail rosters already held
(data/jail_roster_history.db). Locating only, never a score.

A hit needs the same first and last name AND a booking county that is the property's county or
the county of an address on the lead or heir (rule 17). The rosters publish no middle name, no
release date and no state-prison custody, so a hit is "same name, same county, not verified".
raw['heir_custody'] is INTERNAL (publish_internal): it never reaches a published file.

  scripts/heir_custody.py                    # dry run: counts; plan in data/heirs/ (gitignored)
  scripts/heir_custody.py --apply --plan F   # board lock, undo file first, write by row id
  scripts/heir_custody.py --undo FILE

--root DIR reads board.db and data/ from another checkout (dry run only). No network."""
from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
from collections import Counter, defaultdict
from datetime import date, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from foreclosure_scraper import board_db, heirs_store  # noqa: E402
from foreclosure_scraper.jail_roster_history import _norm  # noqa: E402
from foreclosure_scraper.name_normalize import core_tokens, is_entity, person_orderings  # noqa: E402
from foreclosure_scraper.signal_freshness import norm_county, owner_counties  # noqa: E402

KEY = "heir_custody"


def name_key(name: str, source_kind: str) -> tuple[str, str] | None:
    """(LAST, FIRST) of one heir. Tax-roll names are LAST FIRST; notices and obituaries are
    FIRST LAST; a comma settles it either way."""
    if not name or is_entity(name):
        return None
    readings = person_orderings(name)
    if "," not in name and source_kind == "county_record":
        toks = core_tokens(name)
        readings = person_orderings(f"{toks[0]}, {' '.join(toks[1:])}") if len(toks) > 1 else []
    if not readings or not readings[0].given or len(readings[0].given[0]) < 2:
        return None
    return _norm(readings[0].surname), _norm(readings[0].given[0])


def _birth_year(dob: str | None) -> int | None:
    m = re.search(r"(19|20)\d\d", str(dob or ""))
    return int(m.group(0)) if m else None


def load_rosters(path: Path, today: date):
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    held = {(s, norm_county(c)) for s, c in con.execute("select distinct state,county from roster_fetches")}
    by_name = defaultdict(list)
    for state, county, last, first, vendor, seen0, seen1, listed, dob in con.execute(
            "select state,county,last_name,first_name,vendor,first_seen_at,last_seen_at,"
            "currently_listed,last_dob from bookings"):
        year = _birth_year(dob)
        if year and today.year - year < 18:
            continue
        by_name[(state, _norm(last), _norm(first))].append(
            {"county": norm_county(county), "vendor": vendor, "first_seen": seen0[:10],
             "last_seen": seen1[:10], "listed_now": bool(listed)})
    return held, by_name


def search(row: dict, heirs: list[dict], held, by_name, today: date) -> dict | None:
    """The raw['heir_custody'] block for one lead, or None when no heir has a usable name."""
    raw = row.get("raw") or {}
    state = str(row.get("state") or "")
    lead = owner_counties(row.get("county"), state, raw.get("owner_mailing"))
    searched, hits, counties = set(), [], set()
    for h in heirs:
        k = name_key(str(h.get("name") or ""), str(h.get("source_kind") or ""))
        if not k:
            continue
        theirs = lead | owner_counties(row.get("county"), state, {"mailing": h.get("address")})
        counties |= theirs
        searched.add(k)
        for b in by_name.get((state, *k), ()):
            if b["county"] in theirs:
                hits.append({"heir": h.get("name"), "relation": h.get("relation"), **b})
    if not searched:
        return None
    rosters = sorted(c for c in counties if (state, c) in held)
    return {"as_of": today.isoformat(), "heirs_searched": len(searched), "rosters": rosters,
            "status": "county_match" if hits else "none_found" if rosters else "no_roster_held",
            **({"matches": hits, "note": "same name and county; not verified; locating only"}
               if hits else {})}


def _same(a, b) -> bool:
    if a is None or b is None:
        return a is b
    return {k: v for k, v in a.items() if k != "as_of"} == {k: v for k, v in b.items() if k != "as_of"}


def build(root: Path, today: date):
    held, by_name = load_rosters(root / "data" / "jail_roster_history.db", today)
    private = defaultdict(list)
    for rec in heirs_store._read_jsonl_gz(root / "data" / "heirs" / "heir_candidates.jsonl.gz"):
        if rec.get("parcel_id"):
            private[(rec.get("state"), rec.get("county"), rec["parcel_id"])] += rec.get("heir_candidates") or []
    con = sqlite3.connect(f"file:{root / 'board.db'}?mode=ro", uri=True, timeout=60)
    plan, counts, people = [], Counter(), set()
    q = ("select id,dedupe_key,doc from listings where instr(doc,'\"heir_candidates\"')>0 "
         "or instr(doc,'\"heir_custody\"')>0")
    for lid, key, doc in con.execute(q):
        row = json.loads(doc)
        raw = row.get("raw") or {}
        heirs = [h for h in (raw.get("heir_candidates") or []) if isinstance(h, dict)]
        heirs += private.get((row.get("state"), row.get("county"), row.get("parcel_id")), [])
        old = raw.get(KEY)
        new = search(row, heirs, held, by_name, today) if heirs else None
        if new:
            tier = (raw.get("distress_stack") or {}).get("tier")
            hw = "HOT/WARM" if tier in ("HOT", "WARM") else "other"
            counts[f"leads searched ({hw})"] += 1
            counts[f"status: {new['status']} ({hw})"] += 1
            counts["heir names searched (lead x name)"] += new["heirs_searched"]
            for m in new.get("matches") or []:
                people.add((m["heir"], m["county"]))
                counts["matches still on the roster" if m["listed_now"] else "matches no longer listed"] += 1
        elif heirs:
            counts["leads with no searchable heir name (entity, single name)"] += 1
        if not _same(old, new):
            plan.append({"id": lid, "key": key, "new": new, "old": old})
    counts["distinct heir+county pairs matched"] = len(people)
    return plan, counts


def _write(entries, field: str, note: str) -> None:
    from foreclosure_scraper.web_artifact import patch_rows_by_id
    patches = {e["id"]: {"_expect_key": e["key"], "raw": {
        KEY: board_db.DELETE_RAW_FIELD if e[field] is None else e[field]}} for e in entries}
    print(patch_rows_by_id(patches, {"notes": note}, str(ROOT / "docs")))


def _current(entries) -> list:
    con = sqlite3.connect(f"file:{ROOT / 'board.db'}?mode=ro", uri=True, timeout=60)
    out = [e for e in entries
           if (r := con.execute("select dedupe_key from listings where id=?", (e["id"],)).fetchone())
           and r[0] == e["key"]]
    print(f"{len(entries) - len(out):,} plan rows skipped: id no longer holds the same row")
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--plan", metavar="FILE")
    ap.add_argument("--undo", metavar="FILE")
    ap.add_argument("--root", default=str(ROOT))
    ap.add_argument("--today", help="YYYY-MM-DD (default today)")
    a = ap.parse_args()
    root = Path(a.root)
    if (a.apply or a.undo) and root != ROOT:
        ap.error("--root is for a dry run only")
    if a.apply or a.undo:
        if a.apply and not a.plan:
            ap.error("--apply needs --plan FILE (written by the dry run)")
        from foreclosure_scraper.web_artifact import board_lock
        with board_lock(str(ROOT), owner="heir_custody", wait=2400, poll=10):
            if a.undo:
                _write(_current([json.loads(x) for x in open(a.undo)]), "old", "heir_custody undo")
                return 0
            entries = _current([json.loads(x) for x in open(a.plan)])
            (ROOT / "data" / "undo").mkdir(parents=True, exist_ok=True)
            path = ROOT / "data" / "undo" / f"heir_custody_{datetime.now():%Y%m%dT%H%M%S}.jsonl"
            with open(path, "x") as u:
                u.writelines(json.dumps({"id": e["id"], "key": e["key"], "old": e["old"]}) + "\n"
                             for e in entries)
            _write(entries, "new", "heir_custody")
            print(f"{len(entries):,} rows written; undo file: {path}")
        return 0
    today = date.fromisoformat(a.today) if a.today else date.today()
    plan, counts = build(root, today)
    for k, v in sorted(counts.items()):
        print(f"{v:>8,}  {k}")
    (ROOT / "data" / "heirs").mkdir(parents=True, exist_ok=True)
    path = ROOT / "data" / "heirs" / f"heir_custody_plan_{today}.jsonl"
    path.write_text("".join(json.dumps(e) + "\n" for e in plan))
    print(f"{len(plan):,} rows in the plan: {path}")
    print("dry run: board not written")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
