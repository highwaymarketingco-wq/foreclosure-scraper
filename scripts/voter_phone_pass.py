#!/usr/bin/env python3
"""Free NC voter-file phone pass over HOT/WARM rows with no phone (R22, 2026-12-30).

A number is attached only when all of these hold; otherwise the row is marked "no free match"
(raw['phone_search']) with the reason:
  - the owner is a living person, not a company, trust, agency or estate;
  - surname and full first name equal an active voter's;
  - the voter lives at the property's house number and street in the same county (same ZIP or
    city where both state one), or at the owner's mailing house number, street and ZIP or city;
  - no conflicting middle initial or suffix, and only one such voter at that address;
  - the number is not on a do-not-call list or flagged do-not-dial anywhere on the board;
  - the identity gate the pipeline already runs on voter phones agrees.
NC voter file only; rows in other states are never read. The number keeps needs_dnc_scrub.

Dry run by default. --county NAME (repeatable) limits a batch. --apply writes by row id with an
undo file; --undo FILE [--apply] restores. --ids-out lists rows that gained a phone.
"""
from __future__ import annotations

import argparse
import csv
import json
import re
import sys
import time
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))

from foreclosure_scraper import board_db  # noqa: E402
from foreclosure_scraper.call_ready import DNC_BLOCKED, mailing_text  # noqa: E402
from foreclosure_scraper.enrichment_sc_phone import (  # noqa: E402
    CORROBORATED, decedent_row, flag_unverified_xref_phones, VoterIdentityIndex)
from foreclosure_scraper.enrichment_voter_phone import _name_candidates, _valid_nanp  # noqa: E402
from foreclosure_scraper.mailing_shape import mailing_of  # noqa: E402
from foreclosure_scraper.models import Listing  # noqa: E402
from foreclosure_scraper.name_normalize import classify_entity_type  # noqa: E402
from foreclosure_scraper.situs_match import street_key  # noqa: E402
from foreclosure_scraper.web_artifact import board_lock, patch_rows_by_id  # noqa: E402

UNDO_DIR = REPO / "data" / "undo"
MARK = "phone_search"
SUFFIXES = frozenset({"JR", "SR", "II", "III", "IV", "V"})
YOUNGER = SUFFIXES - {"SR"}
_ZIP = re.compile(r"\b(\d{5})(?:-\d{4})?\s*$")


def zip5(text) -> str:
    m = _ZIP.search(str(text or "").strip())
    return m.group(1) if m else ""


def words(text) -> str:
    return " " + " ".join(re.findall(r"[A-Z0-9]+", str(text or "").upper())) + " "


def why_not_searched(li: Listing) -> str:
    kind = classify_entity_type(li.owner_name)
    if kind == "unknown":
        return "no owner name"
    if kind == "estate" or decedent_row(li):
        return "owner deceased or estate"
    if kind != "individual":
        return "owner is not a person"
    return ""


def mail_out_of_state(raw: dict) -> bool:
    """The owner's tax mail goes to another state: they are not the person living at the property."""
    om, text = mailing_of(raw), mailing_text(raw).upper()
    state = str(om.get("state") or "").strip().upper()
    if state:
        return state not in ("NC", "NORTH CAROLINA")
    z = str(om.get("zip") or "")[:5] or zip5(text)
    if z:
        return z[:2] not in ("27", "28")
    m = re.search(r",\s*([A-Z]{2})\s*$", text)
    return bool(m) and m.group(1) != "NC"


def places(li: Listing) -> list:
    """[(kind, street key, county or "", zip, city text)] where the owner could be registered."""
    out = []
    raw = li.raw if isinstance(li.raw, dict) else {}
    if li.street_address and (k := street_key(li.street_address)) and not mail_out_of_state(raw):
        out.append(("property", k, str(li.county or "").strip().upper(),
                    str(li.zip_code or "")[:5] or zip5(li.street_address),
                    words(f"{li.city or ''} {li.street_address}")))
    text = mailing_text(raw)
    om = mailing_of(raw)
    state = str(om.get("state") or "").strip().upper()
    if text and state in ("", "NC") and (k := street_key(str(om.get("street") or text))):
        z = str(om.get("zip") or "")[:5] or zip5(text)
        out.append(("mailing", k, "", z, words(text)))
    return out


def names(owner: str) -> set:
    out = set()
    for part in re.split(r"[;&/]|\bAND\b", str(owner or "").upper()):
        out.update((a, b) for a, b in _name_candidates(part) if len(a) > 1 and len(b) > 1)
    return out


def lives_there(voter: dict, place: tuple) -> bool:
    kind, _key, county, z, city_text = place
    same_zip = bool(z and voter["zip"]) and z == voter["zip"]
    same_city = bool(voter["city"].strip()) and voter["city"] in city_text
    if kind == "property":
        if voter["county"] != county:
            return False
        # one county can hold the same street in two towns
        return same_zip or same_city or not (z and voter["zip"])
    # a mailing address names no county: the ZIP, or failing that the city, has to agree
    return same_zip if (z and voter["zip"]) else same_city


