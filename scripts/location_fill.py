#!/usr/bin/env python3
"""Fill location and property facts on HOT/WARM rows (burndown R25, R44, R48).

FILL ONLY, from data already held plus one federal service:
  R25  numbered street address from the held parcel data, under the address_fill_dry_run rules
  R48  year built and last sale (date, price) from the held parcel caches and SC county files
  R44  lat/lon, ZIP, city: SC county situs city/ZIP, then the US Census batch geocoder
       (numbered streets only; the match must land in the row's own county).
       ZIPs outside the row's state (all tiers) are cleared and kept in raw.location_fill.
Whatever stays empty gets a written reason in raw.location_fill.

No county or court site is contacted; `plan --offline` makes no network call at all.

    python scripts/location_fill.py plan  --board B --data D [--out F]     read-only board
    BOARD_DB=B python scripts/location_fill.py apply --plan F [--apply]    dry run by default
    BOARD_DB=B python scripts/location_fill.py undo  --undo F [--apply]
"""
from __future__ import annotations

import argparse
import contextlib
import csv
import io
import json
import os
import re
import sqlite3
import sys
import time
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))
sys.path.insert(0, str(REPO / "scripts"))

import address_fill_dry_run as af  # noqa: E402
import enrich_landed as el  # noqa: E402
import resolve_parcel_from_address as rp  # noqa: E402
from _dq_common import county_in_state, norm_county  # noqa: E402
from fill_address_from_parcel import has_house_number, street_words  # noqa: E402
from foreclosure_scraper import board_db, geo_fit, parcel_cache as pc  # noqa: E402
from foreclosure_scraper.enrichment_last_sale import enrich_last_sale  # noqa: E402
from foreclosure_scraper.land_labels import has_building, value_split  # noqa: E402
from foreclosure_scraper.models import Listing  # noqa: E402
from foreclosure_scraper.situs_match import same_street_address  # noqa: E402

KEY = "location_fill"
CENSUS_URL = "https://geocoding.geo.census.gov/geocoder/geographies/addressbatch"
CHUNK = 1000
ZIP_PREFIX = {"NC": ("27", "28"), "SC": ("29",)}
STATE_FIPS = {"NC": "37", "SC": "45"}
THIS_YEAR = datetime.now(timezone.utc).year
NEAR_DEG = 0.015          # about 1.5 km: a geocode must agree with a usable point on the row
#: sale dates a county writes on parcels with no sale on record (too few on our rows to trip the share test)
FILLER_SALE_DATES = {("NC", "Mecklenburg", "1975-01-01")}


# ------------------------------------------------------------------------------------ helpers

def county_fips(data: Path) -> dict:
    """{(state, county): 3 digit FIPS}. FIPS codes run 001, 003 ... in the Census name order,
    in which every "Mc" name sorts before the other M names."""
    names = defaultdict(list)
    with open(data / "census" / "nc_sc_county_population_2024.csv", newline="") as f:
        for r in csv.DictReader(f):
            names[r["state"]].append(r["county"])
    out = {}
    for st, ns in names.items():
        ns.sort(key=lambda n: ("m " + n[2:].lower()) if n.startswith("Mc") else n.lower())
        for i, n in enumerate(ns):
            out[(st, n)] = f"{2 * i + 1:03d}"
    return out


def wrong_state_zip(state, zip_code) -> bool:
    z = str(zip_code or "").strip()
    pre = ZIP_PREFIX.get(str(state or "").upper())
    return bool(z and pre and not z.startswith(pre))


def clean_year(v) -> int | None:
    try:
        y = int(float(str(v).strip()))
    except (TypeError, ValueError):
        return None
    return y if 1700 < y <= THIS_YEAR + 1 else None


def clean_date(v) -> str | None:
    """YYYY-MM-DD from the cache/file spellings; None for placeholders and future dates."""
    s = str(v or "").strip()
    if not s:
        return None
    y = mo = d = None
    m = re.match(r"((?:19|20)\d\d)[-/]?(\d\d)[-/]?(\d\d)", s)
    if m:
        y, mo, d = (int(x) for x in m.groups())
    else:
        m = re.match(r"(\d{1,2})[-/](\d{1,2})[-/]((?:19|20)\d\d)", s)
        if not m:
            return None
        mo, d, y = (int(x) for x in m.groups())
    try:
        dt = datetime(y, mo, d)
    except ValueError:
        return None
    if dt.date() > datetime.now(timezone.utc).date() or (y, mo, d) == (1900, 1, 1) or y < 1901:
        return None
    return dt.date().isoformat()


def one(values):
    """The single distinct non-empty value, else None (two records that disagree give nothing)."""
    s = {v for v in values if v not in (None, "")}
    return s.pop() if len(s) == 1 else None


