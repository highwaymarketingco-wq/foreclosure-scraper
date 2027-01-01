#!/usr/bin/env python3
"""Point-in-polygon parcel ids (data/point_match_plan.json), carried by dedupe_key. Dry run by default.

The 2026-12-24 plan is keyed by bare row id, so nothing in it is trusted as it stands: each row that
still has no parcel id is read again, its point is asked of NC OneMap again, and the polygon must be
the planned parcel with the owner or street address agreeing. Held: point shared by another row
(geocoder centroid), no or several polygons, county differs, owner-only match on a single word or
against a different street address, placeholder id, another row already on that parcel.
Rows are read by SQL from board.db (mode=ro); the board is never loaded."""
import collections
import json
import os
import re
import sqlite3
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path

BOARD = Path(os.environ.get("BOARD_ROOT") or Path(__file__).resolve().parent.parent).resolve()
# The package must come from the board checkout: its BOARD_DB marker is found relative to its own files,
# and _data_items would otherwise put this worktree's src first.
sys.path.insert(0, str(BOARD / "src"))
from foreclosure_scraper.parcel_cache import _norm_id, is_placeholder_id  # noqa: E402
from foreclosure_scraper.situs_match import street_parts  # noqa: E402

import _data_items as D  # noqa: E402

D.ROOT = BOARD

URL = "https://services.nconemap.gov/secure/rest/services/NC1Map_Parcels/FeatureServer/1/query"
PACE = 2.5


# norm() and q() are copied from dryrun_point_in_polygon.py, which runs its whole job on import.
def norm(s):
    s = re.sub(r"[^A-Z0-9 ]", " ", (s or "").upper())
    s = re.sub(r"\b(JR|SR|II|III|IV|ET|AL|ETAL|ETUX|ETVIR|HEIRS|OF|EST|ESTATE|LLC|INC|THE|TRUSTEE|TRUST|LIFE|C|O)\b",
               " ", s)
    return set(s.split())


def q(lat, lon):
    """One point query on the open parcel layer. A refusal (401/403/429) stops the run."""
    p = dict(f="json", geometry=f"{lon},{lat}", geometryType="esriGeometryPoint", inSR=4326,
             spatialRel="esriSpatialRelIntersects", outFields="parno,ownname,ownname2,siteadd,cntyname",
             returnGeometry="false")
    for _ in range(3):
        try:
            d = json.load(urllib.request.urlopen(URL + "?" + urllib.parse.urlencode(p), timeout=60))
            if "features" in d:
                return [f["attributes"] for f in d["features"]]
            if (d.get("error") or {}).get("code") in (401, 403, 429, 498, 499):
                raise SystemExit("parcel layer refused the query; stopping")
        except urllib.error.HTTPError as e:
            if e.code in (401, 403, 429):
                raise SystemExit(f"parcel layer refused the query (HTTP {e.code}); stopping")
        except (OSError, ValueError):
            pass
        time.sleep(5)
    return None


def county(c):
    return (c or "").upper().replace(" COUNTY", "").strip()


def judge(owner, addr, cty, parno, feats, shared):
    """(None, tag) when the row may take `parno`, else (reason, None)."""
    if feats is None:
        return "held: query failed", None
    if not feats:
        return "held: no polygon at point", None
    if len(feats) > 1:
        return "held: several polygons at point", None
    a = feats[0]
    if county(a.get("cntyname")) and county(a.get("cntyname")) != county(cty):
        return "held: polygon in another county", None
    if _norm_id(a.get("parno")) != _norm_id(parno):
        return "held: point now gives a different parcel", None
    if shared:
        return "held: point shared with another row", None
    ow, po = norm(owner), norm(a.get("ownname")) | norm(a.get("ownname2"))
    two = len(ow & po) >= 2
    own_ok = two or (len(ow) == 1 and ow <= po)
    sp, ps = street_parts(addr), street_parts(a.get("siteadd"))
    adr_ok = bool(sp and ps and sp[:2] == ps[:2])
    if adr_ok:
        return None, "owner+address" if own_ok else "address"
    if not own_ok:
        return "held: neither owner nor address agrees", None
    if not two:
        return "held: owner agrees on one word only", None
    if sp and ps:
        return "held: owner agrees but street address differs", None
    return None, "owner"


