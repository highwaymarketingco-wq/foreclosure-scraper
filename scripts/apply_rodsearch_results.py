#!/usr/bin/env python3
"""Apply the deed-office owner-name search results (rodsearch.py, data/rodsearch_2026-12-30) to the board.

DRY RUN by default: board.db is opened mode=ro and nothing is written.
  --apply            take the board lock, write the undo file, then write by row id (key checked).
  --undo FILE        reverse an apply (only rows still holding what it wrote).

What is written (raw only; tier, call_ready and identity fields are never touched):
  rod_candidates     the name search (never published). `truncated` when the office cut the list;
                     then the mortgage counts are None so nothing reads as "none found".
  rod_unconfirmed    the small "not confirmed for this parcel" marker (same as every name search).
  rod                ONLY a deed on which the row's owner is the buyer and which is the property's
                     own: book/page equal the row's parcel deed reference, or the deed carries the
                     row's parcel number. This is the only verified part.
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import re
import sys
from collections import Counter
from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE / "src"))
from foreclosure_scraper import board_db  # noqa: E402
from foreclosure_scraper.enrichment_generic_rod import _EMPTY, _name_parts  # noqa: E402
from foreclosure_scraper.owner_lien_fields import CAND_CAP, open_mortgage  # noqa: E402
from foreclosure_scraper.rod.classify import _MORTGAGE, classify_rod_docs  # noqa: E402
from foreclosure_scraper import rod_binding as rb  # noqa: E402

KEYS = ("rod_candidates", "rod_unconfirmed", "rod")
PARCEL_BOUND_BY = "the deed carries the row's parcel number"
NAME = "apply_rodsearch"
MAX_DOCS = 80                 # rodsearch.py asked for at most this many: a full list was cut
_NOT_NAMES = frozenset("ESTATE EST ETAL ET AL UX HEIRS HEIR TRUSTEE TRUSTEES TR REV REVOCABLE LIVING TRUST "
                       "JR SR II III IV PR DEC DECD DECEASED LIFE THE OF AND".split())


def clean(owner):
    """The name exactly as rodsearch.py asked for it (first person, no estate/tenancy tails)."""
    s = re.split(r"\s*(?:&|;|/|\bAND\b)\s*", str(owner or "").strip(), flags=re.I)[0]
    s = re.sub(r"\b(HEIRS?|ET\s*AL|ETAL|ET\s*UX|ETUX|LIFE ESTATE|TRUSTEES?)\b\.?", " ", s, flags=re.I)
    return " ".join(s.split()).strip(" ,")


def name_tokens(name) -> list[str]:
    """The person or company named, in order: without a care-of name, suffixes or estate words."""
    s = re.split(r"\bC\s*/\s*O\b|%", str(name or "").upper())[0]
    return [w for w in re.sub(r"[^A-Z0-9 ]", " ", s).split() if w not in _NOT_NAMES]


def _same(a: str, b: str) -> bool:
    return a == b or (1 in (len(a), len(b)) and a[0] == b[0])


def is_person(owner, parties) -> bool:
    """Is the row's owner (first person) one of `parties`? A shared surname is not enough: the first
    two name words must both be there, and a middle name must not contradict when both have one."""
    own = name_tokens(clean(re.split(r"\bC\s*/\s*O\b", str(owner or ""), flags=re.I)[0]))
    if not own:
        return False
    for party in str(parties or "").split(";"):
        left = name_tokens(party)
        hit = []
        for w in own[:2]:
            m = next((x for x in left if x == w), None) or next((x for x in left if _same(w, x)), None)
            if m:
                left.remove(m)
                hit.append(m)
        if len(hit) == len(own[:2]) and (len(own) < 3 or len(name_tokens(party)) != 3
                                          or any(_same(own[2], x) for x in left)):
            return True
    return False


def conveyed_away(docs, owner, parcel: str, refs: set) -> bool:
    """A deed in the same results, on this parcel number, by which the owner passed it on after the
    latest deed that gave it to them."""
    if len(parcel) < 6:
        return False
    got, gone = datetime.min, None
    for d in docs:
        if not is_deed(d):
            continue
        on = alnum(d.get("parcel_id")) == parcel
        rd = when(d.get("recorded_date")) or datetime.min
        if is_person(owner, d.get("grantee")):
            if on or rb.book_page(d.get("book"), d.get("page")) in refs:
                got = max(got, rd)
        elif on and is_person(owner, d.get("grantor")):
            gone = rd if gone is None else max(gone, rd)
    return gone is not None and gone >= got


def alnum(x):
    return re.sub(r"[^0-9A-Z]", "", str(x or "").upper())


def county_key(c):
    return str(c or "").replace(" County", "").strip().casefold()


def when(v):
    """Recorded date, or None for the offices' placeholders (9998-01-01) and the far future."""
    try:
        d = datetime.fromisoformat(str(v).replace("Z", "")).replace(tzinfo=None)
    except ValueError:
        return None
    return d if 1700 < d.year <= date.today().year else None


