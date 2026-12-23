#!/usr/bin/env python3
"""Bertie NC webtaxpay backfill, APPLYING (t_01f39a89). Resumable; board lock held only per apply.

  .venv/bin/python scripts/bertie_webtaxpay_apply.py run [--batch 50] [--max-spend 3.0]
  .venv/bin/python scripts/bertie_webtaxpay_apply.py --apply-patch FILE     # internal, under with_board_lock.sh

Selects Bertie NC rows without raw.webtaxpay_screen. Rows with no numeric parcel_id are stamped
result=no_lookup_key (not searched). Meaning of results:
  current_bill_only : unpaid bills exist but none past its delinquency date (NC: Jan 6 of year+1).
                      Recorded as a current bill; NOT delinquent; two_year_delinquent.years = 0.
  delinquent        : at least one matured unpaid year (tax_owed set to the matured balance).
  paid_up / no_match / no_exact_map_match: stated as such.
"""
from __future__ import annotations
import argparse, importlib.util, json, os, subprocess, sys, time
from datetime import date
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))
SCRATCH = Path(os.environ.get("TMPDIR", "/tmp"))
VAR = REPO / "var"; STATE = VAR / "bertie_webtaxpay_state.json"; SIDE = REPO / "data/backfill/bertie_webtaxpay_applied.jsonl"
STOP = VAR / "bertie_webtaxpay.stop"
SRC = "bertie_webtaxpay"

spec = importlib.util.spec_from_file_location("bw", REPO / "scripts/backfill_bertie_webtaxpay.py")
bw = importlib.util.module_from_spec(spec); spec.loader.exec_module(bw)


def apply_patch_file(path):
    from foreclosure_scraper.web_artifact import patch_existing_rows
    res = patch_existing_rows(json.loads(Path(path).read_text()), {"notes": "Bertie NC webtaxpay backfill (t_01f39a89)"}, docs_dir=REPO / "docs")
    print("patch result:", json.dumps(res)); return 0 if res.get("applied") is not None else 1


def select():
    from foreclosure_scraper import board_db
    out = []
    conn = board_db.connect()
    try:
        sh = board_db._Shared(conn)
        for k, doc, refs in conn.execute("SELECT dedupe_key, doc, shared_refs FROM listings WHERE state='NC' AND county='Bertie' ORDER BY id").fetchall():
            rec = sh.inflate(json.loads(doc), refs)
            if (rec.get("raw") or {}).get("webtaxpay_screen"):
                continue
            out.append((k, rec.get("parcel_id")))
    finally:
        conn.close()
    return out


def lookup(s, parcel):
    x = s.post(bw.U + "search.php", data={"search[search_by]": "mapNo", "search[search_by_string]": parcel, "tax_year": "", "search[year]": ""})
    if "Verification" in x.text[:3000] or "search_by" not in x.text:
        return {"status": "gate"}
    allb = bw.parse(x.text)
    if not allb:
        return {"status": "no_match"}
    bills = [b for b in allb if b["map"] == parcel and b["type"] == "R"]
    if not bills:
        return {"status": "no_exact_map_match"}
    unpaid = [b for b in bills if b["status"] == "UNPAID" and b["due"] > 0]
    today = date.today()
    mat = [b for b in unpaid if today > date(b["year"] + 1, 1, 6)]
    cur = [b for b in unpaid if b not in mat]
    my = sorted({b["year"] for b in mat})
    r = {"status": "ok", "bills_seen": len(bills), "years_seen": [min(b["year"] for b in bills), max(b["year"] for b in bills)],
         "matured_unpaid_years": my, "matured_due": round(sum(b["due"] for b in mat), 2),
         "current_unpaid_years": sorted({b["year"] for b in cur}), "current_bill_due": round(sum(b["due"] for b in cur), 2)}
    r["result"] = "delinquent" if mat else ("current_bill_only" if cur else "paid_up")
    return r