def build(_args):
    board, plan, counts = D.ro(), {}, collections.Counter()
    old = json.loads((D.ROOT / "data" / "point_match_plan.json").read_text())
    pts = collections.Counter(board.execute(
        "select json_extract(doc,'$.latitude'),json_extract(doc,'$.longitude') from listings "
        "where state='NC' and (parcel_id is null or parcel_id='') "
        "and json_extract(doc,'$.raw.distress_stack.tier') in ('HOT','WARM') "
        "and json_extract(doc,'$.latitude') is not null"))
    todo = []
    for rid, parno in old.items():
        r = board.execute(
            "select dedupe_key,state,county,parcel_id,json_extract(doc,'$.latitude'),"
            "json_extract(doc,'$.longitude'),json_extract(doc,'$.owner_name'),"
            "json_extract(doc,'$.street_address') from listings where id=?", (int(rid),)).fetchone()
        if not r or r[1] != "NC":
            counts["held: row gone"] += 1
        elif r[3]:
            counts["already filled" + (" (same id)" if _norm_id(r[3]) == _norm_id(parno) else " (other id)")] += 1
        elif r[4] is None or r[5] is None:
            counts["held: row has no point"] += 1
        else:
            todo.append((int(rid), parno, r))
    inv = sqlite3.connect(f"file:{D.ROOT / 'data' / 'parcel_inventory.db'}?mode=ro", uri=True)
    cache, forms = {}, {}
    for rid, parno, (key, _s, cty, _p, lat, lon, owner, addr) in todo:
        if (lat, lon) not in cache:
            cache[(lat, lon)] = q(lat, lon)
            time.sleep(PACE)
        why, tag = judge(owner, addr, cty, parno, cache[(lat, lon)], pts[(lat, lon)] > 1)
        if why:
            counts[why] += 1
            continue
        if is_placeholder_id(parno, nc_fips=True):
            counts["held: placeholder parcel id"] += 1
            continue
        c = county(cty).title()
        if c not in forms:
            forms[c] = {}
            for (pid,) in inv.execute("select parcel_id from parcels where state='NC' and county=?", (c,)):
                forms[c].setdefault(_norm_id(pid), pid)
        new = forms[c].get(_norm_id(parno)) or str(parno).strip()
        plan[rid] = {"key": key, "set": {"parcel_id": new},
                     "raw": {"parcel_from_point": {"as_of": datetime.now().date().isoformat(), "agrees": tag}}}
    for lid in D.collisions(board, plan):
        plan.pop(lid)
        counts["held: another row already has this parcel"] += 1
    for p in plan.values():
        counts[f"ok: {p['raw']['parcel_from_point']['agrees']} + point"] += 1
    return plan, counts


def apply(plan, undo_path, note):
    """apply_identity, but a row filled while waiting for the lock is left alone."""
    from foreclosure_scraper.web_artifact import board_lock, rekey_rows_by_id
    with board_lock(str(D.ROOT), owner=note, wait=2400, poll=10, exclusive=True), open(undo_path, "x") as u:
        con, changes = D.ro(), {}
        for lid, p in plan.items():
            r = con.execute("select dedupe_key,parcel_id from listings where id=?", (lid,)).fetchone()
            if not r or r[0] != p["key"] or r[1]:
                continue
            u.write(json.dumps({"id": lid, "new": p["set"]["parcel_id"], "old": r[1],
                                "raw_added": sorted(p["raw"])}) + "\n")
            changes[lid] = {"_expect_key": p["key"], **p["set"], "raw": p["raw"]}
        u.flush()
        res = rekey_rows_by_id(changes, {"notes": note}, str(D.ROOT / "docs"), allow_same_key=True)
    print({k: v for k, v in res.items() if k != "collision_ids"})


if __name__ == "__main__":
    D.cli("point_match", build, apply=apply)
