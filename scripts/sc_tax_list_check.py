#!/usr/bin/env python3
"""Greenville and Greenwood SC tax status from county LISTS, not one request per parcel.

WHY (burndown R6). About 261,000 rows from two county sources carried a tax claim that the
per-parcel verifiers would take weeks to check. Both counties give the answer in bulk:
  Greenville  the county's parcel tax layer (ArcGIS, ~245,000 bills, ~125 paged requests):
              bill year from ACCTNO, TOTTAX, PAIDDATE. Plus raw.greenville_tax_history where the
              board already holds the county's per-year bill list (prior years).
  Greenwood   a sweep newer than the one that made the claim (--greenwood-list). Without one the
              held 12/01 list (raw greenwood_corebtpay_delinquent_tax.bills) is all there is, and
              it cannot check itself: those rows are written unconfirmed.

Status per row: paid | unpaid_not_yet_due | confirmed_unpaid | unknown. It is stored as a normal
raw.verification tax_lien record (so the scorer and dashboard read it with no new key):
  confirmed_unpaid -> confirmed; paid -> refuted (by the deadline) or stale (after it);
  unpaid_not_yet_due -> refuted, as tax_lien_greenville (the dashboard reads stale as paid; the
  record expires the day the bill is late);
  unknown -> unconfirmed. A newer record, or a confirmed one this list cannot contradict, is kept.
A record names the parcel it matched (tax_parcel, tax_parcel_row_own), which call_ready.tax_fact
and tax_binding.restore_verified_tax require before they use it.

  pull  --root R                      one bulk read of the Greenville layer into R/data/
  plan  --root R --layer FILE         read-only over R/board.db, writes the plan to R/data/
  apply --root R PLAN [--apply]       dry run unless --apply; by row id, dedupe_key checked
  apply --root R --undo FILE --apply

After January 25 (the deadline plus the postmark grace) run pull, plan, apply again: an unpaid
2026 bill then reads confirmed_unpaid. Greenwood needs a new sweep file.
"""
from __future__ import annotations

import argparse
import gzip
import json
import os
import re
import sys
import time
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))

from foreclosure_scraper.verification.verifiers import _sc_bills as sb  # noqa: E402
from foreclosure_scraper.verification.verifiers import _tax_common as tc  # noqa: E402
from foreclosure_scraper import tax_binding as tb  # noqa: E402

LAYER = "https://www.gcgis.org/arcgis3/rest/services/GreenvilleNJ/QueryLayers/MapServer/0"
GREENVILLE = "counties_generic.arcgis_distress.greenville_unpaid_tax_parcels"
GREENWOOD = "counties_sc.greenwood_corebtpay_delinquent_tax"
GREENWOOD_HELD_DATE = "2026-12-01"      # the sweep that produced the held list
PAGE = 2000
PACE_S = 3.0
UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)"


def alnum(v) -> str:
    return re.sub(r"[^A-Z0-9]", "", str(v or "").upper())


# ---------------------------------------------------------------- pull

def pull(root: Path) -> Path:
    import httpx
    day = datetime.now(timezone.utc).date().isoformat()
    out = root / "data" / f"greenville_tax_layer_{day}.jsonl.gz"
    tmp = out.with_suffix(".part")
    with httpx.Client(timeout=90, headers={"User-Agent": UA}) as c:
        def get(params):
            r = c.get(LAYER + "/query", params={**params, "f": "json"})
            r.raise_for_status()                     # a refusing host ends the run: no retry
            d = r.json()
            if d.get("error"):
                raise RuntimeError(f"layer error: {d['error']}")
            return d
        total = get({"where": "1=1", "returnCountOnly": "true"})["count"]
        n = 0
        with gzip.open(tmp, "wt") as fh:
            while n < total:
                time.sleep(PACE_S)
                feats = get({"where": "1=1", "outFields": "OBJECTID,PIN,ACCTNO,TOTTAX,PAIDDATE",
                             "orderByFields": "OBJECTID", "returnGeometry": "false",
                             "resultOffset": n, "resultRecordCount": PAGE}).get("features") or []
                if not feats:
                    break
                for f in feats:
                    fh.write(json.dumps(f["attributes"]) + "\n")
                n += len(feats)
                print(f"pulled {n}/{total}", flush=True)
    if n < total:
        raise SystemExit(f"incomplete pull {n}/{total}: kept {tmp}, not used")
    tmp.replace(out)
    print(out)
    return out


