#!/usr/bin/env python3
"""R23 + R26: owner record, open mortgage, lien screen, recorded memorandum, missing owners, and
SC company status copied from a row with the identical company name (R27).

Held data only (board.db raw{} and data/parcel_cache), no network. Dry run by default.

  scripts/apply_owner_lien_fields.py                    # dry run: counts + plan in data/
  scripts/apply_owner_lien_fields.py --apply --plan F   # board lock, undo file, write by row id
  scripts/apply_owner_lien_fields.py --undo FILE

Scope: every HOT/WARM row gets raw.owner_record, raw.open_mortgage and raw.lien_screen. Other
rows get them only when there is something to say (names disagree, estate named, open mortgage,
government lien, memorandum, owner filled here) so the board does not grow by 1M blocks.
--root DIR reads another checkout (dry run only). Nothing is scored here.
"""
from __future__ import annotations

import argparse
import csv
import gzip
import json
import re
import sqlite3
import sys
from collections import Counter
from datetime import date, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from foreclosure_scraper import owner_lien_fields as olf, parcel_cache  # noqa: E402

KEYS = ("owner_record", "owner_record_suit", "open_mortgage", "lien_screen", "recorded_interest",
        "owner_name_source", "owner_name_as_of")
BATCH = 5000
_HOUSE = re.compile(r"\s*(\d+)\b")


def _ro(root: Path):
    return sqlite3.connect(f"file:{root / 'board.db'}?mode=ro", uri=True, timeout=60)


def _house(a) -> int:
    m = _HOUSE.match(str(a or ""))
    return int(m.group(1)) if m else 0


def fill_owner(row: dict, counts: Counter) -> tuple[str, str] | None:
    """(owner, cache file date) from the row's own parcel id, or None."""
    raw = row.get("raw") or {}
    if raw.get("owner_name_unverified") or raw.get("owner_mismatch"):
        counts["no owner: deliberately withheld earlier, left alone"] += 1
        return None
    county, pid, state = row.get("county"), row.get("parcel_id"), row.get("state")
    if not (county and pid):
        counts["no owner: no county or parcel id"] += 1
        return None
    hit = parcel_cache.lookup(county, pid, state)
    owner = str((hit or {}).get("owner") or "").strip()
    if not owner:
        counts["no owner: parcel not in cache or no owner there"] += 1
        return None
    a, b = _house(row.get("street_address")), _house(hit.get("address"))
    if a and b and a != b:
        counts["no owner: house number disagrees with the cache parcel"] += 1
        return None
    age = parcel_cache.cache_age_days(county, state)
    as_of = date.fromordinal(date.today().toordinal() - int(age or 0)).isoformat()
    return owner, as_of


def _name(s) -> str:
    return re.sub(r"[^A-Z0-9]", "", str(s or "").upper())


def held_sos(con) -> dict[str, dict]:
    """SC company status already on the board, by exact name. A name with two different
    answers is left out. No fetch: the Secretary of State lookup itself needs a CAPTCHA."""
    seen: dict[str, dict] = {}
    for (doc,) in con.execute("select doc from listings where state='SC' and instr(doc,'sc_sos_entity')>0"):
        row = json.loads(doc)
        b = (row.get("raw") or {}).get("sc_sos_entity")
        k = _name(row.get("owner_name"))
        if not (k and isinstance(b, dict)):
            continue
        if k in seen and (seen[k] is None or seen[k].get("status") != b.get("status")):
            seen[k] = None
        else:
            seen[k] = b
    return {k: v for k, v in seen.items() if v}


