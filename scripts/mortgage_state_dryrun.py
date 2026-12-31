#!/usr/bin/env python3
"""Three-state mortgage / adverse-lien field, DRY RUN (no board writes, no network).

States: unknown | searched_none_found | open   (DPA_LEAD_RULES section 3 rule 5,
evidence rule 1: a name-only match is never evidence).

Streams docs board via board_stream.iter_board_rows() one row at a time.
Reads only evidence already stored on each row's raw{}.  Writes
data/mortgage_state_dryrun.jsonl (rows with any sweep evidence) and
data/mortgage_state_dryrun_summary.json.
"""
import collections
import hashlib
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from foreclosure_scraper.board_stream import iter_board_rows  # noqa: E402

OUT = ROOT / "data" / "mortgage_state_dryrun.jsonl"
SUM = ROOT / "data" / "mortgage_state_dryrun_summary.json"
CAND_CAP = 40  # rod_candidates lists are truncated at 40 instruments

MORT = re.compile(r"\b(DEED OF TRUST|MORTGAGE|D T|DT|DOT|HELOC)\b")
SATIS = re.compile(r"(SATISF|RELEASE|CANCEL|REL OF)")


def norm(p):
    return re.sub(r"[^A-Z0-9]", "", str(p or "").upper())


def is_mort(t):
    t = str(t or "").upper()
    return bool(MORT.search(t)) and not SATIS.search(t)


def classify(raw, parcel):
    m = {"state": "unknown", "basis": "no_deed_office_search_on_row"}
    l = {"state": "unknown", "basis": "no_lien_sweep_on_row"}
    cand = raw.get("rod_candidates") if isinstance(raw.get("rod_candidates"), dict) else None
    unc = raw.get("rod_unconfirmed") if isinstance(raw.get("rod_unconfirmed"), dict) else None
    sw = raw.get("rod_lien_sweep") if isinstance(raw.get("rod_lien_sweep"), dict) else None
    docs = raw.get("rod_docs") if isinstance(raw.get("rod_docs"), list) else []

    # ---- OPEN mortgage: only a parcel-bound mortgage doc, no release on the list
    if parcel:
        bound = [d for d in docs if isinstance(d, dict) and norm(d.get("parcel_id")) == parcel]
        bm = [d for d in bound if is_mort(d.get("doc_type"))]
        anysat = any(SATIS.search(str(d.get("doc_type") or "").upper()) for d in docs if isinstance(d, dict))
        if bm and not anysat:
            d = max(bm, key=lambda x: str(x.get("recorded_date") or ""))
            m = {"state": "open", "basis": "parcel_bound_mortgage_doc_no_release_listed",
                 "date": str(d.get("recorded_date") or "")[:10] or None,
                 "lender": d.get("grantee"), "book": d.get("book"), "page": d.get("page")}
        elif bm:
            m = {"state": "unknown", "basis": "parcel_bound_mortgage_but_release_docs_present"}

    # ---- name-index evidence
    vest = False
    if cand:
        ref = raw.get("county_deed_ref") or {}
        bp = (str(ref.get("book")), str(ref.get("page")))
        ins = cand.get("instruments") or []
        n_ins = cand.get("instrument_count") or len(ins)
        capped = bool(cand.get("truncated")) or n_ins >= CAND_CAP or len(ins) >= CAND_CAP
        vest = bool(ref) and any((str(i.get("book")), str(i.get("page"))) == bp for i in ins)
        if m["state"] == "unknown":
            if cand.get("has_mortgage") or (cand.get("open_mortgages_est") or 0) > 0:
                m = {"state": "unknown", "basis": "name_only_mortgage_candidate",
                     "hint": "candidate_open", "vesting_deed_in_results": vest}
            elif capped:
                m = {"state": "unknown", "basis": "name_search_hit_result_cap"}
            elif vest and cand.get("mortgage_count") == 0:
                m = {"state": "searched_none_found",
                     "basis": "owner_name_index_vesting_deed_in_results_no_mortgage",
                     "searched_on": str(cand.get("fetched_at") or "")[:10]}
            else:
                m = {"state": "unknown", "basis": "name_search_owner_not_tied_to_parcel_deed"}
        if cand.get("has_adverse_lien"):
            l = {"state": "unknown", "basis": "name_only_lien_candidate", "hint": "candidate_open"}
        elif vest and not capped and cand.get("mortgage_count", 0) is not None:
            l = {"state": "searched_none_found", "basis": "owner_name_index_vesting_deed_in_results_no_adverse",
                 "searched_on": str(cand.get("fetched_at") or "")[:10]}
        elif capped:
            l = {"state": "unknown", "basis": "name_search_hit_result_cap"}
        else:
            l = {"state": "unknown", "basis": "name_search_owner_not_tied_to_parcel_deed"}
    elif unc and m["state"] == "unknown":
        m = {"state": "unknown", "basis": "owner_name_search_not_confirmed_for_parcel",
             "hint": "candidate_open" if unc.get("has_mortgage") else None}
        l = {"state": "unknown", "basis": "owner_name_search_not_confirmed_for_parcel",
             "hint": "candidate_open" if unc.get("has_adverse_lien") else None}

    # ---- county-wide adverse-lien sweep (doc classes judgment/lien/tax lien, 10y window)
    if sw:
        st = sw.get("status")
        if st == "none_found" and l["state"] == "unknown" or (st == "none_found" and l["basis"].startswith("name_search")):
            l = {"state": "searched_none_found", "basis": "county_adverse_lien_index_sweep_no_party_hit",
                 "searched_on": sw.get("checked_at"), "window": [sw.get("window_from"), sw.get("window_to")],
                 "platform": sw.get("platform")}
        elif st in ("found", "possible"):
            l = {"state": "unknown", "basis": "name_only_sweep_hit", "hint": "candidate_open",
                 "sweep_status": st, "searched_on": sw.get("checked_at")}
    return m, l, bool(cand or unc or sw or docs)


def main():
    cnt = collections.Counter()
    basis = collections.Counter()
    bycounty = collections.defaultdict(collections.Counter)
    n = 0
    with OUT.open("w") as fo:
        for r in iter_board_rows():
            n += 1
            raw = r.get("raw") or {}
            parcel = norm(r.get("parcel_id"))
            m, l, ev = classify(raw, parcel)
            cnt["m:" + m["state"]] += 1
            cnt["l:" + l["state"]] += 1
            basis["m|" + m["state"] + "|" + m["basis"]] += 1
            basis["l|" + l["state"] + "|" + l["basis"]] += 1
            if m.get("hint") == "candidate_open":
                cnt["m_unknown_with_candidate_open_hint"] += 1
            if l.get("hint") == "candidate_open":
                cnt["l_unknown_with_candidate_open_hint"] += 1
            if not ev:
                continue
            key = hashlib.sha1("|".join(str(r.get(k)) for k in ("source", "state", "county", "parcel_id", "street_address")).encode()).hexdigest()[:16]
            bycounty[f"{r.get('state')}:{r.get('county')}"]["m_" + m["state"]] += 1
            fo.write(json.dumps({"row_key": key, "source": r.get("source"), "state": r.get("state"),
                                 "county": r.get("county"), "parcel_id": r.get("parcel_id"),
                                 "mortgage": m, "adverse_lien": l}) + "\n")
    summ = {"rows": n, "counts": dict(cnt), "basis": dict(basis),
            "by_county_evidence_rows": {k: dict(v) for k, v in bycounty.items()}}
    SUM.write_text(json.dumps(summ, indent=1))
    print(json.dumps({"rows": n, **dict(cnt)}, indent=1))


if __name__ == "__main__":
    main()