def read_points(path) -> dict:
    """{(state, county, norm id): (answer, source)} from fetch_parcel_points.py."""
    out = {}
    if path and Path(path).is_file():
        for line in open(path):
            e = json.loads(line)
            if e.get("answer"):
                out[(e["state"], e["county"], e["id"])] = (e["answer"], e["source"])
    drop_default_dates(out)
    return out


def drop_default_dates(points: dict) -> None:
    """A sale date that a large share of one county's parcels carry is the county's filler, not a sale."""
    total, seen = Counter(), Counter()
    for (state, county, _), (ans, _source) in points.items():
        total[(state, county)] += 1
        seen[(state, county, (ans.get("attrs") or {}).get("saledate"))] += 1
    for (state, county, _), (ans, _source) in points.items():
        d = (ans.get("attrs") or {}).get("saledate")
        if d and seen[(state, county, d)] >= 20 and seen[(state, county, d)] > 0.1 * total[(state, county)]:
            del ans["attrs"]["saledate"]


def postal_pairs(cache_files) -> set:
    """{(CITY, zip)} and {(state, county FIPS, CITY)} from addresses the Census geocoder matched."""
    out: set = set()
    for path in cache_files:
        if not Path(path).is_file():
            continue
        for line in open(path):
            a = json.loads(line).get("a")
            parts = [p.strip() for p in a[0].split(",")] if a else []
            if len(parts) >= 4:
                city = parts[-3].upper()
                out.add((city, parts[-1][:5]))
                out.add((a[4], a[5], city))
    return out


def fitting_situs(r: dict, city: str | None, zp: str | None, fit, pairs: set, fips: dict,
                  need_point: bool) -> tuple[str | None, str | None]:
    """(city, zip) from a parcel layer or county file, each kept only when it fits where the row is:
    the ZIP must be the ZIP area at the point, the city one the Census geocoder knows for that ZIP or
    county. With no point, a county file's value stands and a layer's does not (`need_point`)."""
    lat, lon = r["latitude"], r["longitude"]
    if lat is None or fit.in_county(r["state"], r["county"], lat, lon) is False:
        lat, lon = r["fills"].get("latitude"), r["fills"].get("longitude")
    if lat is None:
        return (None, None) if need_point else (city, zp)
    here = fit.zip_at(lat, lon)
    county = (STATE_FIPS.get(r["state"]), fips.get((r["state"], r["county"])))
    ok_zip = zp if zp and zp == here else None
    ok_city = city if city and ((city.upper(), here) in pairs or (*county, city.upper()) in pairs) else None
    return ok_city, ok_zip


def point_of(r: dict, points: dict) -> tuple[dict, str] | None:
    """The fetched parcel answer for a row whose parcel id may be read, else None."""
    if r["block"] or not points:
        return None
    got = points.get((r["state"], r["county"], pc._norm_id(r["parcel_id"])))
    if got and other_property(r, got[0].get("attrs") or {}):
        return None
    return got


def other_property(r: dict, attrs: dict) -> bool:
    """Owner and numbered street both disagree with the parcel record: the row's parcel id is doubtful."""
    mine, theirs = str(r.get("street_address") or ""), str(attrs.get("siteadd") or "")
    owner, listed = str(r.get("owner_name") or ""), str(attrs.get("ownname") or "")
    return bool(owner and listed and not af.owners_agree(owner, listed)
                and has_house_number(mine) and has_house_number(theirs)
                and same_street_address(mine, theirs) is False)


def layer_city(v) -> str:
    """A situs city as the layer spells it, or '' for the county's own name and other filler."""
    s = " ".join(str(v or "").split()).upper()
    return "" if not s or "COUNTY" in s or "UNINCORP" in s or not re.fullmatch(r"[A-Z][A-Z .'-]{2,}", s) else s


def layer_record(ans: dict, source: str) -> dict:
    a = ans.get("attrs") or {}
    zp = str(a.get("szip") or "").strip()[:5]
    return {"source": source, "year_built": a.get("structyear"), "sale_date": a.get("saledate"),
            "city": layer_city(a.get("scity")), "zip": zp if len(zp) == 5 and zp.isdigit() else ""}