def load_layer(path: Path) -> dict[str, dict[str, dict]]:
    """{PIN: {ACCTNO: {year, tax, paid_on}}}. A parcel drawn as several shapes repeats its bill."""
    by_pin: dict[str, dict] = defaultdict(dict)
    with gzip.open(path, "rt") as fh:
        for line in fh:
            a = json.loads(line)
            pin, acct = alnum(a.get("PIN")), str(a.get("ACCTNO") or "").strip()
            if not pin or not acct[:4].isdigit():
                continue
            paid = a.get("PAIDDATE")
            by_pin[pin][acct] = {
                "year": int(acct[:4]), "tax": float(a.get("TOTTAX") or 0),
                "paid_on": datetime.fromtimestamp(paid / 1000, timezone.utc).date() if paid else None}
    return by_pin


# ---------------------------------------------------------------- judging (pure)

def _d(v):
    try:
        return date.fromisoformat(str(v)[:10])
    except ValueError:
        return None


def history_bills(h: dict) -> list[sb.Bill]:
    return [sb.Bill(year=int(b["year"]), owed=float(b.get("owed") or 0), paid_on=_d(b.get("paid_on")),
                    late_flag=b.get("late_flag"), billed=b.get("billed"))
            for b in (h.get("bills") or []) if b.get("year")]


def _record(status: str, verdict: str, ev: dict, *, checked: date, expires: date, source: str,
            verifier: str, late_years=None, complete: bool = False, parcel: dict | None = None) -> dict:
    ev = {"status": status, "basis": "county list", **(parcel or {}), **ev}
    ev["chronic_claim"] = tc.history_claims(late_years, complete) if late_years is not None else "unknown"
    rec = {"signal": "tax_lien", "verdict": verdict, "evidence": ev, "source": source,
           "checked_at": f"{checked.isoformat()}T12:00:00Z", "verifier": verifier,
           "verifier_version": "v1", "expires_at": f"{expires.isoformat()}T00:00:00Z"}
    rec["governs"] = list(tc.governs_for(rec))
    return rec


def matched_parcel(row: dict, parcel) -> dict:
    """Evidence naming the parcel whose bills were read, and whether it is the row's own."""
    own = not tc.parcel_resolved(row) and tb.id_relation([str(parcel)], tb.row_ids(row)) == "same"
    return {"tax_parcel": str(parcel), "tax_parcel_row_own": own}


