#!/usr/bin/env python3
"""Error rate per field on HOT, WARM and call-ready A/B leads (burndown R20, R51). Read only on the board.

  sample  every HOT, A and B row, plus seeded random WARM draws: per signal, per county, and overall
  county  county record per sampled parcel: NC OneMap layer (batched), else the county parcel cache
  verify  the board's own tax and code verifiers, live, on a capped subset (2.5 s per host,
          resting hosts honoured, no ledger written)
  report  counts per field, per draw, per signal and per county

Per-row files hold names and stay under the main checkout's gitignored data/error_rates/<run>/.
Never writes board.db or a ledger.
"""
import argparse, asyncio, collections, csv, json, random, re, shutil, sqlite3, sys, time
import urllib.parse, urllib.request
from pathlib import Path

TREE = Path(__file__).resolve().parent.parent
MAIN = Path("/Users/cashhigh/foreclosure-scraper")
sys.path[:0] = [str(TREE / "src"), str(TREE / "scripts")]
import warm_accuracy_audit as W  # noqa: E402

BOARD = MAIN / "board.db"
CACHE = MAIN / "data" / "parcel_cache"
LEDGER = MAIN / "docs" / "handoff" / "verification"
SEED = 20261230
PER_SIGNAL, PER_COUNTY, OVERALL = 100, 15, 500
TAXSIG = {"tax_lien", "tax_sale", "tax_lien_chronic", "recorded_debt"}
DEATH = {"estate_lead", "probate_deed", "probate", "probate_notice"}
ESTATE = re.compile(r"\bHEIRS?\b|\bHRS\b|\bESTATE\b|\bEST OF\b|\bDECEASED\b|\bDEC'?D\b", re.I)
LIFE = re.compile(r"\bLIFE[ /]*(ESTATE|EST|TENANT)\b|\bL/E\b", re.I)
# SC caches whose market_value column holds an assessed figure unless rebuilt (user_version 1)
ASSESSED_CACHES = {"barnwell", "saluda", "jasper"}


def county_slug(c):
    c = re.sub(r"\s+county$", "", (c or ""), flags=re.I).lower().strip()
    return re.sub(r"[^a-z0-9]+", "_", c)


def out_dir(run):
    p = MAIN / "data" / "error_rates" / run
    p.mkdir(parents=True, exist_ok=True)
    return p


def rows(out):
    with open(out / "sample.jsonl") as f:
        return [json.loads(line) for line in f]


# ---------------------------------------------------------------- sample
def draw(pop, seed=SEED, per_signal=PER_SIGNAL, per_county=PER_COUNTY, overall=OVERALL):
    """{id: [draw names]}. pop: [(id, tier, grade, state, county, [signals])]."""
    rnd = random.Random(seed)
    picks = collections.defaultdict(list)
    warm = sorted(p for p in pop if p[1] == "WARM")
    by_sig, by_co = collections.defaultdict(list), collections.defaultdict(list)
    for i, tier, grade, st, co, sigs in sorted(pop):
        if tier == "HOT":
            picks[i].append("hot")
        if grade in ("A", "B"):
            picks[i].append("ab")
    for i, tier, grade, st, co, sigs in warm:
        by_co[f"{st}:{co}"].append(i)
        for s in sigs:
            by_sig[s].append(i)
    for s, ids in sorted(by_sig.items()):
        for i in rnd.sample(ids, min(per_signal, len(ids))):
            picks[i].append(f"sig:{s}")
    for c, ids in sorted(by_co.items()):
        for i in rnd.sample(ids, min(per_county, len(ids))):
            picks[i].append(f"co:{c}")
    for p in rnd.sample(warm, min(overall, len(warm))):
        picks[p[0]].append("warm")
    return picks


def sample(out):
    con = sqlite3.connect(f"file:{BOARD}?mode=ro", uri=True)
    q = ("select id, json_extract(doc,'$.raw.distress_stack.tier'), json_extract(doc,'$.raw.call_ready.tier'),"
         " state, county, json_extract(doc,'$.raw.distress_stack.signals') from listings")
    pop = [(i, t, g, st, co, json.loads(s) if s else []) for i, t, g, st, co, s in con.execute(q)
           if t in ("HOT", "WARM") or g in ("A", "B")]
    picks = draw(pop)
    with open(out / "sample.jsonl", "w") as f:
        for i in sorted(picks):
            k, d = con.execute("select dedupe_key, doc from listings where id=?", (i,)).fetchone()
            f.write(json.dumps({"id": i, "draws": picks[i], "dedupe_key": k, "doc": json.loads(d)}) + "\n")
    sizes = collections.Counter()
    for p in pop:
        sizes[p[1]] += 1
        if p[2] in ("A", "B"):
            sizes["ab"] += 1
    (out / "population.json").write_text(json.dumps(sizes))
    print("population", dict(sizes), "sampled rows", len(picks))


