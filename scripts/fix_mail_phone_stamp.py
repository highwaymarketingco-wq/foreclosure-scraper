#!/usr/bin/env python3
"""Three board faults found by the HOT audit (2026-12-31), fixed board-wide. Dry run by default.

mail   NC owner_mailing strings (street suffixes are not states) with neither a state nor a ZIP (the county layer config asked for
       the city only). The state and ZIP are appended only when the county's own records hold the
       same street + city with exactly one state and 5-digit ZIP (--ref-dir).
phone  owner_phone is do_not_dial and an alternate is the county's own contact for the same owner
       of record: the county number becomes primary, the rejected one moves to alternates.
stamp  raw.call_ready recomputed with today's rules wherever it differs.

  python scripts/fix_mail_phone_stamp.py --ref-dir DIR              # dry run
  python scripts/fix_mail_phone_stamp.py --ref-dir DIR --apply
  python scripts/fix_mail_phone_stamp.py --undo data/undo/<file>.jsonl --apply

--ref-dir holds <County>.json: a list of rows, mailing street parts first, then city, state, ZIP
(--build-ref writes it: Rutherford from its county layer, other counties from NC OneMap).
"""
from __future__ import annotations

import argparse
import copy
import json
import re
import sys
import time
import urllib.parse
import urllib.request
from collections import Counter
from datetime import date
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))

from foreclosure_scraper import board_db  # noqa: E402
from foreclosure_scraper.call_ready import _ZIP, call_ready, has_state  # noqa: E402
from foreclosure_scraper.enrichment_county_phone import (  # noqa: E402
    county_pairs, county_tables, promote_county_alternate, shared_numbers, table_shared)
from foreclosure_scraper.mailing_shape import mailing_of  # noqa: E402
from foreclosure_scraper.web_artifact import board_lock, patch_rows_by_id  # noqa: E402

UNDO_DIR = REPO / "data" / "undo"
ONEMAP = "https://services.nconemap.gov/secure/rest/services/NC1Map_Parcels/FeatureServer/1/query"
RUTHERFORD = ("https://gis.rutherfordcountync.gov/server/rest/services/TemplateSite/"
              "SearchableLayers/MapServer/1/query")
SUFFIX = {"ROAD": "RD", "STREET": "ST", "DRIVE": "DR", "AVENUE": "AVE", "LANE": "LN",
          "COURT": "CT", "CIRCLE": "CIR", "HIGHWAY": "HWY", "BOULEVARD": "BLVD", "PLACE": "PL"}
STAMP_KEYS = ("lane", "tier", "mail", "phone", "unmet")
#: first three ZIP digits by state (USPS), for the states county rolls mail to
ZIP3 = {s: [tuple(map(int, r.split("-"))) if "-" in r else (int(r), int(r)) for r in v.split()]
        for s, v in (x.split(":") for x in (
            "AL:350-369;AK:995-999;AZ:850-865;AR:716-729;CA:900-961;CO:800-816;CT:60-69;DE:197-199;"
            "DC:200-205 569;FL:320-349;GA:300-319 398-399;HI:967-968;ID:832-838;IL:600-629;IN:460-479;"
            "IA:500-528;KS:660-679;KY:400-427;LA:700-714;ME:39-49;MD:206-219;MA:10-27 55;MI:480-499;"
            "MN:550-567;MS:386-397;MO:630-658;MT:590-599;NE:680-693;NV:889-898;NH:30-38;NJ:70-89;"
            "NM:870-884;NY:5 100-149;NC:270-289;ND:580-588;OH:430-459;OK:730-749;OR:970-979;PA:150-196;"
            "PR:6-9;RI:28-29;SC:290-299;SD:570-577;TN:370-385;TX:750-799 885;UT:840-847;VT:50-59;"
            "VA:201 220-246;VI:8;WA:980-994;WV:247-268;WI:530-549;WY:820-831;GU:969;AE:90-98;"
            "AP:962-966;AA:340").split(";"))}


def zip_fits(state: str, zip5: str) -> bool:
    return any(lo <= int(zip5[:3]) <= hi for lo, hi in ZIP3.get(state, []))


def norm(text: str) -> str:
    s = re.sub(r"[^A-Z0-9 ]", " ", str(text or "").upper())
    s = re.sub(r"\bP ?O BOX\b", "PO BOX", re.sub(r"\s+", " ", s)).strip()
    return " ".join(SUFFIX.get(t, t) for t in s.split())


def build_index(rows: list) -> dict:
    """norm(street + city) -> {(state, zip5)}; norm(street) alone -> {(city, state, zip5)}."""
    full: dict = {}
    street: dict = {}
    for r in rows:
        vals = [str(v).strip() for v in r if v not in (None, "")]
        if len(r) < 4 or not all(str(v or "").strip() for v in r[-3:]):
            continue
        city, state, zp = (str(v).strip().upper() for v in r[-3:])
        z = re.match(r"\d{5}", zp)
        st = norm(" ".join(v for v in vals[:-3] if v.upper() != "NONE"))
        if not (z and st and zip_fits(state, z.group()) and z.group() not in ("00000", "99999")):
            continue
        full.setdefault(norm(f"{st} {city}"), set()).add((state, z.group()))
        street.setdefault(st, set()).add((norm(city), state, z.group()))
    return {"full": full, "street": street}