def judge(layer_bills: list[dict], layer_date: date, hist: list[sb.Bill], hist_date: date | None,
          *, source: str, verifier: str, has_list: bool = True, parcel: dict | None = None) -> dict:
    """One row's record. `layer_bills` [{year, tax, paid_on}] of its parcel from the county list
    read on `layer_date`; `hist` the held per-year bills read on `hist_date`."""
    kw = dict(source=source, verifier=verifier, parcel=parcel if layer_bills or hist else None)
    paid_on: dict[int, date] = {}
    for b in [*hist, *[sb.Bill(year=x["year"], paid_on=x["paid_on"]) for x in layer_bills]]:
        if b.paid_on:
            paid_on[b.year] = max(b.paid_on, paid_on.get(b.year, b.paid_on))
    # unpaid bills: the newer read wins; a payment seen by either read ends the balance
    unpaid: dict[int, tuple[float, date]] = {}
    for b in hist:
        if b.owed > 0:
            unpaid[b.year] = (b.owed, hist_date)
    settled = {b.year for b in hist if b.paid_on} - set(unpaid)     # fully paid per the history
    for y in {x["year"] for x in layer_bills}:
        same = [x for x in layer_bills if x["year"] == y]           # one parcel, several accounts
        owing = [x for x in same if not x["paid_on"] and x["tax"] > 0]
        if owing and y not in settled:
            unpaid[y] = (sum(x["tax"] for x in owing), layer_date)
        elif not owing:
            unpaid.pop(y, None)
    late_years = None
    if hist:
        late_years = sorted({b.year for b in hist if b.year >= tc.HISTORY_FROM_LEVY
                             and sb.is_eligible(b.year, layer_date)
                             and (b.year in unpaid or sb.lateness(b))})
        kw.update(late_years=late_years, complete=True)

    # late = unpaid at a read made after the deadline and the postmark grace
    late = {y: v for y, v in unpaid.items() if v[1] > sb.deadline(y) + timedelta(days=sb.GRACE_DAYS)}
    if late:
        checked = max(v[1] for v in late.values())
        return _record("confirmed_unpaid", "confirmed", {
            "delinquent_by_year": {str(y): round(v[0], 2) for y, v in sorted(late.items())},
            "total_delinquent": round(sum(v[0] for v in late.values()), 2),
            "years_delinquent": len(late)}, checked=checked,
            expires=checked + timedelta(days=30), **kw)
    years = {b.year for b in hist} | {x["year"] for x in layer_bills}
    checked = layer_date if layer_bills or not hist_date else hist_date
    if not years:
        reason = "parcel_not_on_county_list" if has_list else "no_county_list"
        return _record("unknown", "unconfirmed", {"reason": reason}, checked=layer_date,
                       expires=layer_date + timedelta(days=7), **kw)
    year = max(years)
    if year in unpaid:
        dl = sb.deadline(year)
        amount, read = unpaid[year]
        if read <= dl:
            return _record("unpaid_not_yet_due", "refuted", {
                "reason": "not_yet_delinquent", "bill_year": year, "due": dl.isoformat(),
                "amount_due": round(amount, 2), "delinquent_by_year": {}, "total_delinquent": 0.0,
                "years_delinquent": 0, "not_yet_delinquent_due": {str(year): round(amount, 2)},
                "note": "only the current levy is unpaid; it is not delinquent yet"},
                checked=read, expires=dl + timedelta(days=1), **kw)
        return _record("unknown", "unconfirmed", {"reason": "within_postmark_grace", "bill_year": year},
                       checked=read, expires=read + timedelta(days=7), **kw)
    if year in paid_on:
        by_deadline = paid_on[year] <= sb.deadline(year)
        # once a newer bill is due, this answer says nothing about it
        return _record("paid", "refuted" if by_deadline else "stale", {
            "bill_year": year, "paid_on": paid_on[year].isoformat()}, checked=checked,
            expires=date(year + 1, 10, 1) if year + 1 >= layer_date.year else checked + timedelta(days=30),
            **kw)
    return _record("unknown", "unconfirmed", {"reason": "no_payment_and_no_balance", "bill_year": year},
                   checked=checked, expires=checked + timedelta(days=7), **kw)


