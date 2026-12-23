#!/usr/bin/env python3
"""Orange ROD lookups -> binding gate -> landing PLAN. READ-ONLY: never writes the board.

Replays the stored name-index records of data/orange_rod_lookups_2026-12-22.jsonl through
rod.nc_chain.build_chain (depth 0: no new network) and enrichment_rod_chain.bind_chain against the
lead's own board row. Writes data/orange_rod_landing_plan.json (per-key patch, undo, class) and
prints counts.
"""
import sys, json, collections
from pathlib import Path
REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src")); sys.path.insert(0, str(REPO / "scripts"))
from foreclosure_scraper.board_stream import iter_board_rows
from foreclosure_scraper.models import Listing
from foreclosure_scraper.rod.nc_chain import IndexRecord, SearchResult, build_chain, parse_owner
from foreclosure_scraper.enrichment_rod_chain import bind_chain
from foreclosure_scraper.web_artifact import _APPEND_SIG_FIELDS

RES = REPO / "data" / "orange_rod_lookups_2026-12-22.jsonl"
PLAN = REPO / "data" / "orange_rod_landing_plan.json"

# latest ok result per key (errors ignored; a later ok supersedes)
res = {}
for l in RES.open():
    d = json.loads(l)
    if d["status"] == "ok":
        res[d["key"]] = d
errs = collections.Counter()
for l in RES.open():
    d = json.loads(l)
    if d["status"] != "ok" and d["key"] not in res:
        errs[(d["status"], (d.get("reason") or "")[:60])] += 1

rows = {}          # key -> Listing
keycount = collections.Counter()
for rec in iter_board_rows(REPO / "docs" / "listings.json.gz"):
    if str(rec.get("state") or "").upper() != "NC":
        continue
    if str(rec.get("county") or "").replace(" County", "").strip() != "Orange":
        continue
    raw = rec.get("raw") if isinstance(rec.get("raw"), dict) else {}
    li = Listing.model_construct(**{k: rec.get(k) for k in _APPEND_SIG_FIELDS if k in rec})
    li.raw = dict(raw); li.county, li.state = "Orange", "NC"
    li.owner_name = rec.get("owner_name") or rec.get("defendant")
    k = li.dedupe_key()
    keycount[k] += 1
    if k in res:
        rows[k] = li

def mk_search(d):
    recs = [IndexRecord(**{f: x.get(f) for f in ("recorded", "book", "page", "instrument_no", "category",
            "description", "xref", "index_code")}, doc_type=x.get("doc_type") or "",
            grantors=x.get("grantors") or [], grantees=x.get("grantees") or []) for x in d["records"]]
    sr = SearchResult(records=recs, status="ok", total=d.get("total"), truncated=bool(d.get("truncated")))
    return lambda owner, side, since: sr

cls = collections.Counter(); plan = {}
for k, d in res.items():
    li = rows.get(k)
    if li is None:
        cls["no_board_row_now"] += 1; continue
    if keycount[k] > 1:
        cls["ambiguous_key_multi_rows"] += 1; continue
    if (li.raw or {}).get("rod_chain"):
        cls["already_has_rod_chain"] += 1; continue
    chain = build_chain(platform="nc_cchs_classic", state="NC", county="Orange", owner_name=li.owner_name,
                        search=mk_search(d), depth=0)
    if chain["status"] != "ok":
        cls[f"chain_{chain['status']}"] += 1; continue
    b = bind_chain(li, chain)
    chain["binding"] = b
    c = b["status"]
    if c == "contradicted":
        cls["unbound_contradicted"] += 1; continue
    cls["bound_" + c if c in ("sale_date", "book_page") else "name_only"] += 1
    plan[k] = {"class": "bound" if c in ("sale_date", "book_page") else "name_only",
               "binding": c, "reason": b.get("reason"), "owner": li.owner_name,
               "street": getattr(li, "street_address", None), "parcel_id": getattr(li, "parcel_id", None),
               "patch": {"raw": {"rod_chain": chain}},
               "undo": {"raw": {"rod_chain": None}, "prior_raw_rod_chain_present": False}}
PLAN.write_text(json.dumps({"results_ok_keys": len(res), "errors_unresolved": {str(k): v for k, v in errs.items()},
                            "classes": dict(cls), "plan": plan}, default=str))
print("ok keys", len(res), "unresolved errors", dict(errs))
print("classes", dict(cls))
print("bound", sum(1 for p in plan.values() if p["class"] == "bound"),
      "name_only", sum(1 for p in plan.values() if p["class"] == "name_only"))
