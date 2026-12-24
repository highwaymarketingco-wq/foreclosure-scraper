#!/usr/bin/env python3
"""Owner mailing for a list of NC tax-lead row ids, free county data only (2026-12-24).

Matching is by PARCEL ID, with the owner name agreeing as a second guard. Never by name alone.

  plan  --ids FILE --work DIR   offline: tax bill on the row, county parcel cache, row GIS blocks.
                                Writes plan.jsonl, rest.jsonl, pids.json.
  fetch --work DIR              stdlib only (runs on a fleet machine): asks NC OneMap for the
                                pids of the rest, one request at a time, never the same id twice.
  merge --work DIR              adds what fetch found to plan.jsonl.
  apply --work DIR [--write]    dry run by default. Writes raw.owner_mailing only, by row id with a
                                dedupe_key check, never over a usable mailing. Undo in data/undo.

Second route, for rows from an "ITSPublic" county tax portal (2026-12-24):
  its-list  --work DIR            rows of left.jsonl with a bill number -> its.json
  its-fetch --work DIR --hosts H  stdlib only: opens each row's own bill page, which prints the
                                  parcel number, owner and mailing address. One host per machine,
                                  one request at a time; results file doubles as attempted ids.
  its-merge --work DIR            parcel and owner must agree -> plan_its.jsonl
  apply --plan plan_its.jsonl

plan, merge, its-list, its-merge and apply run from the primary checkout (they read ./src and ./board.db).
`apply --write` needs the board lock: scripts/with_board_lock.sh warm_mail -- ...
"""
import argparse
import collections
import html as html_lib
import json
import os
import re
import sqlite3
import sys
import time
import urllib.parse
import urllib.request

URL = "https://services.nconemap.gov/secure/rest/services/NC1Map_Parcels/FeatureServer/1/query"
FIELDS = "cntyname,parno,altparno,ownname,mailadd,mcity,mstate,mzip"
SHARED_LIMIT = 8  # one mailing on this many unrelated surnames is an office, not an owner


def al(s):
    return re.sub(r"[^A-Z0-9]", "", str(s or "").upper())


def jl(path):
    with open(path) as fh:
        for line in fh:
            yield json.loads(line)


# ---------------------------------------------------------------- cleaning

def clean(m):
    """A deliverable mailing line, or None: a street number or box, ending in a ZIP.

    A state code alone is not enough: "COUNTRY CLUB RD" read as state "RD" (check 2026-12-24)."""
    s = re.sub(r"\s+", " ", str(m or "")).strip(" ,")
    s = re.sub(r"\s+0$", "", s)
    s = re.sub(r"\b(\d{5})0000$", r"\1", s)
    s = re.sub(r"\b(\d{5})(\d{4})$", r"\1-\2", s)
    # Macon: "... FRANKLIN NC 28734-3005 FRANKLIN NC -3005"
    s = re.sub(r"(\b\d{5}(?:-\d{4})?)\s+[A-Z][A-Z .']*\s[A-Z]{2}\s+-\d{4}$", r"\1", s, flags=re.I)
    s = re.sub(r"\b([A-Z]{2}) \1\b(?=[ ,]*(\d{5}(-\d{4})?)?$)", r"\1", s)
    s = re.sub(r"\s+-\d{4}$", "", s)
    s = re.sub(r"(?:\bC/O[\s,:]+){2,}", "C/O ", s, flags=re.I)
    z = re.search(r"\b(\d{5})(-\d{4})?$", s)
    if not z or z.group(1) == "00000":
        return None
    # the same ZIP printed twice: "4322 LAKE RD 28269 CHARLOTTE NC 28269"
    s = re.sub(r"(?<=\s)%s(-\d{4})?,? (?=.*%s(-\d{4})?$)" % (z.group(1), z.group(1)), "", s)
    if re.search(r"\b(UNKNOWN|UKNOWN|LKA|UNDELIVERABLE|RETURNED|DEFAULT)\b|(^|\s)0 (?=[A-Z])", s, re.I):
        return None
    body = re.sub(r"[\s,]*\d{5}(?:-?\d{4})?$", "", s)
    street = re.match(r"(\d|P\.?\s*O\.?\s*BOX\b)", s, re.I) or (
        re.match(r"(C/O|%|ATTN|IN CARE OF)", s, re.I)
        and re.search(r"(\b\d+[A-Z]*\s+[A-Z0-9]|\bBOX\s+\w*\d)", body, re.I))
    return s if street else None