# ---------------------------------------------------------------- county records
def cache_records(state, county, pid):
    """Every cache record for the parcel, or None when the county has no readable cache."""
    c = county_slug(county)
    for name in (f"{c}_{state.lower()}", c):
        p = CACHE / f"{name}.sqlite"
        if not (p.exists() and p.stat().st_size):
            continue
        try:
            con = sqlite3.connect(f"file:{p}?mode=ro", uri=True)
            old_assessed = c in ASSESSED_CACHES and con.execute("pragma user_version").fetchone()[0] != 1
            for v in W.pid_variants(pid):
                got = con.execute("select owner,address,market_value,tax_value,bldg_value,improvement_value"
                                  " from parcels where id=? limit 8", (v,)).fetchall()
                if got:
                    return [{"owner": o, "address": a, "value": None if old_assessed else (m or (t if state == "NC" else None)),
                             "building": b if b is not None else imp, "src": "cache"} for o, a, m, t, b, imp in got]
            return []
        except sqlite3.Error:
            continue
    return None


_last = [0.0]


def onemap_batch(county, field, ids):
    time.sleep(max(0.0, 2.5 - (time.time() - _last[0])))
    _last[0] = time.time()
    inlist = ",".join("'" + v.replace("'", "''") + "'" for v in ids)
    q = {"where": f"cntyname='{county}' AND {field} IN ({inlist})", "returnGeometry": "false", "f": "json",
         "outFields": "parno,altparno,ownname,ownname2,siteadd,parval,landval,improvval", "resultRecordCount": "2000"}
    body = urllib.parse.urlencode(q).encode()
    try:
        r = json.load(urllib.request.urlopen(W.ONEMAP, data=body, timeout=90))
    except Exception as e:  # noqa: BLE001
        print("onemap error", county, str(e)[:80], flush=True)
        return None
    if r.get("features") is None:
        print("onemap error", county, json.dumps(r)[:120], flush=True)
        return None
    return [f["attributes"] for f in r["features"]]


def county(out):
    todo = rows(out)
    res, nc = {}, collections.defaultdict(list)
    for r in todo:
        d = r["doc"]
        if not d.get("parcel_id"):
            res[str(r["id"])] = {"nopid": True}
            continue
        res[str(r["id"])] = {"cache": cache_records(d["state"], d.get("county"), d["parcel_id"])}
        if d["state"] == "NC" and d.get("county"):
            nc[re.sub(r"\s+County$", "", d["county"])].append(r)
    for co, rs in sorted(nc.items()):
        missing = list(rs)
        for field in ("parno", "altparno"):
            variants = sorted({v for r in missing for v in W.pid_variants(r["doc"]["parcel_id"])})
            found = collections.defaultdict(list)
            for k in range(0, len(variants), 60):
                for a in onemap_batch(co, field, variants[k:k + 60]) or []:
                    found[str(a.get(field) or "").strip()].append(a)
            still = []
            for r in missing:
                hit = next((found[v] for v in W.pid_variants(r["doc"]["parcel_id"]) if found.get(v)), None)
                if not hit:
                    still.append(r)
                    continue
                res[str(r["id"])]["live"] = [{
                    "owner": " ".join(x for x in (a.get("ownname"), a.get("ownname2")) if x and x.strip()),
                    "address": (a.get("siteadd") or "").strip(), "value": a.get("parval"),
                    "building": a.get("improvval"), "src": "live"} for a in hit[:8]]
            missing = still
            if not missing:
                break
        print("county", co, len(rs), "not on layer", len(missing), flush=True)
        (out / "county.json").write_text(json.dumps(res))
    (out / "county.json").write_text(json.dumps(res))
    print("done", len(res))