def plan_row(row: dict, today: date, counts: Counter, sos: dict | None = None):
    """(patch, old) or None."""
    raw = row.get("raw") if isinstance(row.get("raw"), dict) else {}
    row["raw"] = raw
    orig = dict(raw)
    tier = ((raw.get("distress_stack") or {}).get("tier"))
    hw = tier in ("HOT", "WARM")
    top, newraw = {}, {}
    old_top = {}
    if not str(row.get("owner_name") or "").strip():
        counts["rows with no owner"] += 1
        got = fill_owner(row, counts)
        if got:
            old_top["owner_name"] = row.get("owner_name")
            top["owner_name"] = row["owner_name"] = got[0]
            newraw["owner_name_source"] = "parcel_cache_parcel_id"
            newraw["owner_name_as_of"] = raw["owner_name_as_of"] = got[1]
            counts["owners filled from the row's own parcel"] += 1
    rec = olf.owner_record(row)
    if rec and (hw or rec["mismatch"] or rec["estate_named"] or "owner_name" in top):
        newraw["owner_record"] = rec
        counts[f"owner_record class {rec['class']}"] += 1
        counts["owner_record names disagree"] += bool(rec["mismatch"])
    suit = olf.suit_names(row)
    if suit and hw:
        newraw["owner_record_suit"] = suit
    om = olf.open_mortgage(row)
    if hw or om["state"] != "unknown":
        newraw["open_mortgage"] = om
        counts[f"open_mortgage {om['state']}" + (" (HOT/WARM)" if hw else "")] += 1
    ls = olf.lien_screen(row, today)
    if hw or ls.get("government"):
        newraw["lien_screen"] = ls
        counts["rows with a government lien"] += bool(ls.get("government"))
    ri = olf.recorded_interest(row)
    if ri:
        newraw["recorded_interest"] = ri
        counts["rows with a recorded memorandum/option on the parcel"] += 1
    if (sos and row.get("state") == "SC" and orig.get("entity_type") == "entity"
            and not orig.get("sc_sos_entity")):
        hit = sos.get(_name(row.get("owner_name")))
        if hit:
            newraw["sc_sos_entity"] = {**hit, "reused_from": "identical name on another row"}
            counts["SC company status reused from an identical name"] += 1
    newraw = {k: v for k, v in newraw.items() if orig.get(k) != v}
    if not newraw and not top:
        return None
    old = {"raw": {k: orig.get(k) for k in newraw}, **old_top}
    return {**top, "raw": newraw}, old


def dry_run(root: Path, out: Path, today: date) -> int:
    parcel_cache.CACHE_DIR = root / "data" / "parcel_cache"
    counts: Counter = Counter()
    out.mkdir(parents=True, exist_ok=True)
    path = out / f"owner_lien_plan_{today}.jsonl.gz"
    mism = out / f"owner_name_mismatch_{today}.csv"
    n = 0
    sos = held_sos(_ro(root))
    with gzip.open(path, "wt") as fo, open(mism, "w", newline="") as mf:
        w = csv.writer(mf)
        w.writerow(["row_id", "county", "state", "parcel_id", "why", "names"])
        for lid, key, doc in _ro(root).execute("select id,dedupe_key,doc from listings"):
            row = json.loads(doc)
            flagged = (row.get("raw") or {}).get("owner_mismatch")
            try:
                got = plan_row(row, today, counts, sos)
            except Exception as exc:  # noqa: BLE001
                counts[f"rows not read: {type(exc).__name__}"] += 1
                continue
            rec = olf.owner_record(row) if (flagged or got) else None
            if flagged or (rec and rec["mismatch"]):
                w.writerow([lid, row.get("county"), row.get("state"), row.get("parcel_id"),
                            "court defendant vs snapped parcel" if flagged else "sources disagree",
                            json.dumps(flagged or [(e["source"], e["name"]) for e in rec["by_source"]])])
                counts["mismatch list rows"] += 1
            if got:
                fo.write(json.dumps({"id": lid, "key": key, "new": got[0], "old": got[1]}) + "\n")
                n += 1
    for k, v in sorted(counts.items()):
        print(f"{v:>9,}  {k}")
    print(f"{n:,} rows in the plan: {path}\nmismatch list: {mism}\ndry run: board not written")
    return 0


def _entries(path):
    with (gzip.open(path, "rt") if str(path).endswith(".gz") else open(path)) as f:
        for line in f:
            yield json.loads(line)


