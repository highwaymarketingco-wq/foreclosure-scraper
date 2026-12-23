#!/usr/bin/env python3
"""Resumable Brunswick NC Register of Deeds backfill (raw['rod']) over plain HTTP. DRY-RUN TOOL:
it never writes the board (there is no apply stage); results land in state files only.

Gate (proved 2026-12-21, docs/reports/2026-12-21_brunswick_rod_math_captcha.md): the login page shows
four word-images (number, operator, number, 'Equals'). Gemini reads them (free; scripts/brunswick_rod_session.py),
POST login.ntk, follow the 'I have read, and agree' link, open Combined Real Property.
Silent-failure trap: a name search with Document Type '-ALL-' returns "no results" for EVERY name.
A name search only works with a concrete doc type, so each lookup runs one search per
(side, doc type) in LOOKUP_TYPES.

  select   stream the board read-only, write targets.jsonl (Brunswick rows with owner, no raw['rod'])
  lookup   --limit N   one session, resumable, appends to results.jsonl
  probe    --names N   sample proof, prints fill rate, writes sample json (no state files)
  status   counts from state files
"""
from __future__ import annotations
import argparse, json, os, re, sys, time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urljoin

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src")); sys.path.insert(0, str(REPO / "scripts"))
import httpx
from bs4 import BeautifulSoup
import brunswick_rod_session as S
import backfill_wake_rod as W

STATE_DIR = REPO / "docs" / "handoff" / "brunswick_rod_backfill"
LOOKUP_TYPES = ["DEED", "DEED OF TRUST", "NOTICE OF FORECLOSURE", "SUBSTITUTE TRUSTEE"]
SIDES = [("form_name1", "grantor"), ("form_name2", "grantee")]
PAGE = 10
PLATFORM = "brunswick_rod_http"

# ---------------- pure helpers (tested) ----------------
def is_brunswick_nc(rec: dict) -> bool:
    if (rec.get("state") or "").upper() != "NC":
        return False
    return (rec.get("county") or "").strip().upper().replace(" COUNTY", "") == "BRUNSWICK"

def query_text(name: str):
    """(OwnerName, search string). Humans: 'LAST FIRST' (middle dropped, partial names are allowed)."""
    who = W.query_owner(name)
    if who is None:
        return None, None
    if who.entity:
        return who, re.sub(r"[^A-Za-z0-9 &]", " ", who.last).strip()
    first = (getattr(who, "first", "") or "").split(" ")[0] if getattr(who, "first", "") else ""
    return who, f"{who.last} {first}".strip()

def _mdy(s: str):
    try:
        return datetime.strptime(s.strip(), "%m/%d/%Y").strftime("%Y-%m-%d")
    except ValueError:
        return None

def parse_results(html: str):
    """-> (status, total, [IndexRecord]). status: ok | none | error (page not recognisable)."""
    from foreclosure_scraper.rod.nc_chain import IndexRecord
    if "returned no results" in html:
        return "none", 0, []
    m = re.search(r"returned (\d+) record", html)
    if not m:
        return "error", 0, []
    total = int(m.group(1)); recs = []
    for blk in html.split("<b>Filing Date:</b>")[1:]:
        def fld(label):
            mm = re.search(r"<b>\s*" + label + r":\s*</b>\s*(?:<font[^>]*>)?\s*([^<]*)", blk)
            return mm.group(1).strip() if mm else None
        parties = lambda lab: [re.sub(r"\s+", " ", p).strip() for p in re.findall(
            r"<b>" + lab + r":\s*&nbsp;</b></td><td>(?:<font[^>]*>)?([^<]*)", blk)]
        date = re.match(r"\s*([\d/]+)", blk)
        recs.append(IndexRecord(recorded=_mdy(date.group(1)) if date else None, book=fld("Book"), page=fld("Page"),
                                doc_type=re.sub(r"\s*\(\d+\)\s*$", "", fld("Type") or ""), description=fld("Desc"),
                                grantors=parties("Grantor"), grantees=parties("Grantee")))
    return "ok", total, recs