# ---------------------------------------------------------------- live verifiers
async def _verifiers(todo, res, out):
    from foreclosure_scraper.verification.fetch import Fetcher
    from foreclosure_scraper.verification.registry import discover
    rest = out / "resting_hosts.json"
    src = MAIN / "var" / "verify_resting_hosts.json"
    if src.exists():
        shutil.copy(src, rest)
    client = Fetcher(min_interval_s=2.5, host_rest_file=rest)
    vs = [v for v in discover() if v.signal in ("tax_lien", "code_enforcement") and not v.wall]
    sem = asyncio.Semaphore(6)
    done = [0]

    async def one(r, v):
        async with sem:
            try:
                a = (await asyncio.wait_for(v.verify(r["doc"], client), timeout=90)).to_dict()
            except Exception as e:  # noqa: BLE001
                a = {"verdict": "unconfirmed", "verifier": v.name, "evidence": {"reason": type(e).__name__}}
            res.setdefault(str(r["id"]), {})[v.signal] = a
            done[0] += 1
            if done[0] % 50 == 0:
                (out / "verify.json").write_text(json.dumps(res))
                print("verified", done[0], flush=True)

    jobs = [one(r, v) for r in todo for v in vs if v.safe_applies(r["doc"])]
    print("verifier checks:", len(jobs), flush=True)
    await asyncio.gather(*jobs)
    print(client.stats())


def verify_pick(todo, per_county=4):
    """Rows whose tax or code claim gets a live answer: HOT and A/B first, then a few per county."""
    rnd = random.Random(SEED)
    claim = [r for r in todo if set(r["doc"]["raw"]["distress_stack"].get("signals", []))
             & (TAXSIG | {"code_enforcement"})]
    rnd.shuffle(claim)
    claim.sort(key=lambda r: not ({"hot", "ab"} & set(r["draws"])))
    seen, got = collections.Counter(), []
    for r in claim:
        k = (r["doc"]["state"], r["doc"].get("county"))
        cap = 40 if {"hot", "ab"} & set(r["draws"]) else per_county
        if seen[k] < cap:
            seen[k] += 1
            got.append(r)
    return got


def verify(out):
    res = {}
    asyncio.run(_verifiers(verify_pick(rows(out)), res, out))
    (out / "verify.json").write_text(json.dumps(res))


# ---------------------------------------------------------------- compare
def layer(o):
    """County records for the row: the live NC layer, else the county cache. None: not readable."""
    if o.get("live"):
        return o["live"]
    return o.get("cache")


def owner_class(d, rec):
    if rec is None:
        return "not_checkable"
    strip = lambda s: ESTATE.sub(" ", s or "")
    a, b = W.toks(strip(d.get("owner_name"))), W.toks(strip(rec.get("owner")))
    if not a or not b:
        return "not_checkable"
    j = len(a & b) / min(len(a), len(b))
    return "match" if j >= 0.99 else "partial" if j >= 0.5 else "different"


def best_record(d, recs):
    """The county record to compare with: the one naming the board's owner, else the first."""
    if not recs:
        return None
    order = {"match": 0, "partial": 1, "not_checkable": 2, "different": 3}
    return min(recs, key=lambda x: order[owner_class(d, x)])


def value_record(d, recs, rec):
    """A PIN can hold several records (a house and its land, two cards): among those naming the
    same owner as the chosen one, the value closest to the board's."""
    v = d.get("market_value") or d.get("tax_value") or d.get("assessed_value")
    same = [x for x in recs or [] if x.get("value") and owner_class(d, x) == owner_class(d, rec)]
    return min(same, key=lambda x: abs(float(v) / float(x["value"]) - 1)) if v and same else rec


def parcel_class(d, recs):
    if not d.get("parcel_id"):
        return "no_parcel_id"
    if recs is None:
        return "not_checkable"
    return "on_county_record" if recs else "not_on_county_record"


def address_class(d, rec):
    a = (d.get("street_address") or "").strip()
    if not a:
        return "blank"
    first = a.split()[0]
    if first == "0" or first.startswith("9999"):
        return "placeholder_number"
    if not first[0].isdigit():
        return "no_house_number"
    site = (rec or {}).get("address") or ""
    if not site or site.startswith("&") or not site.split()[0][:1].isdigit() or site.split()[0] == "0":
        return "not_checkable"
    return "match" if W.addr_cmp(a.split(",")[0], site) == "match" else "different"


