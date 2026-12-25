#!/usr/bin/env python3
"""DRY RUN (t_e0945787): proposed three-state death status for HOT/WARM estate rows.

DPA_LEAD_RULES section 3 rule 2: proven alive / proven dead / unproven; every source listed
(source, date, date of birth); "proven dead" = 2+ independent sources or one vital/court record;
a name-only match is never evidence (rule 1): identity needs a link to an address or parcel tied
to the property.

Read-only: board.db opened mode=ro, rows fetched by id (candidate ids from tmp/gaps.db, the HOT/WARM
list the other dry runs use), never loaded whole. Writes data/death_status_dryrun.jsonl and
data/death_status_dryrun_summary.json only. No board write, no network.

Sources used (all already on the board or open files on disk):
  county_roll   owner-of-record line names a death (estate of / heirs / deceased), or the county
                heir sweep (nc_heir_estate_parcels etc). Parcel-bound by construction. No DOD/DOB.
  court_probate raw.probate carrying a case number (NC estate file / SC ES case), counted only when
                the decedent's first+last name are on the roll owner line of the parcel (a link to the
                property); otherwise recorded as name_only and NOT counted.
  ncsbe_voter   NC State Board of Elections statewide file (open download, data/ncvoter, Dec 6):
                voter whose residence house number + street + county equal the row's own situs and whose
                first+last name are on the owner line. FINDING: the 469,141 REMOVED/DECEASED records carry a
                blank residence and mailing address (redacted), so they can never be address-linked and are
                name-only (not evidence). Only ACTIVE voters link, and those are alive evidence/conflicts.
Excluded by owner policy: obituary sites and anything scraped from them (raw.obituary is counted, not used).
"""
import collections
import json
import re
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EST = re.compile(r"\bEST(?:ATE)?\s+OF\b|\b(?:DECEASED|DEC'?D)\b|\bHEIRS?\d*\b|\bHRS\b", re.I)
DROP = re.compile(r"\b(?:EST(?:ATE)?|OF|DECEASED|DEC'?D|HEIRS?\d*|HRS|ET\s*ALS?|ETAL|ETUX|ET\s*UX|C/O|JR|SR|II|III|IV|LIFE|THE|AND|&)\b", re.I)
DIRS = {"N", "S", "E", "W", "NE", "NW", "SE", "SW", "NORTH", "SOUTH", "EAST", "WEST"}


def ntoks(name):
    s = DROP.sub(" ", (name or "").upper())
    return [t for t in re.findall(r"[A-Z][A-Z'\-]+", s) if len(t) > 1]


def suffix(name):
    m = re.search(r"\b(JR|SR|II|III|IV)\b", (name or "").upper())
    return m.group(1) if m else ""


def addr_key(county, addr):
    m = re.match(r"\s*(\d+)\s+(.*)", addr or "")
    if not m:
        return None
    ws = [w for w in re.findall(r"[A-Z0-9]+", m.group(2).upper()) if w not in DIRS]
    if not ws:
        return None
    return (re.sub(r"\s+COUNTY\s*$", "", (county or "").upper()).strip(), m.group(1), ws[0])


