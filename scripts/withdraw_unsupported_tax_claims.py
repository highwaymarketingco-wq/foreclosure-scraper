#!/usr/bin/env python3
"""Take the tax claim off rows that have nothing behind it. The row stays.

OWNER DECISION 2026-12-24: a row typed as a tax row with no tax record, no county check and no
balance is not a tax lead. The claim is withdrawn the way a Charleston case type is
(enrichment_prior_correction, correction 6): listing_type becomes 'unknown', and the old type and
label are kept in raw['tax_claim_withdrawn'] so it can be put back. Recorded debt, probate and
every other block are untouched. A later roll scrape that matches the row brings its type back
through the normal merge; --restore puts back exactly what an undo file holds.

Two kinds of row are read, nothing else:

  cloud-roll shells   source nc_ptscloud_delinquent_tax, a tax-family type, no roll block and no
                      parcel number. Withdrawn ONLY when nothing supports the claim:
                        kept   a tax balance on the row
                        kept   the county site confirmed it (the row's latest decisive tax check, or the ledger)
                        kept   it can still be checked: a county parcel number in its lrcpwa block
                        kept   the roll flagged a tax foreclosure (tax_sale_status)
                        kept   a year record on the row (tax_aging_surfaced / two_year_delinquent)
                        withdrawn  the county site shows it paid (latest decisive check stale/refuted)
                        withdrawn  nothing but the type and the scrape-time description
  registry rows       ids given with --registry-ids (lien-agent filings whose unsourced figure was
                      already removed: raw['tax_owed_removed'] present, no balance left).

Dry run by default. --apply writes by row id (run it under scripts/with_board_lock.sh), undo
file first, WAL checkpoint, read back. --ids FILE limits the run to those row ids (used to
replay one machine's set on another; each row is still judged on its own content).

  scripts/withdraw_unsupported_tax_claims.py [--registry-ids FILE] [--ids FILE] [--ids-out FILE] [--apply]
  scripts/withdraw_unsupported_tax_claims.py --ids FILE --signal-stack [--apply]     (after the score write)
  scripts/withdraw_unsupported_tax_claims.py --restore UNDO.jsonl [--ids FILE] [--apply]
"""
from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
from collections import Counter
from datetime import date
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))

MARK = "tax_claim_withdrawn"
TAX_FAMILY = ("tax_lien", "tax_sale", "tax_bill_not_due", "tax_one_year_late")
ROLL_BLOCK = "nc_ptscloud_delinquent_tax"
RESTORE_NOTE = "a roll scrape or county check that matches this row puts the type back"
_PARCEL_IN_TEXT = re.compile(r"\(parcel\s+([0-9A-Za-z.\- ]{1,30})\)")


#: A withdrawn roll row the county then confirmed by its roll parcel number, with the same owner
#: (verifier tax_lien_ptscloud, evidence tax_parcel_from "withdrawn_roll_parcel"). The restore
#: keeps the number here so the row can be asked again later.
RESTORED = "tax_claim_restored"
RESTORED_WHY = "county bill search on the roll parcel number found a delinquent bill with the same owner"


def _num(v) -> str:
    return "".join(ch for ch in str(v or "") if ch.isalnum()).upper()


def county_confirmed_roll_parcel(entry, mark) -> bool:
    """The ledger entry is the bill search's `confirmed` on THIS row's roll parcel number with the
    county's owner the same as the row's. The number is compared because rows with no parcel and
    no address can share a ledger key (24 keys among the 960 withdrawn rows, 2026-12-24): one
    row's answer must not restore another."""
    lat = (entry or {}).get("latest") or {}
    ev = lat.get("evidence") if isinstance(lat.get("evidence"), dict) else {}
    own = _num(mark.get("roll_parcel_in_description")) if isinstance(mark, dict) else ""
    return bool(own and lat.get("verdict") == "confirmed" and lat.get("verifier") == "tax_lien_ptscloud"
                and ev.get("tax_parcel_from") == "withdrawn_roll_parcel" and ev.get("owner_match") == "same"
                and _num(ev.get("tax_parcel")) == own)


def restored_block(mark: dict, today) -> dict:
    return {"at": today.isoformat(), "why": RESTORED_WHY, "roll_parcel": mark.get("roll_parcel_in_description")}


def latest_decisive_tax_check(raw: dict) -> tuple[str, str] | None:
    """(verdict, checked_at) of the newest confirmed / stale / refuted tax check on the row."""
    best = None
    for r in raw.get("verification") or []:
        if not isinstance(r, dict) or r.get("signal") not in ("tax_lien", "tax_sale"):
            continue
        if r.get("verdict") not in ("confirmed", "stale", "refuted"):
            continue
        at = str(r.get("checked_at") or "")
        if best is None or at > best[1]:
            best = (str(r["verdict"]), at)
    return best