def row_record(row: dict, layer: dict, layer_date: date, gw: dict | None, gw_date: date) -> dict | None:
    raw = row.get("raw") or {}
    if row.get("source") == GREENVILLE:
        pin = alnum(row.get("parcel_id"))
        h = raw.get("greenville_tax_history") or {}
        hist, hdate = [], None
        if h and alnum(h.get("map_number")) == pin and _d(h.get("fetched_at")):
            hist, hdate = history_bills(h), _d(h.get("fetched_at"))
        parcel = matched_parcel(row, pin)
        rec = judge(list((layer.get(pin) or {}).values()), layer_date, hist, hdate,
                    source="greenvillecounty.org parcel tax layer (gcgis.org)",
                    verifier="tax_list_greenville", parcel=parcel)
        # the claim names a year the list no longer carries and no history covers it
        claimed = str((raw.get("arcgis_distress") or {}).get("ACCTNO") or "")[:4]
        if (claimed.isdigit() and not hist and rec["evidence"]["status"] != "confirmed_unpaid"
                and int(claimed) < (rec["evidence"].get("bill_year") or 0)):
            # what the list says about a later bill does not answer the claim
            return _record("unknown", "unconfirmed",
                           {"reason": "claimed_year_not_on_list", "bill_year": int(claimed)},
                           checked=layer_date, expires=layer_date + timedelta(days=30),
                           source=rec["source"], verifier=rec["verifier"], parcel=parcel)
        return rec
    if row.get("source") == GREENWOOD:
        block = raw.get("greenwood_corebtpay_delinquent_tax") or {}
        pid = alnum(block.get("parcel_id") or row.get("parcel_id"))   # whose bills these are
        kw = dict(source="greenwoodco.corebtpay.com unpaid list", verifier="tax_list_greenwood")
        newer = gw is not None and gw_date > date.fromisoformat(GREENWOOD_HELD_DATE)
        bills = gw.get(pid) if newer else block.get("bills")
        if newer and bills is None:   # gone from the newer unpaid list: not proof it was paid
            return _record("unknown", "unconfirmed", {"reason": "not_on_newer_unpaid_list"},
                           checked=gw_date, expires=gw_date + timedelta(days=30), **kw)
        listed = [{"year": int(b["year"]), "tax": float(b.get("amount") or 0), "paid_on": None}
                  for b in bills or [] if b.get("year") and "unpaid" in str(b.get("status")).lower()]
        seen: dict = {(x["year"], x["tax"]): x for x in listed}   # the portal repeats bills
        by_year: dict = {}
        for x in seen.values():
            by_year.setdefault(x["year"], dict(x, tax=0.0))["tax"] += x["tax"]
        parcel = matched_parcel(row, pid) if pid and by_year else None
        if not newer:
            # the held list is what made the claim: reading it again checks nothing
            return _record("unknown", "unconfirmed", {
                "reason": "only_the_list_that_made_the_claim", "list_date": GREENWOOD_HELD_DATE,
                "listed_years": sorted(by_year)}, checked=date.fromisoformat(GREENWOOD_HELD_DATE),
                expires=layer_date + timedelta(days=30), parcel=parcel, **kw)
        return judge(list(by_year.values()), gw_date, [], None, parcel=parcel, **kw)
    return None


def merged(old: list, new: dict) -> list | None:
    """The row's verification list with `new` in it, or None to leave the row as it is."""
    recs = old if isinstance(old, list) else []
    mine = [r for r in recs if isinstance(r, dict) and r.get("signal") == "tax_lien"]
    status = new["evidence"]["status"]
    for r in mine:
        same_verifier = r.get("verifier") == new["verifier"]
        if not same_verifier and str(r.get("checked_at") or "") > new["checked_at"]:
            return None                                  # a newer read of the county site
        if status == "unknown" and r.get("verdict") in ("confirmed", "refuted", "stale"):
            return None
        ev = r.get("evidence") or {}
        if r.get("verdict") == "confirmed" and status != "confirmed_unpaid":
            owed = {int(y) for y in (ev.get("delinquent_by_year") or {})}
            if not owed or new["evidence"].get("bill_year") not in owed:
                return None                              # this list cannot contradict it
        if r == new:
            return None
    keep = [r for r in recs if not (isinstance(r, dict) and r.get("signal") == "tax_lien")]
    return sorted(keep + [new], key=lambda r: str(r.get("signal")))


# ---------------------------------------------------------------- plan / apply

def plan(root: Path, layer_path: Path, gw_path: Path | None, gw_date: date) -> Path:
    import sqlite3
    m = re.search(r"(\d{4}-\d{2}-\d{2})", layer_path.name)
    layer_date = date.fromisoformat(m.group(1))
    layer = load_layer(layer_path)
    gw = None
    if gw_path:
        gw = {alnum(r.get("parcel_id")): (r.get("raw") or {}).get(
            "greenwood_corebtpay_delinquent_tax", {}).get("bills") or [] for r in json.load(open(gw_path))}
    out = root / "data" / f"sc_tax_list_check_plan_{layer_date}.jsonl.gz"
    n: Counter = Counter()
    conn = sqlite3.connect(f"file:{root / 'board.db'}?mode=ro", uri=True)
    with gzip.open(out, "wt") as fh:
        for src in (GREENVILLE, GREENWOOD):
            cur = conn.execute("SELECT id, dedupe_key, doc FROM listings WHERE source=?", (src,))
            for lid, key, doc in cur:
                row = json.loads(doc)
                rec = row_record(row, layer, layer_date, gw, gw_date)
                county = row.get("county")
                n[f"{county} rows"] += 1
                n[f"{county} {rec['evidence']['status']}"] += 1
                if merged((row.get("raw") or {}).get("verification"), rec) is None:
                    n[f"{county} kept existing record"] += 1
                    continue
                n[f"{county} to write"] += 1
                if row.get("listing_type") == "tax_lien":
                    n[f"{county} tax_lien-typed {rec['evidence']['status']}"] += 1
                fh.write(json.dumps({"id": lid, "key": key, "rec": rec}) + "\n")
    conn.close()
    out.with_suffix(".summary.json").write_text(json.dumps(dict(sorted(n.items())), indent=1))
    print(json.dumps(dict(sorted(n.items())), indent=1))
    print(out)
    return out