def needs_mail(rec: dict) -> str:
    """The row's mailing string when it has a number but neither state nor ZIP, else ''."""
    raw = rec.get("raw") or {}
    s = str(mailing_of(raw).get("mailing") or "").strip()
    if rec.get("state") != "NC" or not re.search(r"\d", s):
        return ""
    return "" if _ZIP.search(s) or has_state(s) else s


def block_disagrees(om: dict, county: str) -> str:
    """Why the mailing block is not the county roll's own string, or ''. Such a row is left."""
    src = str(om.get("source") or "")
    if src.endswith("_county_gis") and src != f"{county.lower()}_county_gis":
        return "block sourced from another county"
    street = norm(om.get("street") or "")
    if str(om.get("zip") or "").strip() or (street and street not in norm(om.get("mailing"))):
        return "block holds its own different address"
    return ""


def fill_mail(s: str, index: dict) -> tuple[str, str, str]:
    """(new string, state, how) or ('', '', why not)."""
    key = norm(s)
    hit = index["full"].get(key)
    if hit:
        if len(hit) != 1:
            return "", "", "county records disagree"
        state, z = next(iter(hit))
        return f"{s} {state} {z}", state, "street+city"
    hit = index["street"].get(key)
    if hit:
        if len(hit) != 1:
            return "", "", "street in more than one city"
        city, state, z = next(iter(hit))
        return f"{s} {city} {state} {z}", state, "street only, one city"
    return "", "", "not in county records"


def build_ref(county: str, out: Path) -> None:
    if county == "Rutherford":
        url, size = RUTHERFORD, 2000
        f = [f"Owner_Mailing_Address_{x}" for x in ("1", "2", "3", "City", "State", "Zip")]
        where = "Owner_Mailing_Address_Zip<>''"
    else:
        url, size = ONEMAP, 5000
        f = ["mailadd", "munit", "mcity", "mstate", "mzip"]
        where = f"cntyname='{county.replace(chr(39), '')}' AND mzip<>''"
    rows, off = [], 0
    while True:
        q = {"where": where, "outFields": ",".join(f), "returnGeometry": "false",
             "returnDistinctValues": "true", "orderByFields": ",".join(f),
             "resultOffset": off, "resultRecordCount": size, "f": "json"}
        req = urllib.request.Request(url + "?" + urllib.parse.urlencode(q),
                                     headers={"User-Agent": "parcel-cache"})
        j = json.load(urllib.request.urlopen(req, timeout=120))
        if "features" not in j:
            raise RuntimeError(f"{county}: {j.get('error')}")
        rows += [[x["attributes"].get(k) for k in f] for x in j["features"]]
        if not j["features"] or not j.get("exceededTransferLimit"):
            break
        off += len(j["features"])
        time.sleep(1)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(rows))
    print(f"{county}: {len(rows):,} county mailing records")


def write(patches: dict) -> int:
    """Call with the board lock held."""
    done, items = 0, list(patches.items())
    for i in range(0, len(items), 5000):
        chunk = dict(items[i:i + 5000])
        res = patch_rows_by_id(chunk, {"fix_mail_phone_stamp": f"{len(chunk)} ids"},
                               docs_dir=REPO / "docs")
        done += int(res.get("applied") or 0)
    return done


def unchanged_since(rows: list) -> list:
    """The undo rows whose values are still the ones the apply wrote."""
    want = {r["id"]: r for r in rows}
    keep = []
    for lid, _, rec in records():
        r = want.get(lid)
        if r and all((rec.get("raw") or {}).get(k) == v for k, v in r["new"].items()):
            keep.append(r)
    return keep


def records():
    conn = board_db.connect_ro(board_db.db_path())
    shared = board_db._Shared(conn)
    for lid, key, doc, refs in conn.execute("SELECT id, dedupe_key, doc, shared_refs FROM listings"):
        yield lid, key, shared.inflate(json.loads(doc), refs)


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if "--apply" in argv:
        # held from the first read to the last write, so no other writer's change is overwritten
        with board_lock(REPO, owner="fix_mail_phone_stamp", wait=1800, poll=10, exclusive=True):
            return run(argv)
    return run(argv)


