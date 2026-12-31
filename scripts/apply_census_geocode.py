#!/usr/bin/env python3
"""Fill empty ZIP, city and map point from the Census batch geocoder's answers. Dry run by default.

    BOARD_DB=$PWD/board.db python scripts/apply_census_geocode.py --results data/geocode_2026-12-31/results.jsonl
    ... --apply                     write (board lock, undo file first)
    ... --undo FILE [--apply]       put the old values back

No network. Each row's address as it stands now is looked up among the addresses asked, so a row
that changed since the run gets nothing. Only empty fields are written, and only when:
  the match is Exact; the street line agrees token for token (number, direction, name, suffix);
  the point is inside the row's county polygon; a city already on the row is the Census city;
  the address is not one that 5 or more parcels of the county share.
No point for a source whose address is the taxpayer's, or for a parcel whose centroid is already in
data/parcel_points.jsonl. No ZIP where it would move a key that has a CRM record or other rows.
A ZIP must also be the ZIP polygon the point is in. A point is street-interpolated (measured
2026-12-31: median 57 m, p90 151 m off the parcel centroid), so it is flagged
raw.geo_imprecise = "census_interpolated": no parcel or parcel attribute is read from it.
"""
from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import sqlite3
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))
sys.path.insert(0, str(REPO / "scripts"))

import enrich_landed as el  # noqa: E402
import location_fill as lf  # noqa: E402
from foreclosure_scraper import board_db, geo_fit, parcel_cache as pc  # noqa: E402
from foreclosure_scraper.enrichment_prior_correction import awaiting_parcel_point  # noqa: E402
from foreclosure_scraper.situs_match import _SUFFIX  # noqa: E402

FLAG = "census_interpolated"
SHARED_STREET_PARCELS = 5
_WORD = dict(_SUFFIX, NORTH="N", SOUTH="S", EAST="E", WEST="W",
             NORTHEAST="NE", NORTHWEST="NW", SOUTHEAST="SE", SOUTHWEST="SW")


def squash(s) -> str:
    return " ".join(str(s or "").split()).upper()


def zip5(z) -> str:
    z = str(z or "").strip()[:5]
    return z if re.fullmatch(r"\d{5}", z) else ""


def asked_address(rec: dict) -> tuple:
    """The key geo.py asked the Census with (same normalisation as the run that made the results)."""
    return (squash(rec.get("street_address")), squash(rec.get("city")),
            squash(rec.get("state")), zip5(rec.get("zip_code")))


def street_tokens(line) -> tuple:
    s = re.sub(r"[.,]", " ", squash(line))
    s = re.sub(r"(\b(UNIT|APT|STE|SUITE|LOT|BLDG|TRLR)\b|#).*$", "", s)
    return tuple(_WORD.get(w, w) for w in s.split())


def load_results(path: Path) -> dict:
    out = {}
    for line in open(path):
        d = json.loads(line)
        if d.get("match") == "Match":
            out[tuple(d["addr"])] = d
    return out


#: sources whose address is the taxpayer's own, not a property the lien sits on: no point
MAILING_SOURCES = ("counties_sc.sc_dor_tax_lien",)