def load_results(folder: Path) -> list[dict]:
    """One record per (key, parcel, owner, deed ref): the newest 'ok' answer."""
    out = {}
    for f in sorted(glob.glob(str(folder / "*" / "out" / "*.jsonl"))):
        for line in open(f):
            try:
                r = json.loads(line)
            except ValueError:
                continue
            if r.get("status") != "ok":
                continue
            k = (r["key"], r.get("parcel"), r.get("owner"), json.dumps(r.get("ref")))
            if k not in out or str(r.get("fetched_at")) > str(out[k].get("fetched_at")):
                out[k] = r
    return list(out.values())


def is_deed(d: dict) -> bool:
    """A conveyance. Books are often numbered per type, so a mortgage at the same book and page is
    a different instrument and must not bind."""
    t = str(d.get("doc_type") or "").upper()
    kind = (d.get("raw") or {}).get("kind")
    if _MORTGAGE.search(t) or re.search(r"SATIS|RELEASE|CANCEL|ASSIGN|LIEN|EASE|PLAT|POWER|TRUSTEE'?S? OF"
                                        r"|RIGHT.OF.WAY|R\s*/\s*W", t):
        return False
    return kind == "deed" or bool(re.search(r"\bDEED\b|\bDIST|^(WD|QCD)\b", t))


def build_patch(raw: dict, row_parcel, owner, rec: dict, today: date | None = None):
    """(raw patch, info) for one row and one search record, or (None, why)."""
    name = clean(owner)
    last, first = _name_parts(name)
    if not last:
        return None, "held: owner name cannot be split"
    mine = [d for d in rec.get("docs") or []
            if last.upper() in f"{d.get('grantor') or ''} {d.get('grantee') or ''}".upper()
            and first.upper() in f"{d.get('grantor') or ''} {d.get('grantee') or ''}".upper()]
    truncated = bool(rec.get("truncated")) or len(rec.get("docs") or []) >= MAX_DOCS
    refs, parcel = rb.row_deed_refs(raw), alnum(row_parcel)
    if conveyed_away(rec.get("docs") or [], owner, parcel, refs):
        return None, "held: a later deed in the results conveys this parcel away from the row owner"
    if mine:
        objs = [SimpleNamespace(**{**d, "recorded_date": when(d.get("recorded_date"))}) for d in mine]
        summ = classify_rod_docs(objs, "generic_rod")
    elif truncated:
        return None, "held: list cut short and nothing on it names the owner"
    else:
        summ = {**_EMPTY, "instruments": [], "kinds": {}, "screened_none_found": True}
    summ.update({"fetched_at": rec.get("fetched_at"), "platform": rec.get("module")})
    # a type we cannot read may be a mortgage: then no count may say there is none
    # (a blank type with no grantee cannot be a deed of trust: those are plat and old index entries)
    unread = any((not str(d.get("doc_type") or "").strip() and d.get("grantee"))
                 or str(d.get("doc_type")).strip().upper() == "TRUST"
                 or ((d.get("raw") or {}).get("kind") in ("deed_of_trust", "mortgage")
                     and not _MORTGAGE.search(str(d.get("doc_type")))) for d in mine)
    if truncated:
        summ["truncated"] = True
    # a mortgage in this search that the name match missed (a hyphen, a leading "The"): say nothing
    missed = any(d not in mine and (_MORTGAGE.search(str(d.get("doc_type")))
                                    or (d.get("raw") or {}).get("kind") in ("deed_of_trust", "mortgage"))
                 and "SAT" not in str(d.get("doc_type")).upper()
                 for d in rec.get("docs") or [])
    if truncated or unread or missed:
        summ.update({"mortgage_count": None, "satisfaction_count": None, "open_mortgages_est": None})

    matched = []
    for d in mine:
        by_ref = rb.book_page(d.get("book"), d.get("page")) in refs
        by_parcel = len(parcel) >= 6 and alnum(d.get("parcel_id")) == parcel
        if not (by_ref or by_parcel) or not is_deed(d):
            continue
        rd = when(d.get("recorded_date"))
        i = {"date": rd.date().isoformat() if rd else None, "type": d.get("doc_type"),
             "grantor": d.get("grantor"), "grantee": d.get("grantee"),
             "book": d.get("book"), "page": d.get("page"),
             "bound_by": rb.BOUND_BY if by_ref else PARCEL_BOUND_BY}
        i["owner_side"] = rb.owner_side(owner, i)
        matched.append(i)
    kept = [i for i in matched
            if i["owner_side"] in rb.KEPT_OWNER_SIDES and is_person(owner, i["grantee"])]
    # "no mortgage found" may only rest on the row's own deed reference being kept as its owner's
    if not any(i["bound_by"] == rb.BOUND_BY for i in kept):
        summ.update({"mortgage_count": None, "satisfaction_count": None, "open_mortgages_est": None})

    cand = {**summ, "reason": rb.NAME_ONLY_REASON, "withheld_on": (today or date.today()).isoformat()}
    have = {(i.get("book"), i.get("page")) for i in cand["instruments"]}
    missing = [i for i in kept if (i["book"], i["page"]) not in have]
    if missing:
        cand["instruments"] = (missing + cand["instruments"])[:CAND_CAP]
    if matched and not kept:
        cand["bound_not_kept"] = {"note": rb.NOT_KEPT_NOTE, "instruments": matched}
    patch = {"rod_candidates": cand,
             "rod_unconfirmed": {"note": rb.UNCONFIRMED_NOTE, "has_mortgage": bool(summ.get("has_mortgage")),
                                 "has_adverse_lien": bool(summ.get("has_adverse_lien")),
                                 "on": cand["withheld_on"]}}
    if kept:
        patch["rod"] = {"source": "generic_rod", "scope": rb.BOUND_SCOPE, "bound_by": kept[0]["bound_by"],
                        "instruments": kept, "bound_instrument_count": len(kept),
                        "fetched_at": rec.get("fetched_at")}
        if truncated:
            patch["rod"]["search_truncated"] = True
    return patch, {"verified": kept[0]["bound_by"] if kept else None, "truncated": truncated,
                   "not_buyer": bool(matched and not kept), "nothing": not mine, "unread": unread}