def shared_key(m):
    """One address whatever its ZIP+4, punctuation or care-of name."""
    s = re.sub(r"[\s,]*\d{5}(-?\d{4})?$", "", str(m or "").upper())
    hit = re.search(r"(P\.?\s*O\.?\s*BOX\b.*|\b\d+[A-Z]?\s+[A-Z0-9].*)", s)
    return al(hit.group(1) if hit else s)


def fmt_block(m):
    """A tax block's mailing (string or addr parts) as one line."""
    if isinstance(m, str):
        return m
    if not isinstance(m, dict):
        return None
    st = [m.get(x) for x in ("addr1", "addr2", "addr3")] if m.get("addr1") else [m.get("addr")]
    s = " ".join(str(x).strip() for x in st if x)
    if not s:
        return None
    s = " ".join(str(x).strip() for x in (s, m.get("city"), m.get("state"), m.get("zip")) if x)
    return ("C/O %s, " % m["in_care_of"] if m.get("in_care_of") else "") + s


def fmt_onemap(a):
    get = lambda k: str(a.get(k) or "").strip()
    street = get("mailadd")
    if not street:
        return None
    if re.search(r"\b\d{5}(-?\d{4})?$", street):
        return street
    city, state, z = get("mcity"), get("mstate"), get("mzip")
    if z.startswith("-"):
        z = ""
    if state and re.search(r"\b%s$" % re.escape(state), city, re.I):
        state = ""
    return " ".join(x for x in (street, city, state, z) if x)


def block_pids(row):
    out = [row.get("parcel_id")]
    out += [b.get("parcel_raw") or b.get("parcel") for k, b in (row.get("raw") or {}).items()
            if isinstance(b, dict) and "ptscloud" in k]
    return [str(p).strip() for p in dict.fromkeys(out) if p]


def om_block(row, mailing, source):
    from foreclosure_scraper.absentee_rule import mail_state_of
    from foreclosure_scraper.enrichment_owner_mailing import _is_absentee
    ms = mail_state_of(mailing)
    block = {"mailing": mailing,
             "absentee": _is_absentee(row.get("street_address"), mailing, row.get("city"),
                                      row.get("zip_code"), "NC"),
             "out_of_state": bool(ms and ms != "NC"), "source": source}
    if ms:
        block["mail_state"] = ms
    return block


# ---------------------------------------------------------------- plan

def offline_find(row, PC, agree):
    raw, name, pid = row["raw"], row.get("owner_name"), row.get("parcel_id")
    bids = block_pids(row)
    why = None
    for k, b in raw.items():
        if not (isinstance(b, dict) and "tax" in k and b.get("mailing") and b.get("owner")):
            continue
        if isinstance(b.get("flags"), dict) and b["flags"].get("mail_undeliverable"):
            return None, None, "county marks mail undeliverable"
        bp = b.get("parcel_raw") or b.get("parcel")
        if not agree(name, b.get("owner")) or (pid and bp and al(pid) != al(bp)):
            why = "owner or parcel differs"
            continue
        m = clean(fmt_block(b["mailing"]))
        if m:
            return m, "tax_roll", None
    for p in bids:
        rec, _ = PC.lookup_with_tier(row.get("county"), p, "NC")
        if not rec:
            why = "id not in cache"
        elif not agree(name, rec.get("owner")):
            why = "owner differs"
        else:
            m = clean(rec.get("owner_mailing"))
            if m:
                return m, "parcel_cache", None
            why = "county layer has no usable mailing"
    g = raw.get("gis")
    if isinstance(g, dict) and agree(name, g.get("owner")):
        m = clean(g.get("mailing"))
        if m:
            return m, "row_gis", None
    lr = raw.get("lrcpwa")
    if isinstance(lr, dict) and agree(name, lr.get("owner")) and al(lr.get("reid")) in {al(x) for x in bids}:
        m = clean(fmt_block(lr.get("mailing")))
        if m:
            return m, "lrcpwa", None
    return None, None, why or ("no source" if bids else "no parcel id")


