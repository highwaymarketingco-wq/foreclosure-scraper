#!/usr/bin/env python3
"""Remove values a row took from ANOTHER property's record (substring / keyword street match).

Only what the row itself still shows to be mismatched is touched:
  comps    a comp record on the row whose street passes the old substring test but is not the
           row's property, and whose values the row carries. A field is removed only for the
           sqft marked 'comp_backfill', or when two of sqft / year built / lot size agree.
  code     raw['code_enforcement'] list entries that state another address.
  zillow   raw['zillow'] whose property URL is another address, and fields equal to it.
  phone    a voter-file phone matched by house number + the first letters of the street, where
           the voter's street is another street than both the row's and the owner's mailing one.
A cut-off or differently written street is never removed; it goes to --review-file.
Matchers that stored no record address (county GIS resolver, assessor cards, condition by
address, permits, dict-shaped code_enforcement) cannot be checked here and are not touched.

Dry run (default, read only):
    python scripts/repair_mismatched_street_fills.py --db board.db --voter-dir data/ncvoter
Apply (takes the board lock of --board-repo, writes the undo file first):
    BOARD_DB=<board.db> python scripts/repair_mismatched_street_fills.py --apply \
        --db <board.db> --board-repo <checkout> --voter-dir <dir> --undo-file <new file>
Undo:
    BOARD_DB=<board.db> python scripts/repair_mismatched_street_fills.py --restore <undo file> \
        --board-repo <checkout>
Prints counts only.
"""
from __future__ import annotations

import argparse
import csv
import json
import re
import sqlite3
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from foreclosure_scraper.situs_match import (  # noqa: E402
    exact_house_street, street_key, street_relation)

FIELDS = (("living_sqft", "sqft"), ("bedrooms", "beds"), ("bathrooms", "baths"),
          ("year_built", "year_built"), ("lot_size_sqft", "lot_sqft"))
DISTINCT = {"living_sqft", "year_built", "lot_size_sqft"}
_SLUG = re.compile(r"/homedetails/([^/]+)/\d+_zpid")


def _same_number(a, b) -> bool:
    try:
        return float(a) == float(b) and float(a) != 0
    except (TypeError, ValueError):
        return False


def _raw(row: dict) -> dict:
    return row["raw"] if isinstance(row.get("raw"), dict) else {}


def relation(a: str, b: str, city=None, suffix_is_proof: bool = True) -> str:
    return street_relation(a, b, city=city, suffix_is_proof=suffix_is_proof)


def proven_other_street(a: str, b: str, city=None) -> bool:
    """True only when the two addresses cannot be one property; a cut-off or differently
    written street is not proof."""
    return relation(a, b, city) == "other"


def _note(review: list | None, counts: Counter, kind: str, why: str, row: dict, source: str) -> None:
    counts[f"review: {kind}: {why}"] += 1
    if review is not None:
        review.append({"id": row.get("_id"), "kind": kind, "why": why,
                       "row_street": row.get("street_address"), "source_street": source})


def plan_comps(row: dict, counts: Counter, review: list | None = None) -> set:
    """Fields of `row` that came from a comp record of another property."""
    raw = _raw(row)
    marked = raw.get("sqft_source") == "comp_backfill"
    street = str(row.get("street_address") or "").strip().lower()
    comps = [c for c in raw.get("comps") or [] if isinstance(c, dict)]
    if marked:
        counts["marked rows"] += 1
    if not street:
        return set()
    mine, other, unsure = [], [], []
    for c in comps:
        s = str(c.get("address") or "").strip().lower()
        if not s or not (s == street or s in street or street in s):
            continue
        # street only: the same street under another ZIP is not proof of another property
        rel = "same" if s == street else relation(street, s, row.get("city"))
        {"same": mine, "other": other, "ambiguous": unsure}[rel].append(c)
    cama = raw.get("cama") if isinstance(raw.get("cama"), dict) else {}

    def taken(c: dict, keep: list) -> set:
        eq = {f for f, k in FIELDS if _same_number(row.get(f), c.get(k))}
        eq -= {f for f, k in FIELDS if any(_same_number(row.get(f), m.get(k)) for m in keep)}
        eq -= {f for f, k in FIELDS if _same_number(row.get(f), cama.get(f) or cama.get(k))}
        return eq if (marked and "living_sqft" in eq) or len(eq & DISTINCT) >= 2 else set()

    drop: set = set()
    for c in other:
        drop |= taken(c, mine + unsure)
    for c in unsure:
        if taken(c, mine):
            _note(review, counts, "comps", "cut-off or differently written street", row,
                  str(c.get("address")))
            break
    if marked:
        if "living_sqft" in drop:
            counts["marked rows: from another property"] += 1
        elif any(_same_number(row.get("living_sqft"), m.get("sqft")) for m in mine):
            counts["marked rows: record is the row's own"] += 1
        else:
            counts["marked rows: source record not held (left as is)"] += 1
    return drop


