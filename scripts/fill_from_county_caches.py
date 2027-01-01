#!/usr/bin/env python3
"""Fill empty fields on NC rows of the counties whose name also exists in SC (Anson, Beaufort,
Cherokee, Lee, Union) from their <county>_nc parcel caches. No network. Fill-only.

The fill itself is parcel_cache_join.apply_hit (the pipeline's own join), with these narrower rules:
  * market value at or under junk_values.MAX_JUNK_VALUE is not written, nor any field the row
    records in raw.junk_removed (a later repair must not be undone);
  * Anson's mailing strings carry broken quoting ('STREET" "CITY" "ZIP CITY ST ZIP'); they are
    rebuilt, and not written when nothing but a c/o name is left of the street line;
  * Lee writes most mailings with the street type before the name ("377 PT KITTERY ..."), which
    reads as a different address from the property; those are not written;
  * no mailing at all on a row that already holds one, and no "OFF <road>" street;
  * no year built on a parcel whose building value is 0, where the county publishes one;
  * when the row's owner and the county's owner of record disagree, the county owner's mailing is
    not written; if the row's own street also names a different property (another house number,
    or "Lot N"), no value or building fact is written either;
  * sale dates are cleaned (no filler or month-only dates) and never written on heir rows;
  * a numbered street is written only under address_fill_dry_run.decide (owner must agree);
  * raw.value_split comes only from the cache, and only when it reconciles with both the cache
    total and any market value the row already holds.

    BOARD_DB=board.db python scripts/fill_from_county_caches.py                 dry run, saves the plan
    BOARD_DB=board.db python scripts/fill_from_county_caches.py --apply
    BOARD_DB=board.db python scripts/fill_from_county_caches.py --undo FILE [--apply]

The plan holds row ids and a hash of each row's key, nothing else. Changes are recomputed from the
row as it stands at apply time.
"""
from __future__ import annotations

import argparse
import contextlib
import copy
import hashlib
import json
import re
import sqlite3
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))
sys.path.insert(0, str(REPO / "scripts"))

import address_fill_dry_run as af  # noqa: E402
import enrich_landed as el  # noqa: E402
import location_fill as lf  # noqa: E402
from fill_address_from_parcel import classify_situs, has_house_number  # noqa: E402
from foreclosure_scraper import board_db, junk_values, parcel_cache as pc  # noqa: E402
from foreclosure_scraper import parcel_cache_join as pcj  # noqa: E402
from foreclosure_scraper.enrichment_last_sale import enrich_last_sale  # noqa: E402
from foreclosure_scraper.land_labels import split_held, value_split  # noqa: E402
from foreclosure_scraper.models import Listing, ListingType  # noqa: E402
from foreclosure_scraper.situs_match import same_street_address  # noqa: E402

NAME = "fill_from_county_caches"
COUNTIES = ("Anson", "Beaufort", "Cherokee", "Lee", "Union")
VALUE_FACTS = ("market_value", "tax_value", "land_value", "bldg_value", "year_built", "acreage",
               "living_sqft", "bedrooms", "bathrooms", "stories", "sale_price", "sale_date")
#: a date this many of a county's parcels carry is the county's filler
FILLER_DATES = {("Beaufort", "1900-01-01")}
#: its layer publishes no building values at all (every parcel reads 0)
NO_BUILDING_VALUES = {"Union"}
_QUOTED = re.compile(r'^(.*?)" "(.*?)" "(\d{5}(?:-\d{4})?) \2 ([A-Z]{2}) \3$')
_TYPE_FIRST = re.compile(r"^\S*\d\S*\s+(?:[NSEW]\s+)?(?:RD|LN|DR|ST|CT|PT|PL|CIR|AVE|WAY|TRL|TER|TERR|BLVD|"
                         r"LOOP|RUN|PATH|CV|HWY|PKWY|XING|ALY|RDG|TR|LA|AV|SQ|CR)\s+(?!\d)", re.I)