def step_points(rows: list[dict], points: dict, fit=None) -> None:
    """R44 and R29 from the parcel itself: its centroid, and its land and building value."""
    for r in rows:
        got = point_of(r, points) if r["tier"] != "other" else None
        if not got:
            continue
        ans, source = got
        if r["latitude"] is None and r["longitude"] is None \
                and (fit is None or fit.in_county(r["state"], r["county"], ans["lat"], ans["lon"]) is not False):
            r["fills"]["latitude"], r["fills"]["longitude"] = ans["lat"], ans["lon"]
            r["src"]["point"] = "parcel_centroid: " + source
        a = ans.get("attrs") or {}
        held = None
        try:
            held = pc.lookup(r["county"], r["parcel_id"], r["state"])
        except Exception:  # noqa: BLE001 - one bad cache must not stop the run
            pass
        rec = {"property_kind": r.get("property_kind"), "market_value": r.get("market_value"),
               "year_built": r.get("year_built") or clean_year(a.get("structyear"))
               or clean_year((held or {}).get("year_built"))}
        split = value_split(rec, cache={"land_value": a.get("landval"), "improvement_value": a.get("improvval"),
                                        "market_value": a.get("parval")},
                            totals=((held or {}).get("market_value"),))
        if split:
            r["fills"]["value_split"] = dict(split, source=source)


# ------------------------------------------------------------------------------------ plan

COLS = ("id", "dedupe_key", "state", "county", "parcel_id", "source")
DOC = ("street_address", "city", "zip_code", "latitude", "longitude", "year_built", "owner_name",
       "listing_type", "property_kind", "market_value")
RAW = ("parcel_from_geo", "resolved_from_name", "name_resolution", "lis_pendens_resolution",
       "parcel_resolution", "address_was_owner_mailing", "situs_nulled", "parcel_from_address",
       "last_sale", "gis", "cama", "assessor_card", "tenure", "geocode_source", "geo_precision")


def read_rows(ro) -> list[dict]:
    """HOT/WARM rows, plus any tier's rows whose ZIP belongs to the other state."""
    sel = ",".join(COLS) + "," + ",".join(f"json_extract(doc,'$.{k}')" for k in DOC) + "," + \
          ",".join(f"json_extract(doc,'$.raw.{k}')" for k in RAW) + \
          ",json_extract(doc,'$.raw.distress_stack.tier')"
    z = "json_extract(doc,'$.zip_code')"
    where = ("json_extract(doc,'$.raw.distress_stack.tier') in ('HOT','WARM') or "
             f"(state='NC' and {z}<>'' and substr({z},1,2) not in ('27','28')) or "
             f"(state='SC' and {z}<>'' and substr({z},1,2)<>'29')")
    out = []
    n = len(COLS) + len(DOC)
    for row in ro.execute(f"select {sel} from listings where {where}"):
        r = dict(zip(COLS + DOC, row[:n]))
        raw = {}
        for k, v in zip(RAW, row[n:-1]):
            if v is None:
                continue
            try:
                raw[k] = json.loads(v) if isinstance(v, str) and v[:1] in "{[" else v
            except ValueError:
                raw[k] = v
        r["raw"] = raw
        r["tier"] = row[-1] if row[-1] in ("HOT", "WARM") else "other"
        r["state"] = str(r["state"] or "").upper()
        r["county"] = norm_county(r["county"])
        r["fills"], r["why"], r["src"] = {}, {}, {}
        out.append(r)
    return out


def suspicious_keys(ro) -> set:
    q = ("select dedupe_key from listings where dedupe_key like 'parcel:%' and "
         "json_extract(doc,'$.street_address') glob '[1-9]*' group by dedupe_key "
         "having count(distinct upper(json_extract(doc,'$.street_address')))>=4")
    return {k for (k,) in ro.execute(q)}


def parcel_block(r: dict, suspicious: set) -> str | None:
    """Why no parcel record may be read for this row."""
    if not (r["parcel_id"] or "").strip():
        return "no parcel id on the row"
    if not county_in_state(r["county"], r["state"]):
        return "county on the row is not a county of its state"
    if r["listing_type"] == "tax_sale_overage":
        return "surplus row: the parcel now belongs to the buyer"
    if r["dedupe_key"] in suspicious:
        return "parcel id is shared by many different addresses"
    why = af.parcel_id_provenance_block(r["raw"])
    return why.replace("_", " ") if why else None


def sc_files(data: Path, want: dict) -> dict:
    """{(state, county, norm id): [record]} from the SC county mailing and CAMA files."""
    out = defaultdict(list)
    scm = af._ro(data / "sc_parcel_mailing.db")
    sc = af._ro(data / "sc_cama.db")
    for (state, county), ids in want.items():
        if state != "SC":
            continue
        for k1, k2, k3, yb, sd, amt, city, zp, st in scm.execute(
                "select parcel_key,alt_key,parcel_raw,year_built,sale_date,sale_amount,situs_city,"
                "situs_zip,situs_street from sc_parcel_mailing where state=? and county=?",
                (state, county)):
            for n in {pc._norm_id(k1), pc._norm_id(k2), pc._norm_id(k3)} & ids:
                out[(state, county, n)].append({
                    "source": "sc_parcel_mailing", "year_built": yb, "sale_date": sd,
                    "sale_price": amt, "city": (city or "").strip(), "zip": (zp or "").strip()[:5],
                    "street": st})
        for tms, md, yb, sd in sc.execute(
                "select tms,map_digits,year_built,sale_date from sc_cama where state=? and county=?",
                (state, county)):
            for n in {pc._norm_id(tms), pc._norm_id(md)} & ids:
                out[(state, county, n)].append({"source": "sc_cama", "year_built": yb, "sale_date": sd})
    return out