def plan_row(row: dict, counts: Counter, review: list | None = None) -> tuple[dict, dict]:
    """(top-level field -> None, raw key -> new value or None to delete) for one row."""
    top: dict = {}
    rawp: dict = {}
    raw = _raw(row)
    street = str(row.get("street_address") or "").strip()

    if raw.get("comps"):
        drop = plan_comps(row, counts, review)
        if drop:
            counts["comps: rows"] += 1
            for f in drop:
                top[f] = None
                counts[f"comps: {f}"] += 1
            if "living_sqft" in drop and raw.get("sqft_source") == "comp_backfill":
                rawp["sqft_source"] = None
                rawp["living_sqft_estimated"] = None
    elif raw.get("sqft_source") == "comp_backfill":
        counts["marked rows"] += 1
        counts["marked rows: source record not held (left as is)"] += 1

    ce = raw.get("code_enforcement")
    if isinstance(ce, list) and street:
        keep = []
        for v in ce:
            rel = "same"
            if isinstance(v, dict) and v.get("address"):
                rel = relation(street, v["address"], row.get("city"))
            if rel == "ambiguous":
                _note(review, counts, "code", "cut-off or differently written street", row,
                      str(v["address"]))
            if rel != "other":
                keep.append(v)
        if len(keep) != len(ce):
            rawp["code_enforcement"] = keep or None
            counts["code: rows"] += 1
            counts["code: cases removed"] += len(ce) - len(keep)

    z = raw.get("zillow")
    m = _SLUG.search(str(z.get("detail_url") or "")) if isinstance(z, dict) else None
    if m and street:
        slug = m.group(1).replace("-", " ")
        if not exact_house_street(street, slug, city=row.get("city")):
            # only a different HOUSE NUMBER proves another property: the slug has no commas,
            # so a street spelled with its city can fail the whole-name test on its own
            a, b = re.match(r"\s*(\d+)\s", street + " "), re.match(r"(\d+)\s", slug)
            if a and b and a.group(1) != b.group(1):
                rawp["zillow"] = None
                counts["zillow: rows"] += 1
                for f, k in (("bedrooms", "bedrooms"), ("bathrooms", "bathrooms"),
                             ("living_sqft", "living_sqft"), ("year_built", "year_built"),
                             ("lot_size_sqft", "lot_size_sqft"), ("market_value", "zestimate")):
                    if _same_number(row.get(f), z.get(k)):
                        top[f] = None
                        counts[f"zillow: {f}"] += 1
            else:
                counts["zillow: street differs, not judged"] += 1
    return top, rawp


# ---- voter-file phones ----------------------------------------------------------------

def phone_candidate(row: dict):
    op = _raw(row).get("owner_phone")
    if not (isinstance(op, dict) and op.get("source") == "ncsbe_voter"
            and str(op.get("match") or "") in ("name+address", "fuzzy:soundex+addr")):
        return None
    phone = re.sub(r"\D", "", str(op.get("phone") or ""))
    last = str(op.get("matched_name") or "").split(",")[0].strip().upper()
    if len(phone) != 10 or not row.get("street_address"):
        return None
    return phone, last