def fills_for(rec: dict, got: dict, fit, shared_streets: set, casing: dict, counts: Counter,
              centroids: set = frozenset()) -> dict:
    """What this row may take from the Census answer `got`; {} with a counted reason otherwise."""
    def hold(why):
        counts["held: " + why] += 1
        return {}

    empty = [f for f, v in (("zip", zip5(rec.get("zip_code")) or str(rec.get("zip_code") or "").strip()),
                            ("city", str(rec.get("city") or "").strip()),
                            ("point", rec.get("latitude") or rec.get("longitude"))) if not v]
    if not empty:
        return {}
    if got.get("exactness") != "Exact":
        return hold("match is not Exact")
    raw = rec.get("raw") or {}
    if raw.get("address_is_approximate"):
        return hold("the row's address is itself approximate")
    parts = [p.strip() for p in str(got.get("matched") or "").split(",")]
    if len(parts) != 4:
        return hold("matched address unreadable")
    m_street, m_city, m_state, m_zip = parts
    if m_state != squash(rec.get("state")):
        return hold("other state")
    if street_tokens(m_street) != street_tokens(rec.get("street_address")):
        return hold("street differs (number, direction, name or suffix)")
    county = lf.norm_county(rec.get("county"))
    if (m_state, county, street_tokens(m_street)) in shared_streets:
        return hold("address shared by 5 or more parcels")
    lat, lon = got["lat"], got["lon"]
    inside = fit.in_county(m_state, county, lat, lon)
    if inside is not True:
        return hold("point outside the row's county" if inside is False else "county unknown")
    city = str(rec.get("city") or "").strip()
    if city and squash(city) != squash(m_city):
        return hold("row's city is not the Census city")
    fills = {}
    if "zip" in empty:
        if fit.zip_at(lat, lon) == m_zip:
            fills["zip_code"] = m_zip
        else:
            counts["held zip only: point is not in that ZIP's polygon"] += 1
    if "city" in empty and m_city:
        fills["city"] = casing.get((m_state, m_city), m_city.title())
    if "point" in empty:
        pid = str(rec.get("parcel_id") or "")
        if rec.get("source") in MAILING_SOURCES:
            counts["held point only: the address is the taxpayer's, not a property's"] += 1
        elif pid and (m_state, county, pc._norm_id(pid)) in centroids:
            counts["held point only: its parcel centroid is already fetched"] += 1
        elif awaiting_parcel_point(raw):
            counts["held point only: row is waiting for its parcel point"] += 1
        else:
            fills["latitude"], fills["longitude"] = lat, lon
    return fills


def board_context(ro) -> tuple[set, dict]:
    """Addresses several parcels share, and the spelling the board already uses for each city."""
    parcels, cities = defaultdict(set), defaultdict(Counter)
    q = ("select state,county,parcel_id,json_extract(doc,'$.street_address'),json_extract(doc,'$.city') "
         "from listings")
    for state, county, pid, street, city in ro.execute(q):
        state = squash(state)
        if pid and street:
            parcels[(state, lf.norm_county(county), street_tokens(street))].add(
                re.sub(r"[^A-Z0-9]", "", squash(pid)))
        if city and not str(city).isupper():
            cities[(state, squash(city))][str(city).strip()] += 1
    return ({k for k, v in parcels.items() if len(v) >= SHARED_STREET_PARCELS},
            {k: c.most_common(1)[0][0] for k, c in cities.items()})


def fetched_centroids(path: Path) -> set:
    out = set()
    if path.is_file():
        for line in open(path):
            e = json.loads(line)
            if e.get("answer"):
                out.add((e["state"], lf.norm_county(e["county"]), e["id"]))
    return out


def shared_keys(ro) -> set:
    return {k for (k,) in ro.execute("select dedupe_key from listings group by dedupe_key having count(*)>1")}


def build(ro, results: dict, fit, rekey: bool, counts: Counter, centroids: set = frozenset(),
          crm: set = frozenset()):
    """Yield (entry) per row to write, in lf.build_entry's shape."""
    shared_streets, casing = board_context(ro)
    several = shared_keys(ro)
    claimed: set = set()
    stamp = datetime.now(timezone.utc).date().isoformat()
    last = 0
    while True:
        ids = [r[0] for r in ro.execute("select id from listings where id>? order by id limit 2000", (last,))]
        if not ids:
            return
        last = ids[-1]
        for lid, key, rec in el.load_chunk(ro, ids):
            got = results.get(asked_address(rec))
            if not got or not key:
                continue
            fills = fills_for(rec, got, fit, shared_streets, casing, counts, centroids)
            if fills.get("zip_code"):
                new = lf.Listing.model_validate(dict(rec, zip_code=fills["zip_code"])).dedupe_key()
                if new != key:
                    if not rekey:
                        fills.pop("zip_code")
                        counts["held zip only: it would change the row's key"] += 1
                    elif key in crm:
                        fills.pop("zip_code")
                        counts["held zip only: the old key has a CRM record"] += 1
                    elif key in several:
                        fills.pop("zip_code")
                        counts["held zip only: other rows share the old key"] += 1
            if not fills:
                continue
            src = {f: "us_census_batch_exact" for f in
                   (["zip"] if "zip_code" in fills else []) + (["city"] if "city" in fills else [])
                   + (["point"] if "latitude" in fills else [])}
            e = lf.build_entry({"id": lid, "key": key, "fills": fills, "src": src, "why": {}},
                               rec, key, ro, claimed, stamp, counts)
            if not e or not (e["fields"] or e["identity"]):
                continue
            if "latitude" in e["fields"]:
                old = (rec.get("raw") or {}).get("geo_imprecise")
                if old is not None:
                    e["raw_before"]["geo_imprecise"] = old
                e["raw"]["geo_imprecise"] = FLAG
            if e["identity"] and e["key"] != lf.Listing.model_validate(dict(rec, **e["identity"])).dedupe_key():
                counts["rows whose key changes with the ZIP"] += 1
            yield e