def has_sale(r: dict) -> bool:
    gis = r["raw"].get("gis") or {}
    gls = gis.get("last_sale") if isinstance(gis, dict) else None
    ls = r["raw"].get("last_sale") or {}
    return bool((isinstance(ls, dict) and ls.get("date")) or (isinstance(gls, dict) and gls.get("date"))
                or r["raw"].get("tenure"))


def step_addresses(rows: list[dict], points: dict | None = None) -> None:
    """R25: numbered street from parcel data, owner-agreement rules of address_fill_dry_run."""
    want = defaultdict(set)
    todo = []
    for r in rows:
        if r["tier"] == "other" or has_house_number(r["street_address"]):
            continue
        if r["block"]:
            r["why"]["street"] = r["block"]
            continue
        r["cands"] = pc._lookup_candidates(r["parcel_id"])
        want[(r["state"], r["county"])].update(k for k, _ in r["cands"])
        todo.append(r)
    hits, cama = af.load_sources(want)
    for r in todo:
        got = point_of(r, points or {})
        a = (got[0].get("attrs") or {}) if got else {}
        if a.get("siteadd"):
            # the layer joins the same owner-agreement test as every held county file
            rec = (got[1], a.get("ownname"), a.get("siteadd"))
            bucket = hits[(r["state"], r["county"])][r["cands"][0][0]]
            if rec not in bucket:
                bucket.append(rec)
        k = (r["state"], r["county"])
        ch = {c: cama[k][c] for c, _ in r["cands"] if c in cama[k]} if k in cama else {}
        arow = {"street": af._clean(r["street_address"]), "owner": af._clean(r["owner_name"]), "raw": r["raw"]}
        status, d = af.decide(arow, r["cands"], hits[k], ch)
        if status == "plan":
            r["fills"]["street_address"] = d["address"]
            r["src"]["street"] = d["source"]
        else:
            r["why"]["street"] = {"no_parcel_hit": "parcel not in a held county file",
                                  "hit_no_numbered_address": "county publishes no numbered address"
                                  }.get(status, "not filled: " + status.replace("_", " "))


def step_facts(rows: list[dict], data: Path, points: dict | None = None, fit=None,
               pairs: set | None = None, fips: dict | None = None) -> dict:
    """R48: year built and last sale. Returns {row id: (city, zip, source)} for SC situs."""
    want = defaultdict(set)
    hw = [r for r in rows if r["tier"] != "other"]
    for r in hw:
        if not r["block"]:
            want[(r["state"], r["county"])].update(k for k, _ in pc._lookup_candidates(r["parcel_id"]))
    sc = sc_files(data, want)
    situs = {}
    for r in hw:
        raw = r["raw"]
        recs = []
        if not r["block"]:
            try:
                hit = pc.lookup(r["county"], r["parcel_id"], r["state"])
            except Exception:  # noqa: BLE001 - one bad cache must not stop the run
                hit = None
            if hit:
                recs.append(dict(hit, source="parcel_cache"))
            seen = set()
            for n, _ in pc._lookup_candidates(r["parcel_id"]):
                for rec in sc.get((r["state"], r["county"], n), ()):
                    if id(rec) not in seen:
                        seen.add(id(rec))
                        recs.append(rec)
                if seen:
                    break
        got = point_of(r, points or {})
        if got and (got[0].get("attrs") or {}):
            recs.append(layer_record(*got))
        none = r["block"] or ("parcel not in a held county file" if not recs else
                              "not published in the held county files")
        city = one(x.get("city", "").upper() for x in recs)
        zp = one(x.get("zip", "") for x in recs)
        if (city or zp) and not wrong_state_zip(r["state"], zp):
            source = next(x["source"] for x in recs if x.get("city") or x.get("zip"))
            zp = zp if zp and zp.isdigit() else None
            if fit is not None:
                city, zp = fitting_situs(r, city, zp, fit, pairs or set(), fips or {},
                                         need_point=source.startswith("NC OneMap"))
            if city or zp:
                situs[r["id"]] = (city.title() if city else None, zp, source)

        if not r["year_built"]:
            held = [("row." + k, clean_year((raw.get(k) or {}).get("year_built")))
                    for k in ("gis", "cama", "assessor_card") if isinstance(raw.get(k), dict)]
            held += [(x["source"], clean_year(x.get("year_built"))) for x in recs]
            years = {y for _, y in held if y}
            if len(years) == 1:
                r["fills"]["year_built"] = years.pop()
                r["src"]["year_built"] = next(s for s, y in held if y)
            else:
                r["why"]["year_built"] = "held sources disagree" if years else none

        if not has_sale(r) or not (raw.get("last_sale") or {}):
            pick = None
            for x in recs:
                d = clean_date(x.get("sale_date"))
                if not d or (r["state"], r["county"], d) in FILLER_SALE_DATES:
                    continue
                amt = pc.sale_amount(x.get("sale_price"))
                cand = (d, amt if amt and amt > 1000 else None, x["source"])
                if pick is None or (cand[0], cand[1] or 0) > (pick[0], pick[1] or 0):
                    pick = cand
            if pick and not has_sale(r):
                r["fills"]["sale"] = {"date": pick[0], "amount": pick[1]}
                r["src"]["sale"] = pick[2]
            elif not has_sale(r):
                # the row's own CAMA block may hold a date that was never surfaced
                d = clean_date((raw.get("cama") or {}).get("last_sale_date"))
                if d:
                    amt = pc.sale_amount((raw.get("cama") or {}).get("last_sale_price"))
                    r["fills"]["sale"] = {"date": d, "amount": amt if amt and amt > 1000 else None}
                    r["src"]["sale"] = "row.cama"
                else:
                    r["why"]["sale"] = none
    return situs