def build_rod(who, records, truncated, now):
    from foreclosure_scraper.enrichment_generic_rod import _EMPTY
    from foreclosure_scraper.rod.classify import classify_rod_docs
    from foreclosure_scraper.rod.nc_chain import to_rod_doc
    mine = W.match_records(who, records)
    if not mine:
        if truncated:
            return None
        s = dict(_EMPTY); s.update({"fetched_at": now.isoformat(), "screened_none_found": True, "platform": PLATFORM})
        return s
    s = classify_rod_docs([to_rod_doc(r, "NC", "Brunswick", "inttek") for r in mine], "generic_rod")
    s["fetched_at"] = now.isoformat(); s["platform"] = PLATFORM
    if truncated:
        s["truncated"] = True
    return s

# ---------------- network ----------------
class Client:
    def __init__(self):
        self.cl = self.search_url = self.search_html = None
        self.solves = 0
    def login(self):
        cl, r, words, ans = S.open_session()
        self.solves += 1
        if "captcha_response" in r.text:
            raise RuntimeError(f"captcha rejected: {words} -> {ans}")
        def link(html, base, sub):
            for a in BeautifulSoup(html, "html.parser").find_all("a"):
                if sub in a.get_text():
                    return urljoin(base, a["href"])
        u = link(r.text, str(r.url), "I have read, and agree"); r2 = cl.get(u)
        u = link(r2.text, str(r2.url), "Combined Real"); r3 = cl.get(u)
        act = re.search(r'function do_detail.*?action="([^"]+)"', r3.text, re.S)
        if not act:
            raise RuntimeError("search form not reached")
        self.cl, self.search_html = cl, r3.text
        self.search_url = urljoin(str(r3.url), act.group(1))
        # control: a known-good search must return rows, else the session is not really working
        st, total, recs = self.search("form_name1", "SMITH", "DEED")
        if st != "ok" or not recs:
            raise RuntimeError(f"control search failed: {st} {total}")
        return words
    def search(self, field, text, doc_type):
        sb = BeautifulSoup(self.search_html, "html.parser")
        data = {i["name"]: i.get("value", "") for i in sb.find_all("input", type="hidden") if i.get("name")}
        data.update({"form_name1": "", "form_name2": "", "form_gr_human": "ALL", "form_ge_human": "ALL",
                     "form_date_from": "", "form_date_to": "", "form_subdivision": "", "form_book": "",
                     "form_page": "", "form_doc_type": doc_type, "form_sort": "on"})
        data[field] = text
        r = self.cl.post(self.search_url, data=data)
        if r.status_code != 200:
            return "error", 0, []
        return parse_results(r.text)

def lookup_name(c: Client, name: str, now) -> dict:
    who, q = query_text(name)
    if who is None or not q:
        return {"name": name, "status": "skipped", "reason": "unparseable"}
    recs, truncated, errs, searches = [], False, 0, 0
    seen = set()
    for field, side in SIDES:
        for dt in LOOKUP_TYPES:
            st, total, rr = c.search(field, q, dt); searches += 1
            if st == "error":
                errs += 1; continue
            if total > PAGE:
                truncated = True
            for r in rr:
                k = (r.book, r.page, r.doc_type, r.recorded, tuple(r.grantors), tuple(r.grantees))
                if k not in seen:
                    seen.add(k); recs.append(r)
    if errs:
        return {"name": name, "status": "not_searched", "reason": f"{errs}/{searches} searches errored"}
    rod = build_rod(who, recs, truncated, now)
    if rod is None:
        return {"name": name, "status": "not_searched", "reason": "truncated, no matching party"}
    return {"name": name, "status": "ok", "rod": rod, "query": q, "n_records": len(recs), "searches": searches,
            "matched": len(W.match_records(who, recs)), "truncated": truncated}