def value_class(d, rec):
    v = d.get("market_value") or d.get("tax_value") or d.get("assessed_value")
    if not v:
        return "blank"
    if not rec or not rec.get("value"):
        return "not_checkable"
    r = float(v) / float(rec["value"])
    return "match" if 0.95 <= r <= 1.05 else "off_5_to_25pct" if 0.75 <= r <= 1.25 else "off_over_25pct"


def vacant_class(rec):
    b = (rec or {}).get("building")
    if b is None or b == "":
        return "not_checkable"
    b = float(b)
    return "no_building" if b <= 0 else "building_under_10k" if b < 10000 else "building_10k_or_more"


def death_class(d, rec):
    if (d["raw"].get("heir_research") or {}).get("death_status") == "proven":
        return "death_proven"
    words = (rec or {}).get("owner") or ""
    if not words:
        return "no_proof_roll_not_checkable"
    if LIFE.search(words) or LIFE.search(d.get("owner_name") or ""):
        return "life_estate_wording_no_death"
    if ESTATE.search(words):
        return "no_proof_roll_shows_heirs_or_estate"
    if owner_class(d, rec) == "different":
        return "roll_owner_is_someone_else"
    return "no_proof_roll_shows_plain_name"


def tax_answer(d, a):
    """('confirmed'|'wrong'|'unverified', [problems], reason) for one tax_lien answer."""
    if not a or a.get("verdict") == "unconfirmed":
        return "unverified", [], ((a or {}).get("evidence") or {}).get("reason") or "no_answer"
    ev = a.get("evidence") or {}
    if a["verdict"] in ("stale", "refuted"):
        return "wrong", [], ev.get("reason") or a["verdict"]
    t = d["raw"].get("tax_owed") or {}
    bal = t.get("balance")
    tot = ev.get("total_delinquent") or ev.get("total_late_balance") or ev.get("amount_due")
    yrs = t.get("years_delinquent")
    cy = ev.get("years_delinquent") or (len(ev["late_years_owed"]) if ev.get("late_years_owed") else None)
    prob = []
    if bal and tot and abs(float(bal) - float(tot)) > max(5, 0.05 * float(tot)):
        prob.append("balance_wrong")
    if yrs and cy and yrs != cy and not ev.get("total_delinquent_is_floor"):
        prob.append("years_wrong")
    if not (bal and tot):
        prob.append("balance_not_compared")
    return "confirmed", prob, ""


def compare(r, county_rec, live, ledger_recs, today):
    """{field: class} for one sampled row."""
    d = r["doc"]
    sig = set(d["raw"]["distress_stack"].get("signals", []))
    recs = layer(county_rec)
    rec = best_record(d, recs)
    out = {"parcel": parcel_class(d, recs), "owner": owner_class(d, rec), "address": address_class(d, rec),
           "value": value_class(d, value_record(d, recs, rec))}
    if out["value"].startswith("off_") and (d["raw"].get("value_check") or {}).get("status") == "unverified":
        out["value"] = "off_but_marked_unverified"
    if sig & TAXSIG:
        stored = ledger_recs.get("tax_lien")
        out["tax_stored"] = tax_answer(d, stored)[0]
        kind, prob, why = tax_answer(d, stored)
        for p in prob:
            out["tax_stored_" + p] = "yes"
        if kind == "wrong":
            out["tax_stored_why"] = why[:60]
        if "tax_lien" in live:
            k, p, why = tax_answer(d, live["tax_lien"])
            out["tax_live"] = k
            if k == "wrong":
                out["tax_live_why"] = why[:60]
            if k == "confirmed":
                out["tax_live_balance"] = "wrong" if "balance_wrong" in p else "not_compared" if "balance_not_compared" in p else "ok"
                out["tax_live_years"] = "wrong" if "years_wrong" in p else "ok"
    if "code_enforcement" in sig:
        a = live.get("code_enforcement") or ledger_recs.get("code_enforcement") or {}
        out["code"] = {"confirmed": "confirmed", "stale": "wrong", "refuted": "wrong"}.get(a.get("verdict"), "unverified")
    if "vacant_lot" in sig:
        out["vacant_lot"] = vacant_class(rec)
    if sig & DEATH:
        out["death"] = death_class(d, rec)
    gov = {g for x in ledger_recs.values() if x.get("verdict") in ("stale", "refuted")
           and str(x.get("expires_at") or "9999") > today for g in (x.get("governs") or [])}
    out["signal_refuted_but_kept"] = "+".join(sorted(sig & gov)) or "none"
    sale = d.get("sale_date")
    if sale:
        past = str(sale)[:10] < today
        out["sale_date"] = "past_no_status" if past and not d.get("auction_status") else "past_with_status" if past else "future"
    if d.get("defendant"):
        out["defendant"] = "court_case" if d.get("case_number") else "no_case"
    return out