def census_batch(rows: list[tuple]) -> dict | None:
    """rows: (ref, street, city, state, zip). {ref: (matched, exact, lat, lon, stfips, cofips)}."""
    import httpx
    buf = io.StringIO()
    csv.writer(buf).writerows(rows)
    try:
        r = httpx.post(CENSUS_URL, data={"benchmark": "Public_AR_Current", "vintage": "Current_Current"},
                       files={"addressFile": ("a.csv", buf.getvalue(), "text/csv")}, timeout=600.0)
        if r.status_code in (403, 429):
            raise SystemExit(f"Census refused ({r.status_code}); stopping")
        if r.status_code != 200:
            return None
    except SystemExit:
        raise
    except Exception:  # noqa: BLE001
        return None
    out = {}
    for row in csv.reader(io.StringIO(r.text)):
        if len(row) >= 10 and row[2] == "Match" and "," in row[5]:
            lon, lat = row[5].split(",")[:2]
            out[int(row[0])] = (row[4], row[3] == "Exact", float(lat), float(lon), row[8], row[9])
    return out


def accept(r: dict, got: tuple, fips: dict) -> tuple[str, str] | None:
    """(city, zip) when the match is this address in this county."""
    matched, exact, lat, lon, stf, cof = got
    parts = [p.strip() for p in matched.split(",")]
    if len(parts) < 4:
        return None
    street, city, zip5 = parts[0], parts[-3], parts[-1][:5]
    cur = r["fills"].get("street_address") or r["street_address"] or ""
    if not cur.split() or street.split()[:1] != cur.split()[:1]:
        return None
    if stf != STATE_FIPS.get(r["state"]) or cof != fips.get((r["state"], r["county"])):
        return None
    zip_ok = bool(r["zip"]) and r["zip"] == zip5
    city_ok = bool(r["city"]) and r["city"].upper() == city.upper()
    if (r["zip"] or r["city"]) and not (zip_ok or city_ok):
        return None
    if not exact and street_words(cur) != street_words(street):
        return None
    return city.title(), zip5