def cmd_plan(a):
    sys.path.insert(0, "src")
    from foreclosure_scraper import board_db, parcel_cache as PC
    from foreclosure_scraper.absentee_rule import usable_mailing_line
    from foreclosure_scraper.call_ready import names_agree
    agree = lambda x, y: names_agree(x, y) is True

    ids = json.load(open(a.ids))
    ids = ids if isinstance(ids, list) else list(ids.get("ids", ids))
    conn = sqlite3.connect("file:board.db?mode=ro", uri=True)
    shared = board_db._Shared(conn)
    os.makedirs(a.work, exist_ok=True)
    pids = collections.defaultdict(set)
    n = collections.Counter()
    with open(a.work + "/plan.jsonl", "w") as plan, open(a.work + "/rest.jsonl", "w") as rest:
        for i in ids:
            got = conn.execute("select dedupe_key,doc,shared_refs from listings where id=?", (i,)).fetchone()
            if not got:
                n["id not on board"] += 1
                continue
            key, doc, refs = got
            row = json.loads(doc)
            row = shared.inflate(row, refs) if refs else row
            row.setdefault("raw", {})
            n["ids"] += 1
            if usable_mailing_line(row["raw"].get("owner_mailing")):
                n["already usable"] += 1
                continue
            m, src, why = offline_find(row, PC, agree)
            if m:
                plan.write(json.dumps({"id": i, "key": key, "county": row["county"],
                                       "owner": row.get("owner_name"),
                                       "om": om_block(row, m, src)}) + "\n")
                n["filled:" + src] += 1
                continue
            slim = {k: row.get(k) for k in ("county", "owner_name", "parcel_id", "street_address", "city", "zip_code")}
            rest.write(json.dumps({"id": i, "key": key, "why": why, "row": slim, "pids": block_pids(row)}) + "\n")
            n["left:" + why] += 1
            if why != "county marks mail undeliverable":
                pids[row["county"]].update(block_pids(row))
    json.dump({c: sorted(v) for c, v in pids.items()}, open(a.work + "/pids.json", "w"))
    print(json.dumps(dict(n), indent=1))


# ---------------------------------------------------------------- fetch (stdlib only)

def ask(where):
    data = urllib.parse.urlencode({"where": where, "outFields": FIELDS,
                                   "returnGeometry": "false", "f": "json"}).encode()
    res = json.load(urllib.request.urlopen(URL, data, timeout=90))
    if "features" not in res:
        raise RuntimeError(str(res.get("error"))[:200])
    if res.get("exceededTransferLimit"):
        raise OverflowError("result cap hit")
    return [f["attributes"] for f in res["features"]]


def cmd_fetch(a):
    want = json.load(open(a.work + "/pids.json"))
    done_path, out_path = a.work + "/attempted_pids.tsv", a.work + "/onemap.jsonl"
    done = set()
    if os.path.exists(done_path):
        done = {tuple(x.rstrip("\n").split("\t", 1)) for x in open(done_path)}
    errors = 0
    for county, pids in sorted(want.items(), key=lambda x: -len(x[1])):
        todo = [p for p in pids if (county, p) not in done]
        for s in range(0, len(todo), 80):
            batch = todo[s:s + 80]
            q = ",".join("'%s'" % p.replace("'", "''") for p in batch)
            c = county.replace("'", "''")
            try:
                got = []
                for field in ("parno", "altparno"):
                    got += ask("cntyname='%s' AND %s IN (%s)" % (c, field, q))
                    time.sleep(1.5)
            except Exception as e:  # a refusing source rests; the batch stays unattempted
                errors += 1
                print(county, type(e).__name__, str(e)[:150], flush=True)
                if errors >= 3:
                    sys.exit("source refused three times; stopping")
                time.sleep(30)
                continue
            with open(out_path, "a") as fh:
                fh.writelines(json.dumps(g) + "\n" for g in got)
            with open(done_path, "a") as fh:
                fh.writelines("%s\t%s\n" % (county, p) for p in batch)
        print(county, len(pids), "asked", len(todo), flush=True)