# ---------------- commands ----------------
def cmd_select(a):
    from foreclosure_scraper.board_stream import iter_board_rows
    def needs(rec):
        raw = rec.get("raw")
        return bool((rec.get("owner_name") or "").strip()) and not (isinstance(raw, dict) and "rod" in raw)
    stats = Counter(); pend = []
    key_fn = W._key_fn()
    for rec in iter_board_rows(REPO / "docs" / "listings.json.gz"):
        if not is_brunswick_nc(rec):
            continue
        stats["brunswick_rows"] += 1
        if not needs(rec):
            stats["no_owner_or_has_rod"] += 1; continue
        k = key_fn(rec)
        if k is None:
            stats["unkeyable"] += 1; continue
        pend.append({"key": k, "name": rec["owner_name"].strip()})
    cnt = Counter(t["key"] for t in pend)
    targets = [t for t in pend if cnt[t["key"]] == 1]
    stats["shared_key_skipped"] = len(pend) - len(targets); stats["selected"] = len(targets)
    print("select:", dict(stats), "distinct_names", len({t["name"] for t in targets}))
    if not a.dry_run:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        (STATE_DIR / "targets.jsonl").write_text("".join(json.dumps(t) + "\n" for t in targets))
    return 0

def cmd_lookup(a):
    targets = W._read_jsonl(STATE_DIR / "targets.jsonl")
    results = W._read_jsonl(STATE_DIR / "results.jsonl")
    names = W.names_to_lookup(targets, W.lookup_state(results))
    if a.shard:
        i, n = (int(x) for x in a.shard.split("/")); names = [x for k, x in enumerate(names) if k % n == i]
    names = names[: a.limit] if a.limit else names
    deadline = time.time() + a.max_minutes * 60 if a.max_minutes else None
    print(f"{len(names)} names to look up")
    c = Client(); c.login(); t0 = time.time(); out = Counter()
    for n in names:
        if deadline and time.time() > deadline:
            break
        if a.gap: time.sleep(a.gap)
        now = datetime.now(timezone.utc)
        try:
            res = lookup_name(c, n, now)
        except Exception as e:  # session lost etc: re-login once, never record as negative
            res = {"name": n, "status": "not_searched", "reason": str(e)[:100]}
            try: c.login()
            except Exception: pass
        out[res["status"]] += 1
        with open(STATE_DIR / "results.jsonl", "a") as f:
            f.write(json.dumps(res) + "\n")
    print(dict(out), f"{time.time()-t0:.0f}s solves={c.solves}")
    return 0

def cmd_probe(a):
    names = json.load(open(a.names_file))
    c = Client(); words = c.login(); print("gate solved:", words, "solves", c.solves)
    out = []
    for n in names[: a.n]:
        res = lookup_name(c, n, datetime.now(timezone.utc)); out.append(res)
        rod = res.get("rod") or {}
        print(f"{n!r:42} {res['status']:12} q={res.get('query')!r} recs={res.get('n_records')} matched={res.get('matched')} "
              f"none_found={rod.get('screened_none_found')} {res.get('reason','')}")
    Path(a.out).write_text(json.dumps(out, indent=1, default=str))
    ok = [r for r in out if r["status"] == "ok"]; hit = [r for r in ok if r.get("matched")]
    print(f"answered {len(ok)}/{len(out)}  with-matching-records {len(hit)}  solves={c.solves}")
    return 0

def _applied():
    return {x["key"] for x in W._read_jsonl(STATE_DIR / "applied.jsonl")}

def _patches():
    t = W._read_jsonl(STATE_DIR / "targets.jsonl"); st = W.lookup_state(W._read_jsonl(STATE_DIR / "results.jsonl"))
    return t, st, W.make_patches(t, st, _applied())