def build(conn, records: list[dict], verified_only: bool = False):
    """{row id: {key, raw, prev}} and the counts. Reads only."""
    shared = board_db._Shared(conn)
    by_key: dict[str, list] = {}
    for r in records:
        by_key.setdefault(r["key"], []).append(r)
    plan, c = {}, Counter()
    used: set[int] = set()
    for key, recs in by_key.items():
        rows = conn.execute("select id,doc,shared_refs from listings where dedupe_key=?", (key,)).fetchall()
        if not rows:
            c["held: no row has this key"] += 1
            continue
        for lid, doc, refs in rows:
            row = shared.inflate(json.loads(doc), refs)
            raw = row.get("raw") or {}
            hits = [r for r in recs
                    if r["state"] == row.get("state") and county_key(r["county"]) == county_key(row.get("county"))
                    and r.get("parcel") == row.get("parcel_id")
                    and clean(r["owner"]) == clean(row.get("owner_name"))]
            used.update(map(id, hits))  # several answers for one row are one search asked twice
            rec = hits[0] if hits else None
            if rec is None:
                continue        # a shared key (one web address on thousands of rows): not the searched row
            if raw.get("rod") is not None or raw.get("rod_candidates") is not None:
                c["held: row already carries a deed search"] += 1
                continue
            patch, info = build_patch(raw, row.get("parcel_id"), row.get("owner_name"), rec)
            if patch is None:
                c[info] += 1
                continue
            if verified_only and "rod" not in patch:
                c["left out: name-only (--verified-only)"] += 1
                continue
            tier = (raw.get("distress_stack") or {}).get("tier")
            plan[lid] = {"key": key, "raw": patch, "prev": {k: raw[k] for k in KEYS if k in raw}}
            c["rows"] += 1
            c[f"rows {tier}"] += 1
            if info["verified"] == rb.BOUND_BY:
                c["verified: property's own deed, by book/page"] += 1
            elif info["verified"]:
                c["verified: property's own deed, by parcel number"] += 1
            else:
                c["unconfirmed: name-only candidates"] += 1
            for flag, label in (("truncated", "marked truncated"), ("not_buyer", "own deed found, owner is not the buyer"),
                                ("nothing", "searched, nothing under the name"), ("unread", "unreadable document type, no counts")):
                if info[flag]:
                    c[label] += 1
            after = {**row, "raw": {**raw, **patch}}
            m = open_mortgage(after)
            c[f"mortgage after: {m['state']} ({m['basis']})"] += 1
    lost = sum(id(r) not in used for r in records)
    if lost:
        c["search answers matching no row (county, parcel or owner changed)"] = lost
    return plan, c