def recheck(e: dict, row: dict) -> Counter:
    """Apply-time guard: drop what the row has gained or been flagged for since the plan, and
    take the undo values from the row as it is now."""
    n: Counter = Counter()
    raw = row.get("raw") if isinstance(row.get("raw"), dict) else {}
    new, old = e["new"], e["old"]
    if "owner_name" in new and (str(row.get("owner_name") or "").strip()
                                or raw.get("owner_name_unverified") or raw.get("owner_mismatch")):
        new.pop("owner_name")
        old.pop("owner_name", None)
        # the owner record was built from the name being withheld
        for k in ("owner_name_source", "owner_name_as_of", "owner_record"):
            new["raw"].pop(k, None)
        n["owner fill skipped"] += 1
    if "sc_sos_entity" in new["raw"] and raw.get("sc_sos_entity"):
        new["raw"].pop("sc_sos_entity")
        n["company status skipped"] += 1
    if "owner_name" in new:
        old["owner_name"] = row.get("owner_name")
    e["old"] = {**old, "raw": {k: raw.get(k) for k in new["raw"]}}
    return n


def _write(path, undo_fh=None, *, undo=False) -> Counter:
    """Apply (or undo) a plan in BATCH-sized transactions, undo lines written first."""
    from foreclosure_scraper.board_db import DELETE_RAW_FIELD
    from foreclosure_scraper.web_artifact import patch_rows_by_id
    total: Counter = Counter()

    def flush(batch):
        if not batch:
            return
        if undo_fh:
            undo_fh.writelines(json.dumps(e) + "\n" for e in batch.values())
            undo_fh.flush()
        patches = {}
        for lid, e in batch.items():
            src = e["old"] if undo else e["new"]
            u = {"_expect_key": e["key"], **{k: v for k, v in src.items() if k != "raw"}}
            u["raw"] = {k: (DELETE_RAW_FIELD if undo and v is None else v)
                        for k, v in src["raw"].items()}
            patches[lid] = u
        st = patch_rows_by_id(patches, {"notes": "owner and lien fields"}, str(ROOT / "docs"))
        for k in ("applied", "stale", "not_found"):
            total[k] += st[k]

    batch: dict = {}
    ro = None if undo else _ro(ROOT)
    for e in _entries(path):
        if ro is not None:
            r = ro.execute("select doc from listings where id=?", (e["id"],)).fetchone()
            if r:
                total.update(recheck(e, json.loads(r[0])))
                if not e["new"]["raw"] and len(e["new"]) == 1:
                    continue
        batch[e["id"]] = e
        if len(batch) >= BATCH:
            flush(batch)
            batch = {}
    flush(batch)
    return total


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--plan", metavar="FILE")
    ap.add_argument("--undo", metavar="FILE")
    ap.add_argument("--root", default=str(ROOT))
    ap.add_argument("--out", metavar="DIR", default=str(ROOT / "data"))
    ap.add_argument("--today")
    a = ap.parse_args()
    root = Path(a.root)
    today = date.fromisoformat(a.today) if a.today else date.today()
    if not (a.apply or a.undo):
        return dry_run(root, Path(a.out), today)
    if root != ROOT:
        ap.error("--root is for a dry run only")
    if a.apply and not a.plan:
        ap.error("--apply needs --plan FILE (written by the dry run)")
    from foreclosure_scraper.web_artifact import board_lock
    with board_lock(str(ROOT), owner="owner_lien_fields", wait=2400, poll=10, exclusive=True):
        if a.undo:
            print(dict(_write(a.undo, undo=True)))
            return 0
        (ROOT / "data" / "undo").mkdir(parents=True, exist_ok=True)
        undo = ROOT / "data" / "undo" / f"owner_lien_{datetime.now():%Y%m%dT%H%M%S}.jsonl.gz"
        with gzip.open(undo, "xt") as fh:
            stats = _write(a.plan, fh)
        print(dict(stats), f"\nundo file: {undo}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