# ---------------------------------------------------------------- merge

def cmd_merge(a):
    sys.path.insert(0, "src")
    from foreclosure_scraper.call_ready import names_agree

    index = collections.defaultdict(list)
    for g in jl(a.work + "/onemap.jsonl"):
        for f in ("parno", "altparno"):
            if g.get(f):
                index[(al(g.get("cntyname")), str(g[f]).strip())].append(g)
    plan = list(jl(a.work + "/plan.jsonl"))
    have = {p["id"] for p in plan}
    n, left = collections.Counter(), []
    for r in jl(a.work + "/rest.jsonl"):
        if r["id"] in have:
            continue
        row, why = r["row"], r["why"]
        if why != "county marks mail undeliverable":
            hits = [g for p in r["pids"] for g in index.get((al(row["county"]), p), [])]
            mine = [g for g in hits if names_agree(row.get("owner_name"), g.get("ownname")) is True
                    and not re.search(r"UNKNOWN", str(g.get("ownname")), re.I)]
            found = {al(m): m for m in (clean(fmt_onemap(g)) for g in mine) if m}
            if len(found) == 1:
                plan.append({"id": r["id"], "key": r["key"], "county": row["county"],
                             "owner": row.get("owner_name"),
                             "om": om_block(row, next(iter(found.values())), "nc_onemap")})
                n["filled"] += 1
                continue
            why = ("two different addresses" if found else "county layer has no usable mailing" if mine
                   else "owner differs" if hits else why)
        r["why"] = why
        left.append(r)

    owners = collections.defaultdict(set)
    for p in plan:
        owners[shared_key(p["om"]["mailing"])].add((str(p["owner"] or "").upper().split() or [""])[0])
    shared = {k for k, v in owners.items() if len(v) >= SHARED_LIMIT}
    kept = []
    for p in plan:
        if shared_key(p["om"]["mailing"]) in shared:
            left.append({"id": p["id"], "key": p["key"], "why": "address shared by many unrelated owners",
                         "row": {"county": p["county"]}, "pids": [], "mailing": p["om"]["mailing"]})
        else:
            kept.append(p)
    with open(a.work + "/plan.jsonl", "w") as fh:
        fh.writelines(json.dumps(p) + "\n" for p in kept)
    with open(a.work + "/left.jsonl", "w") as fh:
        fh.writelines(json.dumps(r) + "\n" for r in left)
    print("onemap filled", n["filled"], "| plan", len(kept), "| left", len(left))
    print("shared addresses dropped:", sorted({r["mailing"] for r in left if r.get("mailing")}))
    print("left by reason:", dict(collections.Counter(r["why"] for r in left)))
    f, l = collections.Counter(p["county"] for p in kept), collections.Counter(r["row"]["county"] for r in left)
    print("county filled/left:", "; ".join("%s %d/%d" % (c, f[c], l[c]) for c, _ in (f + l).most_common()))


# ---------------------------------------------------------------- ITSPublic bill pages