_OFF = re.compile(r"^\s*\d\S*\s+OFF\b", re.I)
_LOT = re.compile(r"\blot\s*#?\s*\d", re.I)
#: Anson's layer appends the town or township to the street, in mixed case after an upper case street
_TOWN_TAIL = re.compile(r"^([^a-z]*?\b[A-Z]{2,}\b[^a-z]*?)\s+(?:[A-Z][a-z]+\s+){0,3}[A-Z][a-z]+$")
TOP = ("owner_name", "market_value", "tax_value", "living_sqft", "acreage", "year_built",
       "bedrooms", "bathrooms")


def key_hash(key: str) -> str:
    return hashlib.sha1(key.encode()).hexdigest()[:16]


def street_of(address: str) -> str:
    m = _TOWN_TAIL.match(str(address or "").strip())
    return m.group(1).strip() if m else str(address or "").strip()


def clean_mailing(value) -> str | None:
    """The mailing line, rebuilt from the broken quoting; None when it cannot be trusted."""
    s = str(value or "").strip()
    if '"' not in s:
        return s or None
    m = _QUOTED.match(s)
    if not m:
        return None
    line, city, zp, st = (g.strip() for g in m.groups())
    if not line or not city or not (re.search(r"\d", line) or re.search(r"\bBOX\b", line, re.I)):
        return None
    return f"{line} {city} {st} {zp}"


def owner_state(row_owner, county_owner) -> str:
    """'agree', 'disagree' or 'unknown' (one side has no name)."""
    a, b = str(row_owner or "").strip(), str(county_owner or "").strip()
    if not a or not b:
        return "unknown"
    return "agree" if af.owners_agree(a, b) else "disagree"


def other_property(row_street, county_address) -> bool:
    s = str(row_street or "").strip()
    if not s:
        return False
    if _LOT.search(s):
        return True
    c = street_of(county_address)
    return has_house_number(s) and has_house_number(c) and same_street_address(s, c) is not True


def usable_hit(rec: dict, hit: dict, county: str, counts: Counter) -> dict:
    """The cache row with every field this run may not write taken out."""
    h = dict(hit)
    raw = rec.get("raw") or {}
    removed = raw.get(junk_values.MARK) if isinstance(raw.get(junk_values.MARK), dict) else {}
    mv = pc._num(h.get("market_value"))
    if h.get("market_value") not in (None, "") and (not mv or mv <= junk_values.MAX_JUNK_VALUE):
        if mv and not rec.get("market_value"):
            counts["held: county value is a placeholder (1,000 or less)"] += 1
        h.pop("market_value", None)
    for f in removed:
        if f in h and not rec.get(f):
            counts[f"held: {f} was removed from this row as junk"] += 1
            h.pop(f)
    if junk_values.acreage_junk(h.get("acreage")):
        h.pop("acreage", None)
    h["year_built"] = lf.clean_year(h.get("year_built"))
    if county not in NO_BUILDING_VALUES and pc._num(hit.get("bldg_value")) == 0:
        h["year_built"] = None
    if h.get("owner_mailing"):
        h["owner_mailing"] = clean_mailing(h["owner_mailing"])
        if not h["owner_mailing"]:
            counts["held: mailing is damaged in the county file"] += 1
    if county == "Lee" and _TYPE_FIRST.match(h.get("owner_mailing") or ""):
        h.pop("owner_mailing")
        counts["held: mailing has the street type before the name (Lee)"] += 1
    stored = raw.get("owner_mailing")
    if (stored.get("mailing") if isinstance(stored, dict) else stored):
        h.pop("owner_mailing", None)
    day = lf.clean_date(h.get("sale_date"))
    heir = raw.get("heir_estate") or str(rec.get("listing_type") or "") in ("estate_lead", "probate_estate")
    if not day or heir or (county, day) in FILLER_DATES or lf.has_sale({"raw": raw}):
        day = None
        h.pop("sale_price", None)
    h["sale_date"] = day
    who = owner_state(rec.get("owner_name"), h.get("owner"))
    if who == "disagree":
        if h.pop("owner_mailing", None):
            counts["held: mailing, county owner differs from the row's owner"] += 1
        if other_property(rec.get("street_address"), h.get("address")):
            counts["held: values, owner differs and the street names another property"] += 1
            for f in VALUE_FACTS:
                h.pop(f, None)
    if raw.get("owner_mailing_removed"):
        h.pop("owner_mailing", None)
    return {k: v for k, v in h.items() if v not in (None, "")}