def step_location(rows: list[dict], situs: dict, fips: dict, shared: set, offline: bool,
                  cache_file: Path, pause: float = 2.0) -> None:
    """R44. A held SC situs city/ZIP first, then Census for numbered streets."""
    cached = {}
    if cache_file.exists():
        for line in open(cache_file):
            j = json.loads(line)
            cached[tuple(j["q"])] = tuple(j["a"]) if j["a"] else None
    want = []
    for r in rows:
        r["zip"] = str(r["zip_code"] or "").strip()[:5]
        r["city"] = str(r["city"] or "").strip()
        if wrong_state_zip(r["state"], r["zip"]):
            r["fills"]["clear_zip"] = r["zip_code"]
            r["zip"] = ""
        if r["tier"] == "other":
            continue
        got = situs.get(r["id"])
        if got:
            if got[0] and not r["city"]:
                r["fills"]["city"] = r["city"] = got[0]
                r["src"]["city"] = got[2]
            if got[1] and not r["zip"]:
                r["fills"]["zip_code"] = r["zip"] = got[1]
                r["src"]["zip"] = got[2]
        if (r["latitude"] is not None or "latitude" in r["fills"]) and r["zip"] and r["city"]:
            continue
        street = r["fills"].get("street_address") or r["street_address"]
        deny = r["source"].split(".")[-1] in rp.DENY_SOURCES and "street_address" not in r["fills"]
        why = ("no numbered street address" if not has_house_number(street) or rp.parse_street(street)[0] is None
               else "source street may be a mailing address" if deny
               else "county on the row is not a county of its state" if (r["state"], r["county"]) not in fips
               else None)
        if why:
            r["why"]["location"] = why
            continue
        r["q"] = (str(street).strip(), r["city"], r["state"], r["zip"])
        want.append(r)
    ask = sorted({r["q"] for r in want if r["q"] not in cached})
    print(f"census: {len(want):,} rows, {len(ask):,} new addresses", flush=True)
    fails = 0
    if ask and not offline:
        with open(cache_file, "a") as f:
            for off in range(0, len(ask), CHUNK):
                part = ask[off:off + CHUNK]
                res = census_batch([(i, *q) for i, q in enumerate(part)])
                if res is None:
                    fails += 1
                    print(f"census chunk {off} failed ({fails})", flush=True)
                    if fails >= 3:
                        break
                    time.sleep(30)
                    continue
                fails = 0
                for i, q in enumerate(part):
                    cached[q] = res.get(i)
                    f.write(json.dumps({"q": q, "a": res.get(i)}) + "\n")
                f.flush()
                print(f"census {off + len(part):,}/{len(ask):,}", flush=True)
                time.sleep(pause)
    for r in want:
        q = r["q"]
        if q not in cached:
            r["why"]["location"] = "geocoder not run yet"
            continue
        got = cached[q]
        ok = got and accept(r, got, fips)
        if not ok:
            r["why"]["location"] = "US Census geocoder has no match for this address in this county"
            continue
        city, zip5 = ok
        lat, lon = got[2], got[3]
        at = (r["latitude"], r["longitude"]) if r["latitude"] is not None else \
            (r["fills"].get("latitude"), r["fills"].get("longitude"))
        have = at[0] is not None
        if have and (round(at[0], 5), round(at[1], 5)) not in shared and \
                max(abs(at[0] - lat), abs(at[1] - lon)) > NEAR_DEG:
            r["why"]["location"] = "geocoder match is far from the point on the row"
            continue
        if not have:
            r["fills"]["latitude"], r["fills"]["longitude"] = lat, lon
            r["src"]["point"] = "us_census_geocoder"
        if not r["city"]:
            r["fills"]["city"] = city
            r["src"]["city"] = "us_census_geocoder"
        if not r["zip"] and not wrong_state_zip(r["state"], zip5):
            r["fills"]["zip_code"] = zip5
            r["src"]["zip"] = "us_census_geocoder"


def plan(args) -> int:
    data = Path(args.data)
    af.DATA, af.GW_FILE = data, data / "greenwood_cama_layer9.jsonl.gz"
    pc.CACHE_DIR = data / "parcel_cache"
    ro = sqlite3.connect(f"file:{args.board}?mode=ro", uri=True)
    rows = read_rows(ro)
    print(f"rows read: {len(rows):,}", flush=True)
    susp = suspicious_keys(ro)
    for r in rows:
        r["block"] = parcel_block(r, susp)
    shared = el.shared_points([(r["latitude"], r["longitude"]) for r in rows if r["latitude"] is not None])
    points = read_points(args.points)
    fit, fips = geo_fit.load(data), county_fips(data)
    out = Path(args.out)
    pairs = postal_pairs({data / "location_fill" / "census_cache.jsonl", out.parent / "census_cache.jsonl"})
    step_points(rows, points, fit)
    step_addresses(rows, points)
    print("addresses done", flush=True)
    situs = step_facts(rows, data, points, fit, pairs, fips)
    print("facts done", flush=True)
    out.parent.mkdir(parents=True, exist_ok=True)
    step_location(rows, situs, fips, shared, args.offline,
                  out.parent / "census_cache.jsonl")
    fills, why = Counter(), Counter()
    with open(out, "w") as f:
        for r in rows:
            if r["tier"] != "other":
                if not has_house_number(r["fills"].get("street_address") or r["street_address"]):
                    r["why"].setdefault("street", r["block"] or "not published in the held county files")
                if r["latitude"] is None and "latitude" not in r["fills"]:
                    r["why"].setdefault("location", "no parcel centroid held and no address match")
            elif "clear_zip" not in r["fills"]:
                continue
            if not r["fills"] and not r["why"]:
                continue
            fills.update(r["fills"].keys())
            why.update(f"{k}: {v}" for k, v in r["why"].items())
            f.write(json.dumps({"id": r["id"], "key": r["dedupe_key"], "owner": r["owner_name"],
                                "fills": r["fills"], "src": r["src"], "why": r["why"]}) + "\n")
    summary = {"rows_read": len(rows), "fills": dict(fills), "unknown": dict(why.most_common())}
    out.with_suffix(".summary.json").write_text(json.dumps(summary, indent=1))
    print(json.dumps(summary, indent=1))
    return 0