def patch_for(res):
    today = date.today().isoformat()
    scr = {"result": res.get("result") or res["status"], "fetched": today, "source": SRC}
    raw = {"webtaxpay_screen": scr}
    if res["status"] == "ok":
        scr.update({k: res[k] for k in ("bills_seen", "years_seen", "matured_unpaid_years", "matured_due", "current_unpaid_years", "current_bill_due")})
        my = res["matured_unpaid_years"]
        raw["two_year_delinquent"] = {"is_two_year_plus": len(my) >= 2, "years": len(my), "oldest_year": my[0] if my else None, "source": SRC}
        if res["matured_due"] > 0:
            raw["tax_owed"] = {"balance": res["matured_due"], "kind": "delinquent_tax", "source": SRC, "year": my[-1], "basis": "own_record"}
        if res["current_bill_due"] > 0:
            raw["current_tax_bill"] = {"balance": res["current_bill_due"], "years": res["current_unpaid_years"], "source": SRC, "delinquent": False}
    return {"raw": raw}


def run(a):
    VAR.mkdir(exist_ok=True); SIDE.parent.mkdir(parents=True, exist_ok=True)
    st = json.loads(STATE.read_text()) if STATE.exists() else {"start_balance": bw.balance(), "applied": 0, "solves": 0}
    STATE.write_text(json.dumps(st))
    todo = select(); print(f"to do: {len(todo)}", flush=True)
    s = None; i = 0
    while i < len(todo):
        if STOP.exists(): print("stop file"); return 0
        chunk = todo[i:i + a.batch]; patches = {}; capped = False
        for k, pid in chunk:
            if not (pid and pid.isdigit()):
                patches[k] = {"raw": {"webtaxpay_screen": {"result": "no_lookup_key", "fetched": date.today().isoformat(), "source": SRC, "parcel_id": pid}}}; continue
            r = None
            for attempt in range(3):
                if s is None:
                    if st["start_balance"] - bw.balance() >= a.max_spend: capped = True; break
                    s = bw.new_session(); st["solves"] += 1
                r = lookup(s, pid)
                if r["status"] == "gate": s = None; r = None; continue
                break
            if capped: break
            if r is None: continue  # not stamped, stays selected
            patches[k] = patch_for(r)
            with SIDE.open("a") as f: f.write(json.dumps({"key": k, "parcel_id": pid, **r}) + "\n")
            time.sleep(1.0)
        if patches:
            f = SCRATCH / f"bertie_wtp_{i:05d}.json"; f.write_text(json.dumps(patches))
            env = dict(os.environ, BOARD_APPEND_ALLOW_LARGE="1", BOARD_LOAD_ALLOW_LARGE="1", BOARD_PATCH_ALLOW_LARGE="1")
            for _try in range(6):  # rc 75 = lock/writers busy: keep the looked-up batch, retry the apply
                r = subprocess.run([str(REPO / "scripts/with_board_lock.sh"), f"bertie_wtp_{i}", "--wait", "3000", "--", str(REPO / ".venv/bin/python"), __file__, "--apply-patch", str(f)],
                                   cwd=REPO, env=env, capture_output=True, text=True)
                if r.returncode != 75: break
                time.sleep(120)
            print(f"[{i}] {len(patches)} patches rc={r.returncode} {(r.stdout or r.stderr).strip()[-250:]}", flush=True)
            if r.returncode != 0: return 3
            f.unlink(missing_ok=True)
            st["applied"] += len(patches); st["spent"] = round(st["start_balance"] - bw.balance(), 4); STATE.write_text(json.dumps(st))
        if capped: print("spend cap hit"); return 2
        i += a.batch
    print("done", st); return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser(); ap.add_argument("cmd", nargs="?"); ap.add_argument("--batch", type=int, default=50)
    ap.add_argument("--max-spend", type=float, default=3.0); ap.add_argument("--apply-patch")
    a = ap.parse_args()
    if a.apply_patch: sys.exit(apply_patch_file(a.apply_patch))
    sys.exit(run(a))