def main():
    g = sqlite3.connect(ROOT / "tmp/gaps.db")
    ids = [r[0] for r in g.execute("select id from g where tier in ('HOT','WARM')")]
    b = sqlite3.connect(f"file:{ROOT / 'board.db'}?mode=ro", uri=True, timeout=60)
    rows, wanted = [], set()
    st = collections.Counter()
    for i in ids:
        r = b.execute("select dedupe_key,state,county,source,parcel_id,doc from listings where id=?", (i,)).fetchone()
        if not r:
            st["row_missing"] += 1
            continue
        d = json.loads(r[5])
        raw = d.get("raw") or {}
        on = d.get("owner_name") or ""
        pr = raw.get("probate") if isinstance(raw.get("probate"), dict) else {}
        pr_real = {k: v for k, v in pr.items() if v and k in ("es_case_number", "case_number", "nc_estate_file_no", "decedent", "date_of_death")}
        he = raw.get("heir_estate") if isinstance(raw.get("heir_estate"), dict) else None
        tok = bool(EST.search(on))
        lt = d.get("listing_type")
        if not (tok or he or lt in ("estate_lead", "probate_notice") or pr_real.get("es_case_number") or pr_real.get("case_number") or pr_real.get("nc_estate_file_no")):
            continue
        st["estate_rows"] += 1
        rec = dict(id=i, dedupe_key=r[0], state=r[1], county=r[2], source=r[3], parcel=bool(r[4]),
                   tok=tok, he=he, pr=pr_real, lt=lt, obit=bool(raw.get("obituary")), on=on,
                   last_seen=(d.get("last_seen") or "")[:10], first_seen=(d.get("first_seen") or "")[:10],
                   key=addr_key(r[2], d.get("street_address")) if r[1] == "NC" else None)
        if rec["key"]:
            wanted.add(rec["key"])
        rows.append(rec)
    print("estate rows", len(rows), "voter keys", len(wanted), flush=True)

    # --- NC voter file: keep only records at a wanted situs, deceased-removed or active
    hits = collections.defaultdict(list)
    vf = ROOT / "data/ncvoter/ncvoter_Statewide.txt"
    nv = 0
    with open(vf, encoding="latin-1") as f:
        f.readline()
        for ln in f:
            nv += 1
            c = ln.rstrip("\r\n").replace('"', "").split("\t")
            if len(c) < 33:
                continue
            stat, reason = c[9], c[11]
            if not ((stat == "REMOVED" and reason == "DECEASED") or stat == "ACTIVE"):
                continue
            k = addr_key(c[1], c[12])
            if k and k in wanted:
                hits[k].append((c[4].upper(), c[5].upper(), c[7].upper(), stat, c[30]))
    print("voter lines", nv, "situs hits", sum(map(len, hits.values())), flush=True)

    out = open(ROOT / "data/death_status_dryrun.jsonl", "w")
    S = collections.Counter()
    bycounty = collections.defaultdict(collections.Counter)
    for r in rows:
        toks = set(ntoks(r["on"]))
        srcs = []  # (group, source, date, dob, counted, link, note)
        if r["tok"] or r["he"]:
            sw = (r["he"] or {}).get("swept_on") or r["last_seen"]
            srcs.append(dict(group="county_roll", source=(r["he"] or {}).get("source") or r["source"], date=sw,
                             dob=None, dod=None, counted=True, link="parcel_owner_of_record", note="roll names a death"))
        pr = r["pr"]
        if pr.get("es_case_number") or pr.get("case_number") or pr.get("nc_estate_file_no"):
            dec = ntoks(pr.get("decedent") or "")
            linked = len(dec) >= 2 and dec[0] in toks and dec[-1] in toks and r["parcel"]
            srcs.append(dict(group="court_probate", source=r["source"] if r["lt"] == "probate_notice" else "probate_index_via_" + r["source"].split(".")[-1],
                             date=r["last_seen"], dob=None, dod=pr.get("date_of_death"), counted=bool(linked),
                             link="decedent_on_owner_line_of_parcel" if linked else "name_only",
                             note="court case no. on file" if linked else "name-only, not counted"))
        alive = []
        if r["key"] and r["key"] in hits:
            for last, first, suf, stat, by in hits[r["key"]]:
                if last in toks and first in toks:
                    if suf and suffix(r["on"]) and suf != suffix(r["on"]):
                        continue
                    if stat == "REMOVED":
                        srcs.append(dict(group="ncsbe_voter", source="ncsbe_voter_removed_deceased", date="2026-12-06",
                                         dob=("birth_year:" + by) if by else None, dod=None, counted=True,
                                         link="name_plus_situs_address", note="removed as deceased"))
                    else:
                        alive.append(dict(group="ncsbe_voter", source="ncsbe_voter_active", date="2026-12-06",
                                          dob=("birth_year:" + by) if by else None, dod=None, counted=True,
                                          link="name_plus_situs_address", note="active registration"))
        dead_groups = {s["group"] for s in srcs if s["counted"]}
        court_ok = any(s["group"] == "court_probate" and s["counted"] for s in srcs)
        flags = []
        if r["obit"]:
            flags.append("obituary_on_row_excluded_by_policy")
        if r["key"] is None and r["state"] == "NC":
            flags.append("no_situs_for_voter_match")
        if r["state"] == "SC":
            flags.append("no_open_sc_voter_or_death_file")
        if any(s["group"] == "court_probate" and not s["counted"] for s in srcs):
            flags.append("probate_match_name_only")
        if alive and dead_groups:
            status = "unproven"
            flags.append("conflict_active_voter_same_name_and_address")
        elif court_ok or len(dead_groups) >= 2:
            status = "proven_dead"
        elif alive and not dead_groups:
            status = "unproven"  # unreachable: estate rows always carry a roll source
        else:
            status = "unproven"
        dod = next((s["dod"] for s in srcs if s["dod"]), None)
        n_ind = len(dead_groups)
        if status == "proven_dead" and not dod:
            flags.append("no_date_of_death")
        rec = dict(id=r["id"], dedupe_key=r["dedupe_key"], state=r["state"], county=r["county"],
                   proposed_status=status, independent_sources=n_ind, date_of_death=dod,
                   sources=srcs + alive, flags=flags)
        out.write(json.dumps(rec) + "\n")
        S["rows"] += 1
        S[status] += 1
        S["sources=%d" % n_ind] += 1
        S["proven_dead_with_dod" if status == "proven_dead" and dod else "x"] += 0 if not (status == "proven_dead" and dod) else 1
        for s in srcs:
            S["src_" + s["group"] + ("" if s["counted"] else "_notcounted")] += 1
        if alive:
            S["active_voter_hit"] += 1
        for fl in flags:
            S["flag_" + fl] += 1
        bycounty[(r["state"], r["county"])][status] += 1
        if status == "proven_dead":
            S["pd_by:" + "+".join(sorted(dead_groups))] += 1
    out.close()
    S.pop("x", None)
    summ = dict(counts=dict(S), by_county={f"{k[0]} {k[1]}": dict(v) for k, v in sorted(bycounty.items())}, voter_lines=nv)
    (ROOT / "data/death_status_dryrun_summary.json").write_text(json.dumps(summ, indent=1))
    print(json.dumps(summ["counts"], indent=1))


if __name__ == "__main__":
    main()