def cmd_its_list(a):
    sys.path.insert(0, "src")
    from foreclosure_scraper import board_db
    conn = sqlite3.connect("file:board.db?mode=ro", uri=True)
    shared = board_db._Shared(conn)
    out = []
    for r in jl(a.work + "/left.jsonl"):
        doc, refs = conn.execute("select doc,shared_refs from listings where id=?", (r["id"],)).fetchone()
        row = json.loads(doc)
        row = shared.inflate(row, refs) if refs else row
        b = (row.get("raw") or {}).get("nc_its_public_tax")
        if not b or not b.get("bills") or r["why"] == "county marks mail undeliverable":
            continue
        last = max(b["bills"], key=lambda x: x["year"])
        out.append({"id": r["id"], "key": r["key"], "county": row["county"], "base": b["portal"],
                    "year": str(last["year"]), "bill": str(last["bill"]),
                    "parcel": b.get("parcel") or row.get("parcel_id"),
                    "row": {k: row.get(k) for k in ("county", "owner_name", "street_address", "city", "zip_code")}})
    json.dump(out, open(a.work + "/its.json", "w"))
    print(len(out), dict(collections.Counter(host(x["base"]) for x in out)))


def host(base):
    return urllib.parse.urlparse(base).hostname.replace("www.", "")


def bill_page(html):
    """(account lines under the account number, parcel number, year-bill) from a ViewTaxBill page."""
    text = re.sub(r"<(script|style).*?</\1>|<!--.*?-->", " ", html, flags=re.S | re.I)
    lines = [re.sub(r"\s+", " ", html_lib.unescape(x)).strip() for x in re.split(r"<[^>]+>", text)]
    lines = [x for x in lines if x]

    def after(label):
        return next((lines[i + 1] for i, x in enumerate(lines[:-1]) if x == label), None)

    try:
        start = lines.index("Account Number :") + 2
        end = lines.index("Bill Info", start)
    except ValueError:
        return [], None, None
    return lines[start:end], after("Parcel Number :"), after("Year-Bill Number :")


def bill_mailing(lines):
    """One mailing line from a bill page's account lines (owner names, then the address).

    Unit, trailer, PMB and URB lines and "%" care-of names sit above the street line, among the
    owner names; dropping them lost the delivery point (check 2026-12-24)."""
    lines = [x for x in lines if not x.startswith("View ")]
    first = next((i for i, x in enumerate(lines[1:], 1)
                  if re.match(r"(\d|P\.?\s*O\b|C/O|%|ATTN|IN CARE OF)", x, re.I)), 1)
    above, address = lines[1:first], lines[first:]
    if not address:
        return None
    parts = [x for x in above if re.match(r"(#|(UNIT|APT|TRLR|LOT|STE|SUITE|BLDG|PMB|URB|RR|HC|PSC|CMR)\b)", x, re.I)]
    care = [x[x.index("%"):] for x in above if "%" in x]
    body = address[:-1] + parts + address[-1:]  # the second address line goes before city, state
    if care:
        body = [care[0] + ","] + body
    return clean(" ".join(body).replace(" ,", ","))


def cmd_its_reread(a):
    """Re-parse the saved bill pages for rows already written: rewrite a mailing the parser now
    reads differently, take back the ones listed in --bad-ids. Undo in data/undo."""
    sys.path.insert(0, "src")
    from foreclosure_scraper import board_db
    bad = set(json.load(open(a.bad_ids)))
    before = json.load(open(a.undo_of))
    pages = {r["id"]: r["lines"] for r in jl(a.work + "/its_results.jsonl")}
    conn = sqlite3.connect("file:board.db?mode=ro", uri=True)
    shared = board_db._Shared(conn)
    patches, undo, n = {}, {}, collections.Counter()
    for p in jl(a.work + "/" + a.plan):
        i = p["id"]
        key, doc, refs = conn.execute("select dedupe_key,doc,shared_refs from listings where id=?", (i,)).fetchone()
        row = json.loads(doc)
        row = shared.inflate(row, refs) if refs else row
        cur = (row.get("raw") or {}).get("owner_mailing")
        if key != p["key"] or cur != p["om"]:
            n["changed since, left alone"] += 1
            continue
        new = bill_mailing(pages[i])
        if new and new != p["om"]["mailing"]:
            raw = {"owner_mailing": om_block(row, new, p["om"]["source"])}
            n["rewritten"] += 1
        elif i in bad:
            old = before[str(i)]["owner_mailing"]
            raw = {"owner_mailing": board_db.DELETE_RAW_FIELD if old is None else old,
                   "owner_mailing_removed": {"reason": "the county bill's state and ZIP disagree",
                                             "removed": p["om"]["mailing"],
                                             "on": time.strftime("%Y-%m-%d")}}
            n["cleared"] += 1
        else:
            continue
        print(i, p["om"]["mailing"], "->", raw["owner_mailing"].get("mailing")
              if isinstance(raw["owner_mailing"], dict) else "cleared")
        patches[i] = {"_expect_key": key, "raw": raw}
        undo[i] = {"key": key, "owner_mailing": cur}
    conn.close()
    print("to change", len(patches), dict(n))
    write_patches(patches, undo, "warm_mail_reread", "warm mailing re-read", a.write)