def changes(rec: dict, county: str, hit: dict, counts: Counter) -> dict | None:
    """{identity, fields, raw, before, raw_before} for one row as it stands, or None."""
    raw = rec.get("raw") or {}
    use = usable_hit(rec, hit, county, counts)
    li = Listing.model_validate(copy.deepcopy(rec))
    before_dump = li.model_dump(mode="json")
    pcj.apply_hit(li, use, Counter())
    after = li.model_dump(mode="json")
    fields = {f: after[f] for f in TOP if after.get(f) != before_dump.get(f) and not rec.get(f)}
    raw_new = {k: v for k, v in (after.get("raw") or {}).items()
               if raw.get(k) != v and before_dump.get("raw", {}).get(k) != v}
    for k in ("gis", "owner_mailing"):      # apply_hit may leave an empty block behind
        if raw_new.get(k) == {}:
            raw_new.pop(k)

    gis = raw_new.get("gis") or {}
    if gis.get("last_sale") == {}:
        gis.pop("last_sale")
    ls = gis.get("last_sale") or {}
    if ls.get("date") and not raw.get("last_sale"):
        shim = Listing.model_construct(raw={"gis": gis, "cama": raw.get("cama")},
                                       market_value=fields.get("market_value") or rec.get("market_value"))
        enrich_last_sale([shim])
        raw_new["last_sale"] = shim.raw.get("last_sale") or {
            "date": ls["date"], "amount": None, "basis": "date_only", "source": "parcel_cache"}

    total = pc._num(use.get("market_value"))
    held = pc._num(rec.get("market_value"))
    if (not raw.get("value_split") and total and not split_held(rec)
            and (not held or abs(held - total) <= 0.25 * total)):
        now = dict(rec, **fields)
        split = value_split(now, cache=use, totals=())
        if split and split.get("source") == "parcel_cache":
            raw_new["value_split"] = split

    identity = {}
    street = rec.get("street_address")
    if not has_house_number(street) and hit.get("address"):
        cands = pc._lookup_candidates(rec["parcel_id"])
        hits = {cands[0][0]: [("parcel_cache", hit.get("owner"), street_of(hit["address"]))]}
        arow = {"street": af._clean(street), "owner": af._clean(rec.get("owner_name")), "raw": raw}
        if (classify_situs(street_of(hit["address"]))["kind"] == "numbered"
                and not _OFF.match(street_of(hit["address"]))):
            status, d = af.decide(arow, cands, hits, {})
            if status == "plan":
                identity["street_address"] = d["address"]
                raw_new["situs_address_source"] = f"{NAME}:parcel_cache"
            else:
                counts[f"street not written: {status}"] += 1

    if not (fields or identity or raw_new):
        return None
    changed = list(fields) + list(identity)
    return {"identity": identity, "fields": fields, "raw": raw_new,
            "before": {f: rec.get(f) for f in changed},
            "raw_before": {k: raw[k] for k in raw_new if k in raw}}