def younger_generation(owner: str, voter: dict) -> bool:
    """A JR or a III the owner name does not carry. Checked after the one-voter rule, so a father
    and son at one address stay ambiguous."""
    mine = SUFFIXES & set(re.findall(r"[A-Z]+", str(owner or "").upper()))
    return not mine and voter["suffix"] in YOUNGER


def same_person(owner: str, voter: dict) -> bool:
    """No conflicting suffix, and no middle name or initial that is not the voter's. The middle is
    read from the part of the owner name that carries the voter's first name."""
    text = str(owner or "").upper().replace("'", "")
    toks = re.findall(r"[A-Z]+", text)
    mine = SUFFIXES & set(toks)
    if mine and voter["suffix"] and voter["suffix"] not in mine:
        return False
    if not voter["middle"]:
        return True
    last, first = voter["name"].split(",", 1)
    known = SUFFIXES | set(last.split()) | set(first.split()) | {"ETAL", "ET", "AL", "LIFE"}
    for part in re.split(r"[;&/]|\bAND\b", text):
        words_ = re.findall(r"[A-Z]+", part)
        if first not in words_:
            continue
        extra = [t for t in words_ if t not in known]
        if extra and not any(t == voter["middle"] or (len(t) == 1 and t == voter["middle"][0]) for t in extra):
            return False
    return True


def build_index(voter_dir: Path, wanted: set) -> dict:
    """{(last, first, house, street): [voter]} for the wanted keys only, voters without a phone
    included so two people of one name at one address are seen."""
    idx: dict = defaultdict(list)
    for f in sorted(voter_dir.glob("ncvoter*.txt")):
        with open(f, encoding="latin-1") as fh:
            r = csv.reader(fh, delimiter="\t")
            next(r)
            for row in r:
                if len(row) < 25 or row[8].strip() != "A" or row[24].strip().upper() == "Y":
                    continue
                last, first = row[4].strip().upper(), row[5].strip().upper()
                k = street_key(row[12])
                if not k or (last, first, *k) not in wanted:
                    continue
                phone = re.sub(r"\D", "", row[23] or "")
                idx[(last, first, *k)].append({
                    "ncid": row[3], "county": row[1].strip().upper(), "city": words(row[13]),
                    "zip": row[15].strip()[:5], "middle": row[6].strip().upper(),
                    "suffix": row[7].strip().upper().strip("."),
                    "phone": phone if _valid_nanp(phone) else "", "name": f"{last},{first}"})
    return idx


def choose(li: Listing, idx: dict) -> tuple[dict | None, str, str]:
    """(voter, where it matched, "") or (None, "", why not)."""
    found: dict = {}
    for place in places(li):
        for last, first in names(li.owner_name):
            for v in idx.get((last, first, *place[1]), ()):
                if lives_there(v, place) and same_person(li.owner_name, v):
                    found.setdefault(v["ncid"], (v, place[0]))
    if not found:
        return None, "", "no voter of that name at the address"
    if len(found) > 1:
        return None, "", "more than one voter of that name"
    v, kind = next(iter(found.values()))
    if younger_generation(li.owner_name, v):
        return None, "", "the voter is a younger namesake (JR, II, III)"
    if not v["phone"]:
        return None, "", "voter lists no phone"
    return v, kind, ""


def owner_phone(v: dict, kind: str) -> dict:
    p = v["phone"]
    return {"phone": f"({p[:3]}) {p[3:6]}-{p[6:]}", "source": "ncsbe_voter", "line_type": "unknown",
            "needs_dnc_scrub": True, "match": "name+address", "matched_on": kind, "matched_name": v["name"]}


def blocked_numbers(raw: dict) -> set:
    out = set()
    for e in raw.get("dnc_scrub") or [] if isinstance(raw.get("dnc_scrub"), list) else []:
        if isinstance(e, dict) and (e.get("dnc_status") in DNC_BLOCKED or e.get("internal_dnc") is True):
            out.add(re.sub(r"\D", "", str(e.get("phone") or ""))[-10:])
    op = raw.get("owner_phone")
    if isinstance(op, dict) and op.get("do_not_dial"):
        out.add(re.sub(r"\D", "", str(op.get("phone") or ""))[-10:])
    return out - {""}


def internal_dnc() -> set:
    p = REPO / "data" / "internal_dnc.csv"
    if not p.exists():
        return set()
    return {d[-10:] for row in csv.reader(open(p)) for c in row if len(d := re.sub(r"\D", "", c)) >= 10}