def cmd_its_fetch(a):
    jobs = [j for j in json.load(open(a.work + "/its.json")) if host(j["base"]) in a.hosts.split(",")]
    out_path = a.work + "/its_results.jsonl"
    done = {r["id"] for r in jl(out_path)} if os.path.exists(out_path) else set()
    by_base = collections.defaultdict(list)
    for j in jobs:
        if j["id"] not in done:
            by_base[j["base"]].append(j)
    resting = set()
    for base, todo in sorted(by_base.items(), key=lambda x: -len(x[1])):
        if host(base) in resting:
            continue
        opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor())
        opener.addheaders = [("User-Agent", "Mozilla/5.0")]
        errors = 0
        try:
            opener.open(base + "/TaxBillSearch", timeout=60).read()
        except Exception as e:
            print(base, "no search page:", e, flush=True)
            continue
        for n, j in enumerate(todo, 1):
            req = urllib.request.Request(
                base + "/TaxBillSearch/ViewTaxBill",
                json.dumps({"taxYear": j["year"], "billNumber": j["bill"]}).encode(),
                {"Content-Type": "application/json", "X-Requested-With": "XMLHttpRequest",
                 "Referer": base + "/TaxBillSearch"})
            try:
                lines, parcel, yb = bill_page(opener.open(req, timeout=60).read().decode("utf-8", "replace"))
                errors = 0
            except Exception as e:
                errors += 1
                print(base, type(e).__name__, str(e)[:120], flush=True)
                if getattr(e, "code", None) in (403, 429) or errors >= 5:
                    print("resting", host(base), flush=True)
                    resting.add(host(base))
                    break
                time.sleep(20)
                continue
            with open(out_path, "a") as fh:
                fh.write(json.dumps({"id": j["id"], "lines": lines, "parcel": parcel, "yb": yb}) + "\n")
            if n % 100 == 0:
                print(base, n, "of", len(todo), flush=True)
            time.sleep(1.5)
        print(base, "done", len(todo), flush=True)


def disputed_ids(work, jobs):
    """Rows where a current county layer, or a flag on the row, names another owner: the bill's
    address may be the seller's (check 2026-12-24)."""
    from foreclosure_scraper import board_db, parcel_cache as PC
    from foreclosure_scraper.call_ready import names_agree
    now = collections.defaultdict(list)
    for g in jl(work + "/onemap.jsonl"):
        for f in ("parno", "altparno"):
            if g.get(f):
                now[(al(g.get("cntyname")), al(g[f]))].append(g.get("ownname"))
    conn = sqlite3.connect("file:board.db?mode=ro", uri=True)
    shared = board_db._Shared(conn)
    out = set()
    for i, j in jobs.items():
        doc, refs = conn.execute("select doc,shared_refs from listings where id=?", (i,)).fetchone()
        row = json.loads(doc)
        row = shared.inflate(row, refs) if refs else row
        raw, name = row.get("raw") or {}, row.get("owner_name")
        owners = [(raw.get("gis") or {}).get("owner")]
        owners += now.get((al(row.get("county")), al(j["parcel"])), [])
        rec, _ = PC.lookup_with_tier(row.get("county"), j["parcel"], "NC") if j["parcel"] else (None, None)
        owners.append((rec or {}).get("owner"))
        owners = [o for o in owners if o and "UNKNOWN" not in str(o).upper()]
        if raw.get("owner_conflict") or raw.get("owner_mismatch") or (
                owners and not any(names_agree(name, o) is True for o in owners)):
            out.add(i)
    return out