def _loose(address: str):
    """The key the old match used: house number + 6 letters of the first street word."""
    m = re.match(r"\s*(\d+)\s+(.+)", str(address or "").upper())
    if not m:
        return None
    toks = [t for t in re.split(r"[\s.,]+", m.group(2))
            if t and t not in ("N", "S", "E", "W", "NE", "NW", "SE", "SW",
                               "NORTH", "SOUTH", "EAST", "WEST")]
    return (m.group(1), toks[0][:6]) if toks else None


def voter_streets(voter_dir: Path, phones: set) -> dict:
    """phone -> [(surname, residential street)] from the NC voter files, wanted phones only."""
    out: dict = {}
    for f in sorted(voter_dir.glob("ncvoter*.txt")):
        with open(f, encoding="latin-1") as fh:
            reader = csv.reader(fh, delimiter="\t")
            next(reader, None)
            for r in reader:
                if len(r) < 24:
                    continue
                phone = re.sub(r"\D", "", r[23] or "")
                if phone in phones:
                    out.setdefault(phone, []).append((r[4].strip().upper(), " ".join(r[12].split())))
    return out


def mailing_streets(row: dict) -> list:
    """The owner mailing addresses on the row that name a house (not a PO box or placeholder)."""
    raw = _raw(row)
    out = []
    candidates = raw.get("owner_mailing_candidates")
    for block in [raw.get("owner_mailing"), *(candidates if isinstance(candidates, list) else [])]:
        text = block.get("mailing") or block.get("address") if isinstance(block, dict) else block
        text = str(text or "").strip()
        if street_key(text) and "UNKNOWN" not in text.upper():
            out.append(text)
    return out


def judge_phone(street: str, city, last: str, records: list, mailing: list) -> tuple[str, str, str]:
    """('remove' | 'keep' | 'review', why, voter street) for a phone taken from a voter record.
    Removed only when every such voter's street is another street than BOTH the property and
    the owner mailing street."""
    mine = [s for l, s in records if not last or l == last]
    key = _loose(street)
    if not mine or not key or not any(_loose(s) == key for s in mine):
        return "keep", "not from the loose street match", ""
    # a phone follows the person: "ST" for "RD" on the same name is a spelling, not a move
    here = [relation(street, s, city, suffix_is_proof=False) for s in mine]
    if "same" in here:
        return "keep", "a voter lives at the property street", ""
    post = [relation(m, s, suffix_is_proof=False) for m in mailing for s in mine]
    if "same" in post:
        return "keep", "a voter lives at the mailing street", ""
    if "ambiguous" in here:
        return "review", "voter street may be the property street written differently", mine[0]
    if "ambiguous" in post:
        return "review", "voter street may be the mailing street written differently", mine[0]
    if not mailing:
        return "review", "no mailing street to check against", mine[0]
    return "remove", "voter street differs from property and mailing", mine[0]


def phone_is_mismatched(street: str, city, last: str, records: list, mailing: list) -> bool:
    return judge_phone(street, city, last, records, mailing)[0] == "remove"


# ---- scan / write ----------------------------------------------------------------------