def entry_for(lid: int, key: str, rec: dict, ro, suspicious: set, claimed: set,
              counts: Counter) -> dict | None:
    county = str(rec.get("county") or "").replace(" County", "").strip()
    if str(rec.get("state") or "").upper() != "NC" or county not in COUNTIES:
        return None
    block = lf.parcel_block({"parcel_id": rec.get("parcel_id"), "county": county, "state": "NC",
                             "listing_type": rec.get("listing_type"), "dedupe_key": key,
                             "raw": rec.get("raw") or {}}, suspicious)
    if block:
        counts["skipped: " + block] += 1
        return None
    if str(rec.get("listing_type")) == ListingType.TAX_SALE_OVERAGE.value:
        return None
    hit = pc.lookup(county, rec["parcel_id"], "NC")
    if not hit:
        counts["skipped: parcel not in the county cache"] += 1
        return None
    e = changes(rec, county, hit, counts)
    if not e:
        counts["nothing to fill"] += 1
        return None
    if e["identity"]:
        new_key = Listing.model_validate(dict(rec, **e["identity"])).dedupe_key()
        if new_key != key and (new_key in claimed or ro.execute(
                "SELECT 1 FROM listings WHERE dedupe_key=? AND id<>? LIMIT 1", (new_key, lid)).fetchone()):
            counts["street not written: another row already has that key"] += 1
            e["identity"] = {}
            e["before"].pop("street_address", None)
            e["raw"].pop("situs_address_source", None)
            if not (e["fields"] or e["raw"]):
                return None
        claimed.add(new_key)
    for f in [*e["fields"], *e["identity"]]:
        counts[f"fill {f}: {county}"] += 1
    for k in e["raw"]:
        counts[f"raw.{k}"] += 1
    return {"id": lid, "key": key, "source_url": rec.get("source_url"), **e}


def candidate_ids(ro) -> list[int]:
    names = [*COUNTIES, *(c + " County" for c in COUNTIES)]
    q = "SELECT id FROM listings WHERE state='NC' AND county IN (%s) ORDER BY id"
    return [i for (i,) in ro.execute(q % ",".join("?" * len(names)), names)]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--plan", default=str(REPO / "data" / f"{NAME}_plan.json"))
    ap.add_argument("--undo", default="", help="an undo file to put back")
    a = ap.parse_args(argv)
    db = board_db.db_path()
    if not db or not Path(db).exists():
        print("REFUSED: set BOARD_DB to the board database")
        return 2
    root = Path(db).resolve().parent
    docs = root / "docs"
    pc.CACHE_DIR = root / "data" / "parcel_cache"
    ro = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=60)
    from foreclosure_scraper.web_artifact import board_lock
    lock = board_lock(root, owner=NAME) if a.apply else contextlib.nullcontext()

    if a.undo:
        with lock:
            print(dict(el.run_undo(Path(a.undo), ro, docs, a.apply)))
        return 0

    missing = [c for c in COUNTIES if not pc._db_path(c, "NC").is_file()]
    stale = [c for c in COUNTIES if c not in missing and pc.cache_is_stale(c, "NC")]
    if missing or stale:
        print(f"REFUSED: missing caches {missing}, caches too old for values {stale}")
        return 2

    counts: Counter = Counter()
    claimed: set = set()
    planned: dict = {}
    if a.apply:
        saved = json.loads(Path(a.plan).read_text())["rows"]
        planned = {i: h for i, h in saved}
        ids = sorted(planned)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    undo = root / "data" / "undo" / f"{NAME}_{stamp}.jsonl"
    rows_out = []
    with lock:
        if not a.apply:
            ids = candidate_ids(ro)
        suspicious = lf.suspicious_keys(ro)
        for off in range(0, len(ids), 2000):
            entries = []
            for lid, key, rec in el.load_chunk(ro, ids[off:off + 2000]):
                if a.apply and planned[lid] != key_hash(key):
                    counts["skipped: row changed key since the plan"] += 1
                    continue
                e = entry_for(lid, key, rec, ro, suspicious, claimed, counts)
                if e:
                    entries.append(e)
                    rows_out.append([lid, key_hash(key)])
            if a.apply and entries:
                undo.parent.mkdir(parents=True, exist_ok=True)
                with open(undo, "a") as u:
                    u.writelines(el.undo_line(e) + "\n" for e in entries)
                counts.update(el.write_plans(entries, docs, ro))

    counts["rows with a change"] = len(rows_out)
    print("APPLIED" if a.apply else "DRY RUN, nothing written",
          json.dumps(dict(sorted(counts.items())), indent=1))
    if a.apply:
        print("undo file:", undo)
    else:
        Path(a.plan).parent.mkdir(parents=True, exist_ok=True)
        Path(a.plan).write_text(json.dumps({"made": stamp, "rows": rows_out}))
        print("plan:", a.plan)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