def cmd_its_merge(a):
    sys.path.insert(0, "src")
    from foreclosure_scraper.call_ready import names_agree
    jobs = {j["id"]: j for j in json.load(open(a.work + "/its.json"))}
    plan, n = [], collections.Counter()
    disputed = disputed_ids(a.work, jobs)
    for r in jl(a.work + "/its_results.jsonl"):
        j = jobs[r["id"]]
        lines = r["lines"]
        if r["id"] in disputed:
            n["county names a different current owner"] += 1
        elif not lines or r["yb"] != "%s-%s" % (j["year"], j["bill"]):
            n["page is not this bill"] += 1
        elif al(j["parcel"]) and al(r["parcel"]) != al(j["parcel"]):
            # a row with no parcel id (Surry) was made from this very bill: the bill number is the link
            n["parcel differs"] += 1
        elif names_agree(j["row"].get("owner_name"), lines[0]) is not True:
            n["owner differs"] += 1
        else:
            m = bill_mailing(lines)
            if not m:
                n["county has no usable mailing"] += 1
                continue
            plan.append({"id": j["id"], "key": j["key"], "county": j["county"],
                         "owner": j["row"].get("owner_name"), "om": om_block(j["row"], m, "county_tax_bill")})
    owners = collections.defaultdict(set)
    for p in plan + list(jl(a.work + "/plan.jsonl")):
        owners[shared_key(p["om"]["mailing"])].add((str(p["owner"] or "").upper().split() or [""])[0])
    dropped = [p for p in plan if len(owners[shared_key(p["om"]["mailing"])]) >= SHARED_LIMIT]
    plan = [p for p in plan if len(owners[shared_key(p["om"]["mailing"])]) < SHARED_LIMIT]
    n["address shared by many unrelated owners"] = len(dropped)
    with open(a.work + "/plan_its.jsonl", "w") as fh:
        fh.writelines(json.dumps(p) + "\n" for p in plan)
    got, asked = collections.Counter(p["county"] for p in plan), collections.Counter(j["county"] for j in jobs.values())
    print("plan", len(plan), "| not filled", dict(n))
    print("county filled/asked:", "; ".join("%s %d/%d" % (c, got[c], v) for c, v in asked.most_common()))


# ---------------------------------------------------------------- correct (after the 2026-12-24 check)

DISPUTE = {"bill_other_owner": "the county names a different owner for this parcel",
           "sold_stale": "the parcel has changed hands since the tax bill"}


def cmd_correct(a):
    """Take back flagged addresses (restore what was there before), note owner disputes on the
    row, and tidy doubled "C/O" and repeated ZIPs in rows this script wrote."""
    sys.path.insert(0, "src")
    from foreclosure_scraper import board_db
    bad = set(json.load(open(a.bad_dir + "/warm_mail_bad_all.json")))
    why = {}
    for cls, text in DISPUTE.items():
        why.update({i: text for i in json.load(open("%s/warm_mail_bad_%s.json" % (a.bad_dir, cls)))})
    before = json.load(open(a.undo_of))
    conn = sqlite3.connect("file:board.db?mode=ro", uri=True)
    shared = board_db._Shared(conn)
    patches, undo, n = {}, {}, collections.Counter()
    for p in jl(a.work + "/" + a.plan):
        i = p["id"]
        key, doc, refs = conn.execute("select dedupe_key,doc,shared_refs from listings where id=?", (i,)).fetchone()
        row = json.loads(doc)
        row = shared.inflate(row, refs) if refs else row
        cur = (row.get("raw") or {}).get("owner_mailing")
        if key != p["key"] or cur != p["om"]:
            n["changed since, left alone"] += 1
            continue
        fixed = clean(p["om"]["mailing"])
        if i in bad or fixed is None:
            old = before[str(i)]["owner_mailing"]
            raw = {"owner_mailing": board_db.DELETE_RAW_FIELD if old is None else old}
            if i in why:
                raw["owner_mailing_removed"] = {"reason": why[i], "removed": p["om"]["mailing"],
                                                "on": time.strftime("%Y-%m-%d")}
                n["noted"] += 1
            n["cleared, flagged" if i in bad else "cleared, fails new rules"] += 1
        elif fixed != p["om"]["mailing"]:
            raw = {"owner_mailing": dict(p["om"], mailing=fixed)}
            n["tidied"] += 1
        else:
            continue
        patches[i] = {"_expect_key": key, "raw": raw}
        undo[i] = {"key": key, "owner_mailing": cur}
    conn.close()
    print("to change", len(patches), dict(n))
    write_patches(patches, undo, "warm_mail_correct", "warm mailing corrections", a.write)