#: counties whose cloud-roll check can ask by the county parcel number a row's lrcpwa block holds
#: (tax_lien_ptscloud.LRC_REID_TENANTS): such a row can still be checked, so it is not withdrawn.
REID_COUNTIES = frozenset({"henderson", "madison", "hyde"})


def decide_shell(listing_type: str, parcel_id, raw: dict, county: str = "", ledger_verdict: str = "") -> tuple[str, str]:
    """('withdraw' | 'keep' | 'skip', why) for one cloud-roll row. `ledger_verdict`: the tax
    ledger's latest verdict for the row, which can be newer than the stamps on the row."""
    if listing_type not in TAX_FAMILY:
        return "skip", "not a tax-type row"
    if raw.get(ROLL_BLOCK) or (parcel_id or "").strip():
        return "skip", "has its roll record or a parcel number"
    owed = raw.get("tax_owed")
    if isinstance(owed, dict) and owed.get("balance"):
        return "keep", f"holds a tax balance ({owed.get('basis') or 'no basis stated'})"
    check = latest_decisive_tax_check(raw)
    if ledger_verdict == "confirmed" or (check and check[0] == "confirmed" and ledger_verdict not in ("stale", "refuted")):
        return "keep", "county site confirmed it"
    if check or ledger_verdict in ("stale", "refuted"):
        return "withdraw", "county site shows it paid"
    if isinstance(raw.get(RESTORED), dict):
        return "keep", "county confirmed its roll parcel number with the same owner"
    lrc = raw.get("lrcpwa")
    if isinstance(lrc, dict) and str(lrc.get("reid") or "").strip() and str(county or "").strip().lower() in REID_COUNTIES \
            and not ledger_verdict:
        return "keep", "can still be checked by its county parcel number"
    if raw.get("tax_sale_status"):
        return "keep", f"roll flagged tax sale status: {raw.get('tax_sale_status')}"
    if raw.get("tax_aging_surfaced") or raw.get("two_year_delinquent"):
        return "keep", "holds a year record"
    return "withdraw", "nothing but the type and the scrape-time description"


def decide_registry(listing_type: str, raw: dict) -> tuple[str, str]:
    if listing_type not in TAX_FAMILY:
        return "skip", "not a tax-type row"
    if not isinstance(raw.get("tax_owed_removed"), dict):
        return "keep", "no record of a removed figure on the row"
    if isinstance(raw.get("tax_owed"), dict) and raw["tax_owed"].get("balance"):
        return "keep", "holds a tax balance"
    check = latest_decisive_tax_check(raw)
    if check and check[0] == "confirmed":
        return "keep", "county site confirmed it"
    return "withdraw", "registry filing; its only figure had no source and was removed"


def mark_block(listing_type: str, raw: dict, why: str, description: str, today: date) -> dict:
    """The note left on the row. No key here is one the tax reader takes for an amount."""
    label = raw.get("tax_label") if isinstance(raw.get("tax_label"), dict) else {}
    m = _PARCEL_IN_TEXT.search(description or "")
    out = {"reason": why, "at": today.isoformat(), "listing_type": listing_type, "restore": RESTORE_NOTE}
    if label:
        out["label_was_type"] = label.get("was_type")
    if m:
        out["roll_parcel_in_description"] = m.group(1).strip()
    return out


TAX_SIGNALS = ("tax_lien", "tax_sale", "tax_lien_chronic")


def signal_stack_without_tax(ss, ds):
    """signal_stack with the tax signals the score no longer holds taken out; None = no change."""
    if not isinstance(ss, dict):
        return None
    scored = {(s.get("signal") or s.get("name")) if isinstance(s, dict) else s for s in ((ds or {}).get("signals") or [])}
    gone = [s for s in (ss.get("signals") or []) if s in TAX_SIGNALS and s not in scored]
    if not gone:
        return None
    from foreclosure_scraper.enrichment_lead_signals import _category_of
    out = dict(ss)
    out["signals"] = [s for s in ss["signals"] if s not in gone]
    still = {_category_of(s) for s in out["signals"]}
    out["categories"] = [c for c in (ss.get("categories") or []) if c in still]
    out["count"] = min(int(ss.get("count") or 0), len(out["categories"]))
    return out