def write(patches: dict) -> int:
    done, items = 0, list(patches.items())
    for i in range(0, len(items), 5000):
        chunk = dict(items[i:i + 5000])
        with board_lock(REPO, owner="voter_phone_pass", wait=1800, poll=10):
            res = patch_rows_by_id(chunk, {"voter_phone_pass": f"{len(chunk)} ids"}, docs_dir=REPO / "docs")
        done += int(res.get("applied") or 0)
    return done


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--undo", default="")
    ap.add_argument("--county", action="append", default=[])
    ap.add_argument("--voters", default=str(REPO / "data" / "ncvoter"))
    ap.add_argument("--ids-out", default="")
    args = ap.parse_args(argv)
    if args.undo:
        patches = {}
        for line in Path(args.undo).read_text().splitlines():
            u = json.loads(line)
            patches[u["id"]] = {"raw": {k: board_db.DELETE_RAW_FIELD if v is None else v
                                        for k, v in u["old"].items()}, "_expect_key": u["key"]}
        print(f"undo: {len(patches):,} rows")
        print(f"RESTORED: {write(patches):,}" if args.apply else "DRY RUN: nothing written.")
        return 0

    counties = {c.strip().upper() for c in args.county}
    conn = board_db.connect_ro(board_db.db_path())
    shared = board_db._Shared(conn)
    blocked = internal_dnc()
    rows: list = []
    for lid, key, doc, refs in conn.execute(
            "SELECT id, dedupe_key, doc, shared_refs FROM listings WHERE state='NC'"):
        if '"dnc_scrub"' not in doc and '"do_not_dial"' not in doc and '"HOT"' not in doc \
                and '"WARM"' not in doc and not refs:
            continue
        d = shared.inflate(json.loads(doc), refs)
        raw = d.get("raw") or {}
        blocked |= blocked_numbers(raw)
        if (raw.get("distress_stack") or {}).get("tier") not in ("HOT", "WARM"):
            continue
        if counties and str(d.get("county") or "").upper() not in counties:
            continue
        op = raw.get("owner_phone")
        if isinstance(op, dict) and (str(op.get("phone") or "").strip() or op.get("do_not_dial")):
            continue
        try:
            li = Listing.model_validate(d)
        except Exception:  # noqa: BLE001
            continue
        rows.append((lid, key, li))
    print(f"NC HOT/WARM rows with no phone: {len(rows):,}")

    skip = {lid: why for lid, _k, li in rows if (why := why_not_searched(li))}
    wanted = {(last, first, *p[1]) for lid, _k, li in rows if lid not in skip
              for p in places(li) for last, first in names(li.owner_name)}
    idx = build_index(Path(args.voters), wanted)

    found: dict = {}
    for lid, _k, li in rows:
        if lid in skip:
            continue
        if not places(li):
            skip[lid] = ("tax mail goes out of state" if mail_out_of_state(li.raw or {})
                         else "no house number and street to match")
            continue
        v, kind, why = choose(li, idx)
        if v is None:
            skip[lid] = why
        elif v["phone"] in blocked:
            skip[lid] = "number is on a do-not-call or do-not-dial mark"
        else:
            li.raw["owner_phone"] = owner_phone(v, kind)
            found[lid] = li
    # the gate every stored voter phone passes each run: whatever it would block is not attached
    flag_unverified_xref_phones(list(found.values()), apply=True, index=VoterIdentityIndex(Path(args.voters)))
    for lid, li in list(found.items()):
        op = li.raw["owner_phone"]
        if op.get("do_not_dial") or op.get("identity_check") != CORROBORATED:
            del found[lid]
            skip[lid] = "identity check did not agree"

    patches, undo, per = {}, [], defaultdict(Counter)
    today = date.today().isoformat()
    for lid, key, li in rows:
        county = str(li.county or "?")
        if lid in found:
            new = {"owner_phone": found[lid].raw["owner_phone"], MARK: board_db.DELETE_RAW_FIELD}
            per[county]["phone"] += 1
        else:
            new = {MARK: {"source": "ncsbe_voter", "result": "no free match", "why": skip[lid], "at": today}}
            per[county]["none"] += 1
        old = conn.execute("SELECT doc, shared_refs FROM listings WHERE id=?", (lid,)).fetchone()
        old_raw = shared.inflate(json.loads(old[0]), old[1]).get("raw") or {}
        patches[lid] = {"raw": new, "_expect_key": key}
        undo.append({"id": lid, "key": key, "old": {k: old_raw.get(k) for k in new}})
    for county, c in sorted(per.items(), key=lambda kv: -sum(kv[1].values())):
        print(f"  {county:<16} rows {sum(c.values()):>6,}  phone {c['phone']:>6,}  no free match {c['none']:>6,}")
    print(f"phones found: {len(found):,}; marked no free match: {len(rows) - len(found):,}")
    for why, n in Counter(v for k, v in skip.items() if k not in found).most_common():
        print(f"  {n:>6,}  {why}")
    if args.ids_out:
        Path(args.ids_out).write_text(json.dumps(sorted(found)))
    if not args.apply:
        print("DRY RUN: nothing written.")
        return 0
    UNDO_DIR.mkdir(parents=True, exist_ok=True)
    path = UNDO_DIR / f"voter_phone_pass_{time.strftime('%Y%m%dT%H%M%S')}.jsonl"
    path.write_text("".join(json.dumps(u, default=str) + "\n" for u in undo))
    print(f"undo file: {path}")
    print(f"APPLIED: {write(patches):,} rows.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