def write_patches(patches, undo, name, note, write):
    from foreclosure_scraper import board_db
    if not write or not patches:
        print("dry run, nothing written")
        return
    os.makedirs("data/undo", exist_ok=True)
    path = "data/undo/%s_%s.json" % (name, time.strftime("%Y%m%dT%H%M%S"))
    with open(path, "w") as fh:
        json.dump(undo, fh)
    print("undo:", path)
    print(board_db.patch_rows_by_id(patches, {"note": "%s: %d rows" % (note, len(patches))}))


# ---------------------------------------------------------------- apply

def cmd_apply(a):
    sys.path.insert(0, "src")
    from foreclosure_scraper import board_db
    from foreclosure_scraper.absentee_rule import usable_mailing_line

    conn = sqlite3.connect("file:board.db?mode=ro", uri=True)
    shared = board_db._Shared(conn)
    patches, undo, n = {}, {}, collections.Counter()
    for p in jl(a.work + "/" + a.plan):
        got = conn.execute("select dedupe_key,doc,shared_refs from listings where id=?", (p["id"],)).fetchone()
        if not got or got[0] != p["key"]:
            n["stale"] += 1
            continue
        row = json.loads(got[1])
        row = shared.inflate(row, got[2]) if got[2] else row
        old = (row.get("raw") or {}).get("owner_mailing")
        if usable_mailing_line(old):
            n["already usable"] += 1
            continue
        patches[p["id"]] = {"_expect_key": p["key"], "raw": {"owner_mailing": p["om"]}}
        undo[p["id"]] = {"key": p["key"], "owner_mailing": old}
    conn.close()
    print("to write", len(patches), dict(n))
    if not a.write or not patches:
        print("dry run, nothing written")
        return
    os.makedirs("data/undo", exist_ok=True)
    path = "data/undo/warm_tax_mailing_%s.json" % time.strftime("%Y%m%dT%H%M%S")
    with open(path, "w") as fh:
        json.dump(undo, fh)
    print("undo:", path)
    print(board_db.patch_rows_by_id(patches, {"note": "warm tax mailing backfill: %d rows" % len(patches)}))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("step", choices=["plan", "fetch", "merge", "apply", "its-list", "its-fetch", "its-merge", "its-reread", "correct"])
    ap.add_argument("--ids")
    ap.add_argument("--work", required=True)
    ap.add_argument("--write", action="store_true")
    ap.add_argument("--plan", default="plan.jsonl")
    ap.add_argument("--hosts", default="")
    ap.add_argument("--bad-ids", dest="bad_ids")
    ap.add_argument("--bad-dir", dest="bad_dir")
    ap.add_argument("--undo-of", dest="undo_of")
    args = ap.parse_args()
    {"plan": cmd_plan, "fetch": cmd_fetch, "merge": cmd_merge, "apply": cmd_apply,
     "its-list": cmd_its_list, "its-fetch": cmd_its_fetch, "its-merge": cmd_its_merge, "its-reread": cmd_its_reread, "correct": cmd_correct}[args.step](args)