def _ids(path: str) -> set[int]:
    return {int(x) for x in json.load(open(path))}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--registry-ids", default="")
    ap.add_argument("--ids", default="")
    ap.add_argument("--ids-out", default="")
    ap.add_argument("--restore", default="")
    ap.add_argument("--county-confirmed", action="store_true",
                    help="with --restore: put back only rows the county confirmed by their roll parcel "
                         "number with the same owner (this machine's tax ledger), and keep the number")
    ap.add_argument("--county-check-report", action="store_true",
                    help="read-only: what the tax ledger says about every withdrawn roll row")
    ap.add_argument("--signal-stack", action="store_true",
                    help="after the score write: with --ids, drop the tax signals from signal_stack on withdrawn rows")
    args = ap.parse_args(argv)
    from foreclosure_scraper import board_db
    from foreclosure_scraper.board_db import DELETE_RAW_FIELD
    today = date.today()
    ro = sqlite3.connect(f"file:{board_db.db_path()}?mode=ro", uri=True)
    from foreclosure_scraper.verification import ledger as _ledger
    led = _ledger.Ledger.load("tax_lien", strict=False)

    def ledger_verdict(row: dict) -> str:
        _k, e = led.find_row(row)
        return str(((e or {}).get("latest") or {}).get("verdict") or "")

    plan, undo, n = {}, [], Counter()
    by = Counter()

    if args.county_check_report:
        ok = []
        for i, key, county, doc in ro.execute(
                "select id, dedupe_key, county, doc from listings where source like ? and "
                "json_extract(doc,'$.raw.tax_claim_withdrawn') is not null", ("%" + ROLL_BLOCK,)):
            d = json.loads(doc)
            _k, e = led.find_row(dict(d, county=county))
            lat = (e or {}).get("latest") or {}
            ev = lat.get("evidence") if isinstance(lat.get("evidence"), dict) else {}
            mark = (d.get("raw") or {}).get(MARK)
            if county_confirmed_roll_parcel(e, mark):
                ok.append(i)
                what = "CONFIRMED on the roll parcel, same owner"
            elif not e:
                what = "not asked yet"
            elif isinstance(mark, dict) and _num(ev.get("tax_parcel")) not in ("", _num(mark.get("roll_parcel_in_description"))):
                what = "answer is about another row's number (shared ledger key): not asked for this row"
            else:
                what = f"{lat.get('verdict')}: {ev.get('reason') or ev.get('tax_parcel_from') or '-'}"
            by[("withdrawn roll row", what, str(county or "?"))] += 1
        print("withdrawn roll rows by county answer:")
        for k, v in sorted(by.items(), key=lambda x: (x[0][1], -x[1])):
            print(f"  {v:6d}  " + " | ".join(k))
        print("confirmed, ready to restore:", len(ok))
        if args.ids_out:
            json.dump(sorted(ok), open(args.ids_out, "w"))
        return 0

    if args.signal_stack:
        for i in sorted(_ids(args.ids)):
            key, doc = ro.execute("select dedupe_key, doc from listings where id=?", (i,)).fetchone()
            raw = json.loads(doc).get("raw") or {}
            ss = signal_stack_without_tax(raw.get("signal_stack"), raw.get("distress_stack")) if MARK in raw else None
            if ss is None:
                n["signal_stack: nothing to change"] += 1
                continue
            n["signal_stack: tax signal taken out"] += 1
            plan[i] = {"_expect_key": key, "raw": {"signal_stack": ss}}
            undo.append({"id": i, "key": key, "block": "signal_stack", "before": raw.get("signal_stack")})
    elif args.restore:
        only = _ids(args.ids) if args.ids else None
        for line in open(args.restore):
            u = json.loads(line)
            if only is not None and u["id"] not in only:
                continue
            if u.get("block") == "signal_stack":
                plan[u["id"]] = {"_expect_key": u["key"], "raw": {"signal_stack": u["before"]}}
                n["signal_stack put back"] += 1
                continue
            row = ro.execute("select dedupe_key, doc from listings where id=?", (u["id"],)).fetchone()
            if not row or row[0] != u["key"]:
                n["left: row gone or re-keyed"] += 1
                continue
            d = json.loads(row[1])
            raw = d.get("raw") or {}
            if d.get("listing_type") != "unknown" or MARK not in raw:
                n["left: no longer withdrawn (a fresher type is on the row)"] += 1
                continue
            patch = {MARK: DELETE_RAW_FIELD}
            if args.county_confirmed:
                # --ids is the list --county-check-report wrote on the machine that asked the
                # county. Here the ledger must agree, or (another machine's board) hold nothing.
                _k, e = led.find_row(d)
                if only is None or not isinstance(raw[MARK], dict):
                    n["left: --county-confirmed needs --ids (the confirmed list) and the row's note"] += 1
                    continue
                if e and not county_confirmed_roll_parcel(e, raw[MARK]):
                    n["left: this machine's ledger does not say confirmed with the same owner"] += 1
                    continue
                n["confirmed in this machine's ledger" if e else "confirmed on the asking machine (no entry here)"] += 1
                patch[RESTORED] = restored_block(raw[MARK], today)
            if u.get("tax_label") is not None:
                patch["tax_label"] = u["tax_label"]
            plan[u["id"]] = {"_expect_key": u["key"], "listing_type": u["listing_type"], "raw": patch}
            n[f"restore to {u['listing_type']}"] += 1
    else:
        only = _ids(args.ids) if args.ids else None
        reg = _ids(args.registry_ids) if args.registry_ids else set()
        q = "select id, dedupe_key, source, county, parcel_id, doc from listings where source like ?"
        rows = list(ro.execute(q, ("%" + ROLL_BLOCK,)))
        for i in sorted(reg):
            r = ro.execute(q.replace("source like ?", "id=?"), (i,)).fetchone()
            if r:
                rows.append(r)
            else:
                n["registry id not on this board"] += 1
        for i, key, src, county, pid, doc in rows:
            if only is not None and i not in only:
                continue
            d = json.loads(doc)
            raw = d.get("raw") if isinstance(d.get("raw"), dict) else {}
            lt = str(d.get("listing_type") or "")
            if i in reg:
                kind = "registry"
                act, why = decide_registry(lt, raw) if "liensnc" in str(src) else ("skip", "not a registry-source row")
            else:
                kind = "cloud roll"
                full = dict(d, source=src, county=county, parcel_id=pid)
                act, why = decide_shell(lt, pid, raw, str(county or ""), ledger_verdict(full))
            if act == "skip":
                if only is not None or i in reg:
                    n[f"{kind}: skipped: {why}"] += 1
                continue
            tier = (raw.get("distress_stack") or {}).get("tier") if isinstance(raw.get("distress_stack"), dict) else None
            n[f"{kind}: {act}: {re.sub(r' [(][0-9]{4}-[0-9]{2}[)]', '', why)}"] += 1
            by[(kind, act, str(county), lt, str(tier))] += 1
            if act != "withdraw":
                continue
            patch = {MARK: mark_block(lt, raw, why, str(d.get("description") or ""), today)}
            if "tax_label" in raw:
                patch["tax_label"] = DELETE_RAW_FIELD
            plan[i] = {"_expect_key": key, "listing_type": "unknown", "raw": patch}
            undo.append({"id": i, "key": key, "listing_type": lt, "tax_label": raw.get("tax_label")})

    print(("APPLY" if args.apply else "DRY RUN"), "| rows to write", len(plan))
    for k, v in sorted(n.items()):
        print(f"  {v:6d}  {k}")
    if by:
        print("by kind | action | county | type | stored tier:")
        for k, v in sorted(by.items(), key=lambda x: (x[0][0], x[0][1], -x[1])):
            print(f"  {v:6d}  " + " | ".join(k))
    if args.ids_out:
        json.dump(sorted(plan), open(args.ids_out, "w"))
    if not args.apply or not plan:
        return 0
    from foreclosure_scraper.web_artifact import patch_rows_by_id
    if not args.restore:
        tag = "signal_stack_" if args.signal_stack else ""
        up = REPO / "data" / "undo" / f"tax_claim_withdrawn_{tag}undo_{today.isoformat()}_{len(plan)}.jsonl"
        if up.exists():
            print("REFUSED: undo file exists:", up)
            return 2
        up.parent.mkdir(parents=True, exist_ok=True)
        with open(up, "w") as fh:
            for u in undo:
                fh.write(json.dumps(u, default=str) + "\n")
        assert sum(1 for _ in open(up)) == len(plan)
        print("undo written:", up, "| lines", len(undo))
    res = patch_rows_by_id(plan, {"tax_claim_withdrawn": f"{len(plan)} ids"}, docs_dir=REPO / "docs")
    print("patched:", {k: res.get(k) for k in ("applied", "stale", "not_found")})
    conn = board_db.connect()
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    conn.close()
    ro2 = sqlite3.connect(f"file:{board_db.db_path()}?mode=ro", uri=True)
    v = Counter()
    for i, p in plan.items():
        d = json.loads(ro2.execute("select doc from listings where id=?", (i,)).fetchone()[0])
        raw = d.get("raw") or {}
        ok = d.get("listing_type") == p.get("listing_type", d.get("listing_type")) and all(
            (k not in raw) if val is DELETE_RAW_FIELD else (raw.get(k) == val) for k, val in p["raw"].items())
        v["stored as planned" if ok else "DIFFERENT"] += 1
    print("read back:", dict(v))
    return 0 if not v.get("DIFFERENT") else 3


if __name__ == "__main__":
    raise SystemExit(main())