# ------------------------------------------------------------------------------------ apply

UNKNOWN_OF = {"street_address": "street", "year_built": "year_built", "last_sale": "sale",
              "latitude": "location", "value_split": "value_split"}


SOURCE_OF = {"street_address": "street", "zip_code": "zip", "latitude": "point", "longitude": "point",
             "last_sale": "sale"}


def merged_note(prior, note: dict) -> dict:
    """raw.location_fill keeps what earlier runs filled and from where; a reason goes only once filled."""
    if not isinstance(prior, dict):
        return note
    out = dict(prior, at=note["at"])
    if prior.get("at") and prior.get("at") != note["at"]:
        out["first_at"] = prior.get("first_at") or prior["at"]
    for k, v in note.items():
        if k not in ("at", "filled", "source", "unknown"):
            out[k] = v
    filled = sorted(set(prior.get("filled") or ()) | set(note.get("filled") or ()))
    if filled:
        out["filled"] = filled
        # only what this run wrote may rename a source; the rest keeps where it first came from
        written = {SOURCE_OF.get(f, f) for f in note.get("filled") or ()}
        source = {**(prior.get("source") or {}),
                  **{k: v for k, v in (note.get("source") or {}).items() if k in written}}
        if source:
            out["source"] = source
    unknown = {**(prior.get("unknown") or {}), **(note.get("unknown") or {})}
    for f in filled:
        unknown.pop(UNKNOWN_OF.get(f, f), None)
    out.pop("unknown", None)
    if unknown:
        out["unknown"] = unknown
    return out


def build_entry(p: dict, rec: dict, key: str, ro, claimed: set, stamp: str, counts: Counter) -> dict | None:
    """The fill-only change for one row as it stands NOW, in enrich_landed's plan-entry shape."""
    raw = rec.get("raw") or {}
    fills, fields, identity, raw_new = p["fills"], {}, {}, {}
    done = {}
    bad_zip = fills.get("clear_zip")
    if bad_zip and rec.get("zip_code") == bad_zip:
        identity["zip_code"] = None
        done["removed_zip"] = {"zip": bad_zip, "reason": "ZIP belongs to the other state"}
    if fills.get("street_address") and not has_house_number(rec.get("street_address")):
        if af._clean(rec.get("owner_name")) == af._clean(p.get("owner")):
            identity["street_address"] = fills["street_address"]
            raw_new["situs_address_source"] = f"{KEY}:{p['src']['street']}"
        else:
            counts["skipped: owner changed"] += 1
    if fills.get("zip_code") and (not rec.get("zip_code") or "zip_code" in identity):
        identity["zip_code"] = fills["zip_code"]
    if fills.get("city") and not rec.get("city"):
        fields["city"] = fills["city"]
    if fills.get("latitude") is not None and rec.get("latitude") is None:
        fields["latitude"], fields["longitude"] = fills["latitude"], fills["longitude"]
        raw_new["geocode_source"] = ("parcel_centroid" if str(p["src"].get("point", "")).startswith("parcel_centroid")
                                     else "us_census_batch")
    if fills.get("year_built") and not rec.get("year_built"):
        fields["year_built"] = fills["year_built"]
    if fills.get("value_split") and not raw.get("value_split"):
        # reconciled with the county total at plan time; a row may have gained a year built since
        split = dict(fills["value_split"])
        if split.get("building_value") == 0 and has_building(
                dict(rec, year_built=rec.get("year_built") or fills.get("year_built"))):
            split["building_value"] = None
        if split.get("land_value") or split.get("building_value"):
            raw_new["value_split"] = split
    sale = fills.get("sale")
    if sale:
        gis = dict(raw.get("gis") or {})
        ls = dict(gis.get("last_sale") or {})
        if not ls.get("date"):
            ls["date"] = sale["date"]
            if sale["amount"] and not ls.get("amount"):
                ls["amount"] = sale["amount"]
            ls["source"] = p["src"]["sale"]
            gis["last_sale"] = ls
            raw_new["gis"] = gis
            if not (raw.get("last_sale") or {}):
                shim = Listing.model_construct(raw={"gis": gis, "cama": raw.get("cama")},
                                               market_value=rec.get("market_value"))
                enrich_last_sale([shim])
                out = shim.raw.get("last_sale") or {"date": sale["date"], "amount": None,
                                                    "basis": "date_only", "source": p["src"]["sale"]}
                raw_new["last_sale"] = out

    new_key = key
    if identity:
        li = Listing.model_validate(dict(rec, **identity))
        new_key = li.dedupe_key()
        if new_key != key and (new_key in claimed or ro.execute(
                "SELECT 1 FROM listings WHERE dedupe_key=? AND id<>? LIMIT 1", (new_key, p["id"])).fetchone()):
            counts["identity fill refused: another row already has that key"] += 1
            done["not_written"] = "another row already is this address"
            identity, new_key = {}, key
            raw_new.pop("situs_address_source", None)
            done.pop("removed_zip", None)
        claimed.add(new_key)

    note = {"at": stamp}
    filled = sorted(set(fields) | set(identity) | ({"last_sale"} if "gis" in raw_new else set())
                    | ({"value_split"} & set(raw_new)))
    if filled:
        note["filled"] = filled
        note["source"] = p["src"]
    if p["why"]:
        note["unknown"] = p["why"]
    note.update(done)
    if not (fields or identity or raw_new or p["why"]):
        return None
    prior = raw.get(KEY)
    if not (fields or identity or raw_new) and isinstance(prior, dict) and prior.get("unknown") == p["why"]:
        return None
    raw_new[KEY] = merged_note(prior, note)
    changed = list(fields) + list(identity)
    for f in changed:
        counts["fill " + f] += 1
    if "gis" in raw_new:
        counts["fill last_sale"] += 1
    if "value_split" in raw_new:
        counts["fill value_split"] += 1
    return {"id": p["id"], "key": key, "source_url": rec.get("source_url"), "identity": identity,
            "fields": fields, "raw": raw_new, "before": {f: rec.get(f) for f in changed},
            "raw_before": {k: raw[k] for k in raw_new if k in raw}}