def scan(db: Path, voter_dir: Path | None, counts: Counter, ids: list | None = None,
         review: list | None = None) -> dict:
    """id -> (dedupe_key, row, top, rawp). Read only."""
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    plans: dict = {}
    phones: dict = {}
    if ids is None:
        cursor = conn.execute("SELECT id, dedupe_key, doc FROM listings")
    else:
        cursor = (conn.execute("SELECT id, dedupe_key, doc FROM listings WHERE id=?", (i,)).fetchone()
                  for i in ids)
    for found in cursor:
        if not found:
            continue
        lid, key, doc = found
        if not ('"comps"' in doc or '"code_enforcement"' in doc or '"zillow"' in doc
                or "ncsbe_voter" in doc or "comp_backfill" in doc):
            continue
        row = json.loads(doc)
        row["_id"] = lid
        top, rawp = plan_row(row, counts, review)
        if top or rawp:
            plans[lid] = (key, row, top, rawp)
        cand = phone_candidate(row)
        if cand:
            phones[lid] = (key, row, *cand)
    conn.close()
    counts["phone: voter-matched rows"] = len(phones)
    if phones and voter_dir and any(voter_dir.glob("ncvoter*.txt")):
        records = voter_streets(voter_dir, {p for _, _, p, _ in phones.values()})
        for lid, (key, row, phone, last) in phones.items():
            verdict, why, source = judge_phone(row["street_address"], row.get("city"), last,
                                               records.get(phone, []), mailing_streets(row))
            if verdict == "remove":
                plan = plans.setdefault(lid, (key, row, {}, {}))
                plan[3]["owner_phone"] = None
                counts["phone: removed (" + why + ")"] += 1
            elif verdict == "review":
                _note(review, counts, "phone", why, row, source)
            elif why != "not from the loose street match":
                counts["phone: kept (" + why + ")"] += 1
    elif phones:
        counts["phone: NOT CHECKED (no voter files)"] = len(phones)
    return plans


def undo_record(lid: int, key: str, row: dict, top: dict, rawp: dict) -> dict:
    raw = _raw(row)
    return {"id": lid, "dedupe_key": key, "top": {f: row.get(f) for f in top},
            "raw": {k: ({"v": raw[k]} if k in raw else None) for k in rawp}}


def write(patches: dict) -> dict:
    from foreclosure_scraper import board_db
    return board_db.patch_rows_by_id(patches, {"notes": "repair_mismatched_street_fills"})


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--db", type=Path)
    ap.add_argument("--voter-dir", type=Path)
    ap.add_argument("--board-repo", type=Path, help="checkout whose board lock to take")
    ap.add_argument("--undo-file", type=Path)
    ap.add_argument("--review-file", type=Path,
                    help="write the ambiguous cases here (holds addresses; never commit)")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--restore", type=Path, help="undo file of an earlier --apply")
    args = ap.parse_args()

    if args.apply or args.restore:
        from foreclosure_scraper import board_db
        from foreclosure_scraper.web_artifact import board_lock
        if not args.board_repo or board_db.db_path() is None:
            ap.error("writing needs --board-repo and BOARD_DB")
        if args.db and args.db.resolve() != board_db.db_path().resolve():
            ap.error("--db and BOARD_DB differ")

    if args.restore:
        patches = {}
        for line in args.restore.read_text().splitlines():
            u = json.loads(line)
            raw = {k: (board_db.DELETE_RAW_FIELD if v is None else v["v"])
                   for k, v in u["raw"].items()}
            patches[u["id"]] = {"_expect_key": u["dedupe_key"], "raw": raw, **u["top"]}
        with board_lock(args.board_repo, owner="repair_street_fills_undo"):
            print(write(patches))
        return 0

    if not args.db:
        ap.error("--db is required")
    counts: Counter = Counter()
    review: list = []
    plans = scan(args.db, args.voter_dir, counts, review=review)
    if args.review_file:
        args.review_file.write_text("".join(json.dumps(r) + "\n" for r in review))
    for k in sorted(counts):
        print(f"{k}: {counts[k]:,}")
    print(f"rows to repair: {len(plans):,}")
    if not args.apply:
        print("dry run: nothing written")
        return 0
    if not args.undo_file or args.undo_file.exists():
        ap.error("--apply needs a new --undo-file")

    with board_lock(args.board_repo, owner="repair_street_fills"):
        # re-read the planned rows under the lock: a row changed since the scan is re-judged
        plans = scan(args.db, args.voter_dir, Counter(), ids=list(plans))
        with open(args.undo_file, "x") as fh:
            for lid, plan in plans.items():
                fh.write(json.dumps(undo_record(lid, *plan)) + "\n")
        patches = {}
        for lid, (key, _row, top, rawp) in plans.items():
            raw = {k: (board_db.DELETE_RAW_FIELD if v is None else v) for k, v in rawp.items()}
            patches[lid] = {"_expect_key": key, "raw": raw, **top}
        print(write(patches))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
