#!/usr/bin/env python3
"""Count error rates per field from error_rate_audit.py's files (burndown R20, R51). Read only.
Writes data/error_rates/flags.tsv (per row, private) and counts.json (counts only)."""
import collections, json, re, sys
from pathlib import Path

TREE = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(TREE / "src"), str(TREE / "scripts")]
import warm_accuracy_audit as W  # noqa: E402

OUT = TREE / "data" / "error_rates"
ESTATE = re.compile(r"\bHEIRS?\b|\bHRS\b|\bESTATE\b|\bEST OF\b|\bDECEASED\b|\bDEC'?D\b", re.I)
LIFE = re.compile(r"\bLIFE[ /]*(ESTATE|EST|TENANT)\b|\bL/E\b", re.I)
DEATH_SIGNALS = {"estate_lead", "probate_deed", "probate", "probate_notice"}


def layer(o):
    """(owner, site address, county value) from the live layer, else the county parcel cache."""
    live, cache = o.get("live") or {}, o.get("cache") or {}
    if live.get("found"):
        a = live["attrs"]
        own = " ".join(x for x in (a.get("ownname"), a.get("ownname2")) if x and x.strip())
        return own, (a.get("siteadd") or "").strip(), a.get("parval"), "live"
    if cache.get("found"):
        return cache.get("owner") or "", (cache.get("address") or "").strip(), None, "cache"
    return None


def owner_class(d, lay):
    if lay is None or not lay[0]:
        return "not_checkable"
    strip = lambda s: ESTATE.sub(" ", s or "")
    a, b = W.toks(strip(d.get("owner_name"))), W.toks(strip(lay[0]))
    if not a or not b:
        return "not_checkable"
    j = len(a & b) / min(len(a), len(b))
    return "match" if j >= 0.99 else "partial" if j >= 0.5 else "different"


def address_class(d, lay):
    a = (d.get("street_address") or "").strip()
    if not a:
        return "blank"
    first = a.split()[0]
    if first in ("0", "99999") or first.startswith("9999"):
        return "placeholder_number"
    if not first[0].isdigit():
        return "no_house_number"
    if lay is None or not lay[1] or lay[1].startswith("&"):
        return "not_checkable"
    return "match" if W.addr_cmp(a.split(",")[0], lay[1]) == "match" else "different"


def value_class(d, lay):
    v = d.get("market_value") or d.get("tax_value") or d.get("assessed_value")
    if not v:
        return "blank"
    if lay is None or not lay[2]:
        return "not_checkable"
    r = float(v) / float(lay[2])
    return "match" if 0.95 <= r <= 1.05 else "off_5_to_25pct" if 0.75 <= r <= 1.25 else "off_over_25pct"


def tax_class(d, ver):
    raw = d["raw"]
    t = raw.get("tax_owed") or {}
    claims = t or set(raw["distress_stack"].get("signals", [])) & {"tax_lien", "tax_sale", "recorded_debt"}
    if not claims:
        return ("no_tax_claim",)
    a = (ver or {}).get("tax_lien")
    if a and a["verdict"] == "stale":
        return ("claim_wrong", a["evidence"].get("reason") or "paid_or_superseded")
    e = a["evidence"] if a and a["verdict"] == "confirmed" else None
    if e is None:
        return ("not_answered", (a or {}).get("evidence", {}).get("reason") or "no_verifier")
    out = []
    bal, tot = t.get("balance"), e.get("total_delinquent") or e.get("total_late_balance") or e.get("amount_due")
    yrs, cy = t.get("years_delinquent"), e.get("years_delinquent") or (len(e["late_years_owed"]) if e.get("late_years_owed") else None)
    if bal and tot and abs(bal - tot) > max(5, 0.05 * tot):
        out.append("balance_wrong")
    if yrs and cy and yrs != cy and not e.get("total_delinquent_is_floor"):
        out.append("years_wrong")
    if not (bal and tot):
        out.append("balance_not_comparable")
    return ("confirmed",) + tuple(out)


def death_class(d, lay):
    sig = set(d["raw"]["distress_stack"].get("signals", []))
    if not sig & DEATH_SIGNALS:
        return None
    if (d["raw"].get("heir_research") or {}).get("death_status") == "proven":
        return "death_proven"
    if lay is None or not lay[0]:
        return "no_proof_roll_not_checkable"
    words = lay[0]
    if LIFE.search(words) or LIFE.search(d.get("owner_name") or ""):
        return "life_estate_wording_no_death"
    if ESTATE.search(words):
        return "no_proof_roll_shows_heirs_or_estate"
    if owner_class(d, lay) == "different":
        return "roll_owner_is_someone_else"
    return "no_proof_roll_shows_plain_name"


def main():
    rows = [json.loads(l) for l in open(OUT / "sample.jsonl")]
    live = json.loads((OUT / "live.json").read_text())
    ver = json.loads((OUT / "verify.json").read_text())
    C = collections.defaultdict(collections.Counter)
    with open(OUT / "flags.tsv", "w") as f:
        for r in rows:
            d, t, key = r["doc"], r["tier"], str(r["id"])
            lay = layer(live.get(key, {}))
            v = ver.get(key, {}).get("verify")
            res = {"owner": owner_class(d, lay), "address": address_class(d, lay),
                   "value": value_class(d, lay), "tax": "+".join(tax_class(d, v)),
                   "death": death_class(d, lay)}
            party = d.get("defendant") or d.get("plaintiff")
            if party:
                same = W.toks(ESTATE.sub(" ", d.get("defendant") or "")) & W.toks(d.get("owner_name"))
                res["party"] = ("court_case" if d.get("case_number") else
                                "no_case_name_is_not_the_owner" if not same else "no_case_copy_of_owner_or_taxpayer")
            names = (d["raw"].get("heir_estate") or {}).get("heir_names") or []
            if names:
                bad = any(re.search(r";|\(\s|\s\)|%|\bOF\b|C/O|TRUST|'LT'", n["name"]) for n in names)
                res["heir_name_parse"] = "garbled" if bad else "ok"
            for k, val in res.items():
                if val:
                    C[f"{t} {k}"][val] += 1
            f.write("\t".join(str(x) for x in (t, r["id"], d["county"], d["source"].split(".")[-1], d.get("owner_name"),
                    d.get("street_address"), d.get("market_value"), lay, json.dumps(res))) + "\n")
    (OUT / "counts.json").write_text(json.dumps(C, indent=1, sort_keys=True))
    for k in sorted(C):
        print(k, sum(C[k].values()), dict(C[k].most_common()))


if __name__ == "__main__":
    main()