def apply(args) -> int:
    db = board_db.db_path()
    if not db or not Path(db).exists():
        print("REFUSED: set BOARD_DB to the board database")
        return 2
    root = Path(db).resolve().parent
    docs = root / "docs"
    ro = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    from foreclosure_scraper.web_artifact import board_lock
    lock = board_lock(root, owner=KEY) if args.apply else contextlib.nullcontext()
    stamp = datetime.now(timezone.utc).date().isoformat()
    undo = Path(args.undo or root / "data" / "undo" /
                f"{KEY}_{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}.jsonl")
    counts: Counter = Counter()
    claimed: set = set()
    with open(args.plan) as f:
        items = [json.loads(x) for x in f]
    with lock:
        if args.apply:
            undo.parent.mkdir(parents=True, exist_ok=True)
        for off in range(0, len(items), 2000):
            part = items[off:off + 2000]
            cur = {i: (k, rec) for i, k, rec in el.load_chunk(ro, [p["id"] for p in part])}
            entries = []
            for p in part:
                got = cur.get(p["id"])
                if not got or got[0] != p["key"]:
                    counts["skipped: row gone or key changed"] += 1
                    continue
                e = build_entry(p, got[1], got[0], ro, claimed, stamp, counts)
                if e:
                    entries.append(e)
            counts["rows to write"] += len(entries)
            if args.apply and entries:
                with open(undo, "a") as u:
                    u.writelines(el.undo_line(e) + "\n" for e in entries)
                counts.update(el.write_plans(entries, docs, ro))
    print(("APPLIED" if args.apply else "DRY RUN, nothing written"), json.dumps(dict(counts), indent=1))
    if args.apply:
        print("undo file:", undo)
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("cmd", choices=["plan", "apply", "undo"])
    ap.add_argument("--board", default=os.environ.get("BOARD_DB") or str(REPO / "board.db"))
    ap.add_argument("--data", default=str(REPO / "data"))
    ap.add_argument("--out", default="")
    ap.add_argument("--plan", default="")
    ap.add_argument("--undo", default="")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--offline", action="store_true")
    ap.add_argument("--points", default="", help="fetch_parcel_points.py answers (parcel centroid and facts)")
    a = ap.parse_args(argv)
    a.out = a.out or str(Path(a.data) / "location_fill" / "plan.jsonl")
    a.plan = a.plan or a.out
    if a.cmd == "plan":
        return plan(a)
    if a.cmd == "apply":
        return apply(a)
    db = board_db.db_path()
    ro = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    root = Path(db).resolve().parent
    from foreclosure_scraper.web_artifact import board_lock
    with board_lock(root, owner=KEY + "_undo") if a.apply else contextlib.nullcontext():
        print(dict(el.run_undo(Path(a.undo), ro, root / "docs", a.apply)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