def _connect_env(root: Path) -> None:
    os.environ["BOARD_DB"] = str(root / "board.db")


def _lock(root: Path):
    from foreclosure_scraper.web_artifact import board_lock
    return board_lock(root, owner="sc_tax_list_check", wait=3600, poll=10)


def _docs(root: Path) -> Path:
    return root / "docs"


def apply(root: Path, path: Path | None, undo_path: Path | None, write: bool, batch: int = 5000) -> None:
    _connect_env(root)
    from foreclosure_scraper import board_db
    from foreclosure_scraper.web_artifact import patch_rows_by_id

    src = undo_path or path
    opener = gzip.open if src.suffix == ".gz" else open
    with opener(src, "rt") as fh:
        items = [json.loads(line) for line in fh if line.strip()]
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    undo_out = root / "data" / "undo" / f"sc_tax_list_check_{stamp}.jsonl"
    n: Counter = Counter()
    for i in range(0, len(items), batch):
        with _lock(root):
            conn = board_db.connect() if write else board_db.connect_ro()
            patches, undo = {}, []
            for it in items[i:i + batch]:
                hit = conn.execute("SELECT dedupe_key, doc FROM listings WHERE id=?",
                                   (it["id"],)).fetchone()
                if hit is None or hit[0] != it["key"]:
                    n["skipped_id_key_mismatch"] += 1
                    continue
                old = (json.loads(hit[1]).get("raw") or {}).get("verification")
                if undo_path:
                    value = it["verification"] if it["verification"] is not None else board_db.DELETE_RAW_FIELD
                else:
                    value = merged(old, it["rec"])
                    if value is None:
                        n["kept_existing"] += 1
                        continue
                n["rows"] += 1
                patches[it["id"]] = {"raw": {"verification": value}, "_expect_key": it["key"]}
                undo.append({"id": it["id"], "key": it["key"], "verification": old})
            conn.close()
            if write and patches:
                if not undo_path:                        # undo lands before the rows change
                    undo_out.parent.mkdir(parents=True, exist_ok=True)
                    with open(undo_out, "a") as fh:
                        fh.writelines(json.dumps(u) + "\n" for u in undo)
                res = patch_rows_by_id(patches, {}, _docs(root))
                n["applied"] += res["applied"]
                n["stale"] += res["stale"]
        print(f"{min(i + batch, len(items))}/{len(items)} {dict(n)}", flush=True)
    if not write:
        print("DRY RUN: nothing written")
    elif not undo_path:
        print("undo file:", undo_out)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("command", choices=("pull", "plan", "apply"))
    ap.add_argument("plan_file", nargs="?")
    ap.add_argument("--root", type=Path, default=REPO, help="the tree that holds board.db and data/")
    ap.add_argument("--layer", type=Path)
    ap.add_argument("--greenwood-list", type=Path, help="a newer Greenwood sweep (JSON list of rows)")
    ap.add_argument("--greenwood-list-date", default=GREENWOOD_HELD_DATE)
    ap.add_argument("--undo", type=Path)
    ap.add_argument("--apply", action="store_true")
    a = ap.parse_args()
    if a.command == "pull":
        pull(a.root)
    elif a.command == "plan":
        if not a.layer:
            ap.error("plan needs --layer")
        plan(a.root, a.layer, a.greenwood_list, date.fromisoformat(a.greenwood_list_date))
    else:
        if not (a.plan_file or a.undo):
            ap.error("apply needs a plan file or --undo")
        apply(a.root, Path(a.plan_file) if a.plan_file else None, a.undo, a.apply)


if __name__ == "__main__":
    main()