def cmd_apply_batch(a):
    """Runs INSIDE with_board_lock.sh: one patch_existing_rows pass."""
    from foreclosure_scraper.web_artifact import patch_existing_rows
    patches = json.loads(Path(a.batch_file).read_text())
    res = patch_existing_rows(patches, {"notes": "Brunswick NC ROD lien-existence by owner name (inttek math-captcha HTTP path)"},
                              docs_dir=REPO / "docs")
    print("PATCH_RESULT " + json.dumps(res, default=str)); return 0

def cmd_apply(a):
    import subprocess
    os.environ.setdefault("BOARD_PATCH_ALLOW_LARGE", "1")
    t, st, patches = _patches()
    print(f"finished lookups ready to apply: {len(patches):,} rows")
    if a.dry_run or not patches:
        return 0
    keys = list(patches)
    for b in range(0, len(keys), a.batch):
        if a.max_batches is not None and b // a.batch >= a.max_batches:
            break
        chunk = {k: patches[k] for k in keys[b:b + a.batch]}
        bf = STATE_DIR / "batch_current.json"; bf.write_text(json.dumps(chunk))
        p = subprocess.run(["scripts/with_board_lock.sh", "brunswick_rod_backfill", "--wait", str(a.lock_wait), "--",
                            str(REPO / ".venv/bin/python"), "scripts/backfill_brunswick_rod.py", "apply-batch", "--batch-file", str(bf)],
                           cwd=REPO, capture_output=True, text=True)
        out = p.stdout + p.stderr; m = re.search(r"PATCH_RESULT (\{.*\})", out)
        if p.returncode != 0 or not m:
            print(f"batch FAILED rc={p.returncode}: {out[-500:]}"); return 1
        res = json.loads(m.group(1)); print(f"batch {b // a.batch}: {len(chunk)} rows -> {res}")
        if not res.get("written"):
            print("not written; stopping"); return 1
        W._append_jsonl(STATE_DIR / "applied.jsonl", [{"key": k, "at": datetime.now(timezone.utc).isoformat()} for k in chunk])
    return 0

def cmd_status(a):
    t = W._read_jsonl(STATE_DIR / "targets.jsonl"); r = W.lookup_state(W._read_jsonl(STATE_DIR / "results.jsonl"))
    names = {x["name"] for x in t}; c = Counter()
    for n in names:
        s = r.get(n)
        c["never_tried" if s is None else s["status"] + ("_parked" if s["status"] != "ok" and s["attempts"] >= W.MAX_ATTEMPTS else "")] += 1
    ok_rows = sum(1 for x in t if r.get(x["name"], {}).get("status") == "ok")
    print(json.dumps({"target_rows": len(t), "distinct_names": len(names), "names": dict(c),
                      "rows_with_finished_lookup": ok_rows, "rows_applied": len(_applied())}))
    return 0

if __name__ == "__main__":
    ap = argparse.ArgumentParser(); sp = ap.add_subparsers(dest="cmd", required=True)
    s = sp.add_parser("select"); s.add_argument("--dry-run", action="store_true"); s.set_defaults(f=cmd_select)
    l = sp.add_parser("lookup"); l.add_argument("--limit", type=int)
    l.add_argument("--shard", default=""); l.add_argument("--max-minutes", type=float, default=0); l.add_argument("--gap", type=float, default=0.0)
    l.set_defaults(f=cmd_lookup)
    ap_ = sp.add_parser("apply"); ap_.add_argument("--dry-run", action="store_true"); ap_.add_argument("--batch", type=int, default=1500)
    ap_.add_argument("--max-batches", type=int); ap_.add_argument("--lock-wait", type=int, default=1800); ap_.set_defaults(f=cmd_apply)
    ab = sp.add_parser("apply-batch"); ab.add_argument("--batch-file", required=True); ab.set_defaults(f=cmd_apply_batch)
    p = sp.add_parser("probe"); p.add_argument("--names-file", required=True); p.add_argument("--n", type=int, default=15)
    p.add_argument("--out", required=True); p.set_defaults(f=cmd_probe)
    sp.add_parser("status").set_defaults(f=cmd_status)
    a = ap.parse_args(); sys.exit(a.f(a))
