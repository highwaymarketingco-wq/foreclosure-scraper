#!/usr/bin/env python3
"""Bertie NC webtaxpay delinquent-tax backfill. DRY RUN ONLY: never writes the board.

Selects Bertie NC board rows that have a parcel_id and no raw.two_year_delinquent, looks each
up on secure.webtaxpay.com (Cloudflare Turnstile solved via 2Captcha, one solve per session),
and appends one result line per parcel to a sidecar jsonl. Resumable: parcels already in the
sidecar are skipped. Spend is capped (default $1.00; the owner's lane cap is $2.00).

  .venv/bin/python scripts/backfill_bertie_webtaxpay.py --limit 20
  .venv/bin/python scripts/backfill_bertie_webtaxpay.py --rows-file sample.json --limit 20

Proven 2026-12-21: after the solve, search.php returns real bills. Map # search is a PREFIX
match (map 5813789626 returned 862 bills for 60+ sub-parcels), so results are filtered to an
exact Map # match. Board parcel_ids with dashes (e.g. 6864-33-8868) return nothing.
"""
from __future__ import annotations
import argparse, html, json, re, sys, time
from datetime import date
from pathlib import Path
from curl_cffi import requests as http

ROOT = Path(__file__).resolve().parent.parent
BOARD = ROOT / "docs" / "listings.json"
OUT = ROOT / "data" / "backfill" / "bertie_webtaxpay_dryrun.jsonl"
U = "https://secure.webtaxpay.com/"
RET = "index.php?county=bertie&state=NC"
SITEKEY = "0x4AAAAAACoWm_SuwAyz1JDk"
KEY = (ROOT / ".secrets" / "2captcha_api_key.txt").read_text().strip()


def balance() -> float:
    return float(http.get(f"https://2captcha.com/res.php?key={KEY}&action=getbalance&json=1").json()["request"])


def solve_turnstile(pageurl: str) -> str:
    j = http.post("https://2captcha.com/in.php", data={"key": KEY, "method": "turnstile", "sitekey": SITEKEY,
                  "pageurl": pageurl, "action": "site_access", "json": "1"}).json()
    if j["status"] != 1:
        raise RuntimeError(j)
    for _ in range(40):
        time.sleep(5)
        k = http.get(f"https://2captcha.com/res.php?key={KEY}&action=get&id={j['request']}&json=1").json()
        if k["status"] == 1:
            return k["request"]
        if k["request"] != "CAPCHA_NOT_READY":
            raise RuntimeError(k)
    raise RuntimeError("solve timeout")


def new_session():
    s = http.Session(impersonate="chrome")
    p = s.get(U + "?county=bertie&state=NC")
    tok = solve_turnstile(p.url)
    q = s.post(U + "challenge.php", data={"return": RET, "cf-turnstile-response": tok})
    if "search_by" not in q.text:
        raise RuntimeError("gate not passed")
    return s


def parse(h: str) -> list[dict]:
    out = []
    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", h, re.S):
        t = [re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", c))).strip()
             for c in re.findall(r"<td[^>]*>(.*?)</td>", tr, re.S)]
        if len(t) >= 9 and re.match(r"\d\d[A-Z]\d", t[1]):
            out.append({"bill": t[1], "year": int(t[2]), "map": t[4], "desc": t[5], "type": t[6],
                        "due": float(t[7] or 0), "status": t[8]})
    return out


def lookup(s, parcel: str) -> dict:
    x = s.post(U + "search.php", data={"search[search_by]": "mapNo", "search[search_by_string]": parcel,
                                       "tax_year": "", "search[year]": ""})
    if "Verification" in x.text[:3000] or "search_by" not in x.text:
        return {"parcel_id": parcel, "status": "gate"}  # session lost, caller re-solves
    allb = parse(x.text)  # parse first: the "No matching records" string can sit in a hidden template
    if not allb:
        return {"parcel_id": parcel, "status": "no_match"}
    bills = [b for b in allb if b["map"] == parcel and b["type"] == "R"]
    if not bills:
        return {"parcel_id": parcel, "status": "no_exact_map_match"}
    unpaid = [b for b in bills if b["status"] == "UNPAID" and b["due"] > 0]
    yrs = sorted({b["year"] for b in unpaid})
    matured = [y for y in yrs if date.today() > date(y + 1, 1, 6)]  # NC delinquent after Jan 5
    return {"parcel_id": parcel, "status": "ok", "bills_seen": len(bills), "unpaid_years": yrs,
            "matured_unpaid_years": matured, "two_year_plus": len(matured) >= 2,
            "total_due": round(sum(b["due"] for b in unpaid), 2), "fetched": date.today().isoformat()}


def select_rows(limit: int, rows_file: str | None, done: set[str]):
    """Bertie NC rows with a parcel_id and no raw.two_year_delinquent. Streams the board in chunks
    (never json.load the 7.8 GB file)."""
    def ok(o):
        p = o.get("parcel_id")
        return (o.get("state") == "NC" and o.get("county") == "Bertie" and p and p.isdigit()
                and not (o.get("raw") or {}).get("two_year_delinquent") and p not in done)
    if rows_file:
        for o in json.load(open(rows_file)):
            if ok(o): yield o["parcel_id"]
        return
    dec, buf, n, seen = json.JSONDecoder(), "", 0, set()
    with open(BOARD) as f:
        while n < limit:
            c = f.read(8_000_000)
            if not c: break
            buf += c; idx = 0
            while n < limit:
                m = re.search(r'"county": "Bertie"', buf[idx:])
                if not m: break
                pos = idx + m.start(); st = buf.rfind('{"source"', 0, pos)
                if st < 0: idx = pos + 10; continue
                try: o, e = dec.raw_decode(buf[st:])
                except ValueError: break
                idx = st + e
                if ok(o) and o["parcel_id"] not in seen:
                    seen.add(o["parcel_id"]); n += 1; yield o["parcel_id"]
            buf = buf[max(idx, len(buf) - 300000):]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=20)
    ap.add_argument("--rows-file")
    ap.add_argument("--max-spend", type=float, default=1.00)
    a = ap.parse_args()
    OUT.parent.mkdir(parents=True, exist_ok=True)
    done = {json.loads(l)["parcel_id"] for l in OUT.open()} if OUT.exists() else set()
    b0 = balance(); s = None; solves = 0; n = 0
    for pid in select_rows(a.limit, a.rows_file, done):
        if n >= a.limit: break
        for attempt in range(2):
            if s is None:
                if b0 - balance() >= a.max_spend: print("spend cap hit"); return
                s = new_session(); solves += 1
            r = lookup(s, pid)
            if r["status"] == "gate": s = None; continue
            break
        with OUT.open("a") as f: f.write(json.dumps(r) + "\n")
        n += 1; print(r)
        time.sleep(1.0)
    time.sleep(3)
    print(f"parcels {n}, solves {solves}, cost ${b0 - balance():.4f} (dry run, board untouched)")


if __name__ == "__main__":
    main()