def ledger_records(sample_rows):
    """{id: {signal: record}} from the ledgers on disk plus what the row already carries."""
    from foreclosure_scraper.models import Listing
    from foreclosure_scraper.verification.apply import apply_verification
    from foreclosure_scraper.verification.core import records_of
    lis = []
    for r in sample_rows:
        d = json.loads(json.dumps(r["doc"]))
        try:
            lis.append((r["id"], Listing.model_validate(d)))
        except Exception:  # noqa: BLE001
            lis.append((r["id"], None))
    apply_verification([x for _, x in lis if x is not None], directory=LEDGER)
    return {i: {x.get("signal"): x for x in records_of(li.raw)} if li is not None else {} for i, li in lis}


def report(out, today):
    todo = rows(out)
    cnty = json.loads((out / "county.json").read_text())
    live = json.loads((out / "verify.json").read_text()) if (out / "verify.json").exists() else {}
    led = ledger_records(todo)
    by_group = collections.defaultdict(lambda: collections.defaultdict(collections.Counter))
    with open(out / "flags.jsonl", "w") as f:
        for r in todo:
            i = str(r["id"])
            res = compare(r, cnty.get(i, {}), live.get(i, {}), led[r["id"]], today)
            f.write(json.dumps({"id": r["id"], "draws": r["draws"], "state": r["doc"]["state"],
                                "county": r["doc"].get("county"), "source": r["doc"].get("source"), "res": res}) + "\n")
            for g in r["draws"]:
                for k, v in res.items():
                    by_group[g][k][v] += 1
            tier = "all_sampled"
            for k, v in res.items():
                by_group[tier][k][v] += 1
    (out / "counts.json").write_text(json.dumps(by_group, indent=1, sort_keys=True))
    docs = TREE / "docs" / "handoff"
    write_table(by_group, docs / f"error_rates_by_county_{today}.tsv", "co:", ["state", "county"])
    write_table(by_group, docs / f"error_rates_by_signal_{today}.tsv", "sig:", ["signal"])
    for g in sorted(by_group):
        if g.startswith("co:"):
            continue
        print("==", g)
        for k in sorted(by_group[g]):
            print("  ", k, sum(by_group[g][k].values()), dict(by_group[g][k].most_common(8)))


BAD = {"parcel": {"not_on_county_record"}, "owner": {"different"}, "address": {"different", "placeholder_number"},
       "value": {"off_5_to_25pct", "off_over_25pct"}, "vacant_lot": {"building_10k_or_more"},
       "tax_stored": {"wrong"}, "tax_live": {"wrong"}, "tax_live_balance": {"wrong"}, "tax_live_years": {"wrong"}}
UNKNOWN = {"not_checkable", "blank", "no_parcel_id", "no_house_number", "unverified", "not_compared",
           "off_but_marked_unverified"}


def rate(counter, field):
    """(wrong, checked) for a field's class counts."""
    checked = sum(n for k, n in counter.items() if k not in UNKNOWN)
    return sum(n for k, n in counter.items() if k in BAD[field]), checked


def write_table(by_group, path, prefix, names):
    """One row per group `prefix:...`: rows sampled, then wrong and checked per field."""
    with open(path, "w") as f:
        w = csv.writer(f, delimiter="\t", lineterminator="\n")
        w.writerow([*names, "rows"] + [f"{k}_{x}" for k in BAD for x in ("wrong", "checked")])
        for g in sorted(by_group):
            if not g.startswith(prefix):
                continue
            c = by_group[g]
            w.writerow([*g[len(prefix):].split(":"), sum(c["owner"].values())]
                       + [v for k in BAD for v in rate(c.get(k, {}), k)])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("step", choices=["sample", "county", "verify", "report"])
    ap.add_argument("--run", default="2026-12-30")
    a = ap.parse_args()
    out = out_dir(a.run)
    if a.step == "report":
        report(out, a.run)
    else:
        {"sample": sample, "county": county, "verify": verify}[a.step](out)


if __name__ == "__main__":
    main()