def write_undo(path: Path, plan: dict):
    with open(path, "x") as u:
        for lid, p in plan.items():
            u.write(json.dumps({"id": lid, "key": p["key"], "prev": p["prev"],
                                "wrote": p["raw"]["rod_candidates"].get("fetched_at"),
                                "keys": sorted(p["raw"])}) + "\n")


def apply_plan(plan: dict, docs: Path):
    from foreclosure_scraper.web_artifact import patch_rows_by_id
    ids, total = list(plan), Counter()
    for i in range(0, len(ids), 1000):
        res = patch_rows_by_id({lid: {"_expect_key": plan[lid]["key"], "raw": plan[lid]["raw"]}
                                for lid in ids[i:i + 1000]}, {"notes": NAME}, docs)
        total.update({k: res[k] for k in ("applied", "stale", "not_found")})
    return dict(total)


def undo_plan(path: Path, conn, docs: Path):
    from foreclosure_scraper.web_artifact import patch_rows_by_id
    shared = board_db._Shared(conn)
    patches, skipped = {}, 0
    for line in open(path):
        e = json.loads(line)
        r = conn.execute("select doc,shared_refs from listings where id=? and dedupe_key=?",
                         (e["id"], e["key"])).fetchone()
        raw = (shared.inflate(json.loads(r[0]), r[1]).get("raw") or {}) if r else {}
        if (raw.get("rod_candidates") or {}).get("fetched_at") != e["wrote"]:
            skipped += 1
            continue
        patches[e["id"]] = {"_expect_key": e["key"], "raw": {
            k: e["prev"][k] if k in e["prev"] else board_db.DELETE_RAW_FIELD for k in e["keys"]}}
    res = patch_rows_by_id(patches, {"notes": NAME + " undo"}, docs)
    return {**res, "skipped_changed_since": skipped}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", type=Path, default=HERE, help="checkout that holds board.db")
    ap.add_argument("--results", type=Path, help="default <root>/data/rodsearch_2026-12-30")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--undo", type=Path)
    ap.add_argument("--verified-only", action="store_true",
                    help="write only rows with a deed bound by parcel number or book/page "
                         "(allowed while the name-only pause flag exists)")
    ap.add_argument("--ignore-name-only-pause", action="store_true",
                    help="write although var/rod_name_only.pause_apply exists")
    a = ap.parse_args(argv)
    root = a.root.resolve()
    os.environ.setdefault("BOARD_DB", str(root / "board.db"))
    docs = root / "docs"
    from foreclosure_scraper.web_artifact import board_lock

    if a.undo:
        with board_lock(str(root), owner=NAME + "_undo", wait=2400, poll=10, exclusive=True):
            print(undo_plan(a.undo, board_db.connect_ro(), docs))
        return 0
    records = load_results(a.results or root / "data" / "rodsearch_2026-12-30")
    print(f"{len(records):,} answered searches read")
    if not a.apply:
        plan, c = build(board_db.connect_ro(), records, a.verified_only)
    else:
        if (root / "var" / "rod_name_only.pause_apply").exists() and not (a.verified_only or a.ignore_name_only_pause):
            sys.exit("refusing: var/rod_name_only.pause_apply exists (use --verified-only, or --ignore-name-only-pause)")
        if not board_db.routes(docs):
            sys.exit(f"refusing: {docs} is not served by {board_db.db_path()}")
        undo = root / "data" / "undo" / f"{NAME}_{datetime.now():%Y%m%dT%H%M%S}.jsonl"
        undo.parent.mkdir(parents=True, exist_ok=True)
        with board_lock(str(root), owner=NAME, wait=2400, poll=10, exclusive=True):
            plan, c = build(board_db.connect_ro(), records, a.verified_only)
            write_undo(undo, plan)
            print(apply_plan(plan, docs))
        print("undo file:", undo)
    for k, v in sorted(c.items()):
        print(f"{v:>8,}  {k}")
    print(f"{len(plan):,} rows {'written' if a.apply else 'would be written (dry run: board not written)'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