def run(argv) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--undo", default="")
    ap.add_argument("--ref-dir", default=str(REPO / "data" / "mail_ref"))
    ap.add_argument("--county-tables-dir", default=str(REPO / "data" / "county_phone"),
                    help="cached county contact tables a promoted number is checked against")
    ap.add_argument("--build-ref", default="", help="comma list of NC counties to fetch into --ref-dir")
    ap.add_argument("--only", default="mail,phone,stamp")
    ap.add_argument("--plan-out", default="", help="JSON lines of every mail and phone change")
    ap.add_argument("--ids-out", default="", help="JSON list of rows whose mail or phone changes")
    args = ap.parse_args(argv)
    ref = Path(args.ref_dir)
    if args.build_ref:
        for co in args.build_ref.split(","):
            build_ref(co.strip(), ref / f"{co.strip()}.json")
        return 0
    if args.undo:
        rows = [json.loads(x) for x in Path(args.undo).read_text().splitlines() if x.strip()]
        keep = unchanged_since(rows)
        print(f"undo: {len(rows):,} rows; {len(rows) - len(keep):,} changed since and are left")
        rows = keep
        if args.apply:
            print(f"RESTORED: {write({r['id']: {'_expect_key': r['key'], 'raw': r['raw']} for r in rows}):,}")
        else:
            print("DRY RUN: nothing written.")
        return 0
    only = set(args.only.split(","))
    shared: set = set()
    tables = county_tables(Path(args.county_tables_dir))
    if "phone" in only:
        if not tables:
            print("no county contact table cached: no number will be promoted")
        shared = table_shared(tables) | shared_numbers(p for _, _, r in records()
                                for p in county_pairs((r.get("raw") or {}).get("owner_phone")))
    indexes: dict = {}
    today = date.today()
    c, patches, undo, plan, ids = Counter(), {}, [], [], []
    for lid, key, rec in records():
        raw = rec.get("raw")
        if not isinstance(raw, dict):
            continue
        new_raw: dict = {}
        old_raw: dict = {}
        work = rec
        s = needs_mail(rec) if "mail" in only else ""
        if s and block_disagrees(raw["owner_mailing"], rec.get("county") or ""):
            c[f"mail left: {block_disagrees(raw['owner_mailing'], rec.get('county') or '')}"] += 1
            s = ""
        if s:
            co = rec.get("county") or ""
            if co not in indexes:
                f = ref / f"{co}.json"
                indexes[co] = build_index(json.loads(f.read_text())) if f.exists() else None
            if indexes[co] is None:
                c["mail skipped: no county reference"] += 1
            else:
                new, state, how = fill_mail(s, indexes[co])
                if new:
                    om = copy.deepcopy(raw["owner_mailing"])
                    om["mailing"] = new
                    om["mail_state"] = state
                    om["out_of_state"] = state != rec.get("state")
                    om["state_zip_from"] = "county mailing records, same street and city"
                    old_raw["owner_mailing"] = raw["owner_mailing"]
                    new_raw["owner_mailing"] = om
                    plan.append({"id": lid, "county": co, "what": "mail", "old": s, "new": new, "how": how})
                    c[f"mail filled ({how})"] += 1
                else:
                    c[f"mail left: {how}"] += 1
        if "phone" in only and isinstance(raw.get("owner_phone"), dict):
            trial = {"owner_phone": copy.deepcopy(raw["owner_phone"])}
            got = promote_county_alternate(trial, rec.get("owner_name"), shared, tables)
            if got:
                old_raw["owner_phone"] = raw["owner_phone"]
                new_raw["owner_phone"] = trial["owner_phone"]
                plan.append({"id": lid, "county": rec.get("county"), "what": "phone",
                             "source": got.get("source"), "over": got.get("promoted_over")})
                c[f"phone promoted ({got.get('source')})"] += 1
        if new_raw:
            ids.append(lid)
            work = {**rec, "raw": {**raw, **new_raw}}
        old = raw.get("call_ready")
        if "stamp" in only and isinstance(old, dict):
            blk = call_ready(work, today)
            if "error" not in blk and any(blk.get(k) != old.get(k) for k in STAMP_KEYS):
                old_raw["call_ready"] = old
                new_raw["call_ready"] = blk
                c["call_ready restamped"] += 1
                c[f"  tier {old.get('tier')} -> {blk.get('tier')}"] += 1
                if old.get("mail") != blk.get("mail"):
                    c[f"  mail {old.get('mail')} -> {blk.get('mail')}"] += 1
                for u in set(blk.get("unmet") or []) - set(old.get("unmet") or []):
                    if old.get("tier") != "D" and blk.get("tier") == "D":
                        c[f"  dropped to D because {u}"] += 1
        if new_raw:
            patches[lid] = {"_expect_key": key, "raw": new_raw}
            undo.append({"id": lid, "key": key, "raw": old_raw, "new": new_raw})
    for k in sorted(c):
        print(f"  {k}: {c[k]:,}")
    print(f"rows to write: {len(patches):,}; rows with a mail or phone change: {len(ids):,}; "
          f"shared county numbers never promoted: {len(shared):,}")
    for path, text in ((args.plan_out, "".join(json.dumps(p) + "\n" for p in plan)),
                       (args.ids_out, json.dumps(ids))):
        if path:
            Path(path).parent.mkdir(parents=True, exist_ok=True)
            Path(path).write_text(text)
    if not args.apply:
        print("DRY RUN: nothing written.")
        return 0
    UNDO_DIR.mkdir(parents=True, exist_ok=True)
    path = UNDO_DIR / f"fix_mail_phone_stamp_{time.strftime('%Y%m%dT%H%M%S')}.jsonl"
    path.write_text("".join(json.dumps(u) + "\n" for u in undo))
    print(f"APPLIED: {write(patches):,} rows. undo file: {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