def unchanged(part: list[dict], ro, counts: Counter) -> list[dict]:
    """The entries whose row still holds, field for field, what the plan was made from."""
    now = {i: (k, rec) for i, k, rec in el.load_chunk(ro, [e["id"] for e in part])}
    out = []
    for e in part:
        key, rec = now.get(e["id"], (None, None))
        still = el.still_applies(e, rec) if key == e["key"] else None
        if still and all(still[x] == e[x] for x in ("fields", "identity", "raw")):
            out.append(e)
        else:
            counts["left: the row changed since the plan was made"] += 1
    return out


def run(args) -> int:
    db = board_db.db_path()
    if not db or not Path(db).exists():
        print("REFUSED: set BOARD_DB to the board database")
        return 2
    root = Path(db).resolve().parent
    data = Path(args.data or root / "data")
    ro = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=60)
    from foreclosure_scraper.web_artifact import board_lock
    if args.apply and not board_db.routes(root / "docs"):
        print(f"REFUSED: {db} is not the database behind {root / 'docs'}")
        return 2
    if args.undo:
        with board_lock(root, owner="census_geocode_undo", wait=2400, poll=10, exclusive=True) \
                if args.apply else contextlib.nullcontext():
            print(dict(el.run_undo(Path(args.undo), ro, root / "docs", args.apply)))
        print("undone" if args.apply else "dry run: nothing written (add --apply)")
        return 0
    results, fit = load_results(Path(args.results)), geo_fit.load(data)
    counts: Counter = Counter()
    undo = root / "data" / "undo" / f"census_geocode_{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}.jsonl"
    plan = Path(args.plan_out or data / "census_geocode_plan.jsonl")
    lock = board_lock(root, owner="census_geocode", wait=2400, poll=10, exclusive=True) \
        if args.apply else contextlib.nullcontext()
    crm_path = root / "docs" / "crm.json"
    crm = set(json.loads(crm_path.read_text())) if crm_path.is_file() else set()
    centroids = fetched_centroids(data / "parcel_points.jsonl")
    with lock:
        # the whole plan is made before anything is written: the writes would change what the
        # collision check and the shared-street count see
        entries = list(build(ro, results, fit, not args.no_rekey, counts, centroids, crm))
        plan.parent.mkdir(parents=True, exist_ok=True)
        with open(plan, "w") as f:
            f.writelines(json.dumps(e, default=str) + "\n" for e in entries)
        if args.apply and entries:
            undo.parent.mkdir(parents=True, exist_ok=True)
            open(undo, "x").close()
            for off in range(0, len(entries), 2000):
                part = unchanged(entries[off:off + 2000], ro, counts)
                with open(undo, "a") as u:
                    u.writelines(el.undo_line(e) + "\n" for e in part)
                counts.update(el.write_plans(part, root / "docs", ro))
    print(json.dumps(dict(sorted(counts.items())), indent=1))
    print(f"{len(entries):,} rows in the plan: {plan}")
    print(f"undo file: {undo}" if args.apply and entries else "dry run: nothing written (add --apply)")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--results", default=str(REPO / "data" / "geocode_2026-12-31" / "results.jsonl"))
    ap.add_argument("--data", default="", help="folder holding census/ polygons (default: beside the board)")
    ap.add_argument("--plan-out", default="")
    ap.add_argument("--no-rekey", action="store_true", help="leave a ZIP empty when filling it changes the row's key")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--undo", default="")
    return run(ap.parse_args(argv))


if __name__ == "__main__":
    raise SystemExit(main())
