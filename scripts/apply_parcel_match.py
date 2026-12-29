"""Exact-address parcel ids for HOT/WARM rows that have none (data/hot_warm_parcel_match_plan.json).

Every row is re-checked against the board as it is now. Held: id already filled, address no longer
matching the same single parcel, placeholder id, owner not agreeing with the parcel owner, id form
unknown, or another row already on the new key."""
import json
import re
import sqlite3
from collections import Counter

from _data_items import ROOT, cli, collisions, ro
from match_hot_warm_parcels import build_index, build_index_inventory, cache_file, lookup
from foreclosure_scraper.parcel_cache import _norm_id, is_placeholder_id
from foreclosure_scraper.scrapers.counties_nc.nc_ptscloud_delinquent_tax import _owners_agree
from foreclosure_scraper.situs_match import street_parts

SRC = ROOT / "data" / "hot_warm_parcel_match_plan.json"


def county_name(county):
    return re.sub(r"\s+county$", "", county or "", flags=re.I).title()


def canonical(state, county, pid, inv_forms):
    """The cache stores ids stripped and lower-cased; give them back the county's written form."""
    if pid in inv_forms:
        return inv_forms[pid]
    up, co = pid.upper(), county_name(county)
    if (state, co) == ("SC", "Richland") and re.fullmatch(r"R\d{9}", up):
        return up
    if (state, co) == ("SC", "Lexington") and re.fullmatch(r"\d{11}", up):
        return f"{up[:6]}-{up[6:8]}-{up[8:]}"
    if (state, co) == ("SC", "Beaufort") and re.fullmatch(r"R\d{8}[0-9A-Z]\d{8}", up):
        return " ".join((up[:4], up[4:7], up[7:10], up[10:14], up[14:]))
    if (state, co) == ("SC", "Horry") and re.fullmatch(r"\d{11}", up):
        return up
    if (state, co) == ("SC", "Georgetown") and re.fullmatch(r"\d{13}", up):
        return up
    return None


def inventory(state, county):
    con = sqlite3.connect(f"file:{ROOT / 'data' / 'parcel_inventory.db'}?mode=ro", uri=True)
    forms, owners = {}, {}
    for pid, owner in con.execute("select parcel_id, owner from parcels where state=? and county=?",
                                  (state, county_name(county))):
        n = _norm_id(pid)
        forms[n], owners[n] = (pid if forms.get(n, pid) == pid else None), owner
    return {k: v for k, v in forms.items() if v}, owners


def build(_args):
    board, plan, counts, cache = ro(), {}, Counter(), {}
    for rid, old_pid in json.loads(SRC.read_text()).items():
        r = board.execute("select dedupe_key,state,county,parcel_id,json_extract(doc,'$.street_address'),"
                          "json_extract(doc,'$.owner_name') from listings where id=?", (int(rid),)).fetchone()
        if not r:
            counts["held: row gone"] += 1
            continue
        key, state, county, cur, addr, owner = r
        if cur:
            counts["already filled" + (" (same id)" if _norm_id(cur) == old_pid else " (other id)")] += 1
            continue
        k = (state, county_name(county))
        if k not in cache:
            f = cache_file(state, county)
            idx, owners = (build_index(f) if f else (None, 0)), {}
            if f:
                c = sqlite3.connect(f"file:{f}?mode=ro", uri=True)
                owners = dict(c.execute("select id, owner from parcels"))
                c.close()
            forms, inv_owners = inventory(state, county)
            if not idx or not idx[1]:
                inv = build_index_inventory(state, county)
                if inv[1]:
                    idx, owners = inv, inv_owners
            cache[k] = (idx[0] if idx else {}, owners, forms)
        idx, owners, forms = cache[k]
        sp = street_parts(addr)
        res, pid = lookup(idx, sp) if sp else ("no_address", None)
        if res != "matched" or _norm_id(pid) != _norm_id(old_pid):
            counts["held: address no longer matches that one parcel"] += 1
            continue
        if is_placeholder_id(pid, nc_fips=state == "NC"):
            counts["held: placeholder parcel id"] += 1
            continue
        parcel_owner = owners.get(pid) or owners.get(_norm_id(pid))
        if owner and not _owners_agree(owner, parcel_owner):
            counts["held: board owner differs from parcel owner"] += 1
            continue
        new = canonical(state, county, _norm_id(pid), forms)
        if not new:
            counts[f"held: written id form unknown ({state} {county_name(county)})"] += 1
            continue
        plan[int(rid)] = {"key": key, "set": {"parcel_id": new},
                          "raw": {"parcel_from_exact_address": {"as_of": "2026-12-28",
                                                                "owner_checked": bool(owner)}}}
    for lid in collisions(board, plan):
        plan.pop(lid)
        counts["held: another row already has this parcel"] += 1
    for p in plan.values():
        counts["ok, owner agrees" if p["raw"]["parcel_from_exact_address"]["owner_checked"]
               else "ok, board row has no owner name"] += 1
    return plan, counts


if __name__ == "__main__":
    cli("parcel_match", build)
