#!/usr/bin/env python3
"""Repair the stored rows behind the measured call errors (docs/handoff/error_rates_2026-12-29.md).

  value      HOT Buncombe rows: the county page and its newest bill are read, and the bill's
             "Real Value" is written where it differs (the page's "Value" is the bill's Total,
             net of exemptions, so it is never written by itself). Any other row where a county
             figure disagrees: marked unverified (raw['value_check']). Never a parcel cache.
  tax        heir/estate rows: the county check's past-due total and years where it answered
             (tax_binding.restore_verified_tax); otherwise labelled one bill, not verified
  road       "99999 SOME RD" leaves street_address and is kept as raw['situs_road_only']
  phone      voter-file phones re-gated: owner's name AND street, never on a decedent row. The
             number is kept; only do_not_dial / identity_check change
  heir_names one entry per person, the person said to have died labelled decedent
  sale_date  SC heir-estate rows: the parcel roll's last deed date is not a sale date

Life-estate wording needs no data change: the scorer stops counting it at the next re-score.

  scripts/apply_call_errors.py                      # dry run: counts and a plan under data/
  scripts/apply_call_errors.py --apply --plan F     # board lock, undo file first, write by row id
  scripts/apply_call_errors.py --undo FILE

--root DIR: the checkout holding board.db and data/ (dry run only). --offline: no county reads.
"""
from __future__ import annotations

import argparse
import copy
import json
import re
import sqlite3
import sys
import time
import urllib.parse
import urllib.request
from collections import Counter
from datetime import date, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "scripts")]

from foreclosure_scraper import board_db, tax_binding, validation  # noqa: E402
from foreclosure_scraper import enrichment_sc_phone as gate  # noqa: E402
from foreclosure_scraper.distress_score import life_estate_only  # noqa: E402
from foreclosure_scraper.enrichment_equity import enrich_equity  # noqa: E402
from foreclosure_scraper.enrichment_tax_owed import (VERIFIED_SOURCE, heir_balance_label,  # noqa: E402
                                                     tax_year_status)
from foreclosure_scraper.models import Listing  # noqa: E402
from foreclosure_scraper.scrapers.counties_nc.nc_heir_estate_parcels import _heir_names  # noqa: E402
from foreclosure_scraper.verification.core import records_of  # noqa: E402
from foreclosure_scraper.verification.verifiers.tax_lien_buncombe import pin_of  # noqa: E402

PARTS = ("value", "tax", "road", "phone", "heir_names", "sale_date")
VALUE_TOLERANCE = 0.05
PAGE_HOST = "tax.buncombenc.gov"
TAX_KEYS = ("tax_owed", "tax_aging_surfaced", "tax_aging_high", "tax_big_old", "tax_not_yet_late",
            "tax_county_check", "amount_owed")
#: raw keys the phone gate and its decedent test read
PHONE_KEYS = ("owner_phone", "sc_voter_xref", "owner_mailing", "heir_estate", "life_events",
              "obituary", "obituary_match", "death_status", "heir_research", "probate", "estate",
              "also_seen_in", "sc_probate_net", "resolved_from_name", "lis_pendens_resolution")
SALE_DATE_TYPE = "estate_lead"     # only an estate_lead row's sale_date can be the deed date
PREFILTER = ("heir_estate", "ncsbe_voter", "sc_voter_xref", "99999", "sc_heir_estate", PAGE_HOST,
             '"HOT"')


def _ro(root: Path):
    return sqlite3.connect(f"file:{root / 'board.db'}?mode=ro", uri=True, timeout=60)


def _digits(s) -> str:
    return re.sub(r"\D", "", str(s or ""))


def differs(board, county) -> bool:
    return bool(board and county) and abs(float(board) - float(county)) / float(county) > VALUE_TOLERANCE


def page_value(row: dict) -> dict | None:
    """The value the county's own tax page showed for THIS row's parcel, from a check on the row."""
    for rec in records_of(row.get("raw") or {}):
        ev = rec.get("evidence") or {}
        url = str(ev.get("url") or "")
        if rec.get("signal") != "tax_lien" or PAGE_HOST not in url or ev.get("followed_from_pin"):
            continue
        pin = url.rsplit("/", 1)[-1].upper()
        if not (ev.get("value_county") and pin == pin_of(row)):
            continue
        return {"value": float(ev["value_county"]), "url": url, "checked_at": rec.get("checked_at")}
    return None


def equity_after(row: dict) -> dict | None:
    """raw['equity'] recomputed for one row (None: leave the stored block)."""
    try:
        li = Listing.model_validate(copy.deepcopy(row))
        enrich_equity([li])
    except Exception:  # noqa: BLE001
        return None
    return li.raw.get("equity")


def bill_real_value(html_text: str) -> float | None:
    """"Real Value" under Assessed Values on a Buncombe bill page (before exemption/deferment)."""
    text = re.sub(r"<[^>]+>", " ", html_text)
    m = re.search(r"Real Value:\s*\$([\d,]+(?:\.\d+)?)", text)
    return float(m.group(1).replace(",", "")) if m else None


def fix_value(row: dict, county: dict | None, today: date) -> str | None:
    """county = {"value", "url", "checked_at", "kind": "bill" (the bill's Real Value) | "layer"
    (a county figure nothing confirms)}. Changes `row` in place."""
    mv = row.get("market_value")
    if not county or not differs(mv, county["value"]):
        return None
    note = {"county_value": county["value"], "source_url": county.get("url"),
            "checked_at": county.get("checked_at") or today.isoformat()}
    if county["kind"] == "bill":
        row["market_value"] = county["value"]
        row["raw"]["value_check"] = {**note, "status": "county_page", "board_value_was": mv}
        eq = equity_after(row)
        if eq is not None:
            row["raw"]["equity"] = eq
        return "value: county bill's Real Value written"
    row["raw"]["value_check"] = {**note, "status": "unverified", "board_value": mv}
    return "value: marked unverified (county figure differs)"


def fix_tax(row: dict, today: date) -> str | None:
    raw = row["raw"]
    if not isinstance(raw.get("heir_estate"), dict):
        return None
    before = copy.deepcopy({k: raw.get(k) for k in TAX_KEYS})
    try:
        li = Listing.model_validate(copy.deepcopy(row))
    except Exception:  # noqa: BLE001
        return None
    tax_binding.restore_verified_tax([li])
    for k in TAX_KEYS:
        if li.raw.get(k) is None:
            raw.pop(k, None)
        else:
            raw[k] = json.loads(json.dumps(li.raw[k], default=str))
    to = raw.get("tax_owed")
    if isinstance(to, dict) and to.get("basis") != VERIFIED_SOURCE:
        st = tax_year_status(raw, row.get("state"), row.get("county"), today)
        raw["tax_owed"] = {**to, **heir_balance_label(raw, st)}
    after = {k: raw.get(k) for k in TAX_KEYS}
    if after == before:
        return None
    to = raw.get("tax_owed")
    if not isinstance(to, dict):
        return "tax: balance removed (county shows nothing past due)"
    return ("tax: county total and years written" if to.get("basis") == VERIFIED_SOURCE
            else "tax: labelled one bill, not verified")


def fix_road(row: dict) -> str | None:
    got = validation.sentinel_road(row.get("street_address"))
    if not got:
        return None
    row["street_address"] = None
    row["raw"]["situs_road_only"] = validation.road_only_note(*got)
    return "road: placeholder house number removed"


def fix_heir_names(row: dict) -> str | None:
    he = row["raw"].get("heir_estate")
    if not isinstance(he, dict) or not he.get("heir_names"):
        return None
    fields = [he["owner_of_record"]] if he.get("owner_of_record") else \
        [h.get("raw") for h in he["heir_names"] if isinstance(h, dict)]
    new = _heir_names([str(f) for f in fields if f])
    if not new or new == he["heir_names"]:
        return None
    row["raw"]["heir_estate"] = {**he, "heir_names": new}
    return "heir_names: re-parsed"


def fix_sale_date(row: dict, deed_dates: dict) -> str | None:
    sale = str(row.get("sale_date") or "")[:10]
    if not sale or row.get("state") != "SC" or row.get("listing_type") != SALE_DATE_TYPE:
        return None
    deed = deed_dates.get((row.get("county"), str(row.get("parcel_id") or "").strip()))
    if deed != sale:
        return None
    row["sale_date"] = None
    he = row["raw"].get("heir_estate")
    if isinstance(he, dict):
        row["raw"]["heir_estate"] = {**he, "last_deed_date": sale}
    return "sale_date: deed date cleared"


def deed_dates_from_cache(root: Path) -> dict:
    """(county, parcel id) -> ISO deed date, for every id variant in the SC parcel caches."""
    from foreclosure_scraper import parcel_cache
    from foreclosure_scraper.scrapers.counties_sc import sc_heir_estate_parcel_cache as sc
    parcel_cache.CACHE_DIR = root / "data" / "parcel_cache"
    out = {}
    for county in sc._candidate_counties():
        try:
            con = sqlite3.connect(f"file:{parcel_cache._db_path(county, 'SC')}?mode=ro", uri=True)
            rows = con.execute("select id, sale_date from parcels where sale_date is not null").fetchall()
            con.close()
        except sqlite3.Error:
            continue
        for pid, sd in rows:
            d = sc._parse_iso_date(sd)
            if pid and d:
                out[(county, str(pid).strip())] = d.date().isoformat()
    return out


# --- county reads (HOT rows only; free public pages, gently paced, a refusal rests) ---------------

def county_reads(hot: list[dict], saved: Path, seed: Path) -> dict:
    """{row id: {"value", "url", "kind", "checked_at"}} for HOT NC rows: Buncombe from the county
    tax page's newest bill, the rest from NC OneMap. Answers are kept in `saved`."""
    import warm_accuracy_audit as W
    from foreclosure_scraper.verification.verifiers import tax_lien_buncombe as bunc
    out = json.loads(saved.read_text()) if saved.exists() else {}
    seeded = json.loads(seed.read_text()) if seed.exists() else {}
    refused: set[str] = set()
    last = [0.0]

    def get(url: str, host: str) -> str | None:
        if host in refused:
            return None
        time.sleep(max(0.0, 4.0 - (time.time() - last[0])))
        last[0] = time.time()
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (records check)"})
            return urllib.request.urlopen(req, timeout=40).read().decode("utf-8", "replace")
        except Exception:  # noqa: BLE001 - refused or down: this host rests for the run
            refused.add(host)
            return None

    for r in hot:
        key, county = str(r["id"]), re.sub(r"\s+County$", "", r.get("county") or "")
        if key in out or r.get("state") != "NC" or not r.get("parcel_id") or not r.get("market_value"):
            continue
        if county == "Buncombe":
            pin = pin_of(r)
            if not pin:
                continue
            url = bunc.PARCEL_URL.format(pin=pin)
            text = get(url, PAGE_HOST)
            bills = bunc.parse_parcel_page(text).get("bills") if text else None
            bill_url = bunc.BILL_URL.format(bill=bills[0]["bill"]) if bills else None
            page = get(bill_url, PAGE_HOST) if bill_url else None
            val = bill_real_value(page) if page else None
            if val:
                out[key] = {"value": val, "url": bill_url, "kind": "bill",
                            "checked_at": date.today().isoformat()}
            continue
        attrs = (((seeded.get(key) or {}).get("live") or {}).get("attrs"))
        for v in ([] if attrs else W.pid_variants(r["parcel_id"])):
            q = dict(where=f"cntyname='{county}' AND parno='{v}'", returnGeometry="false", f="json",
                     outFields="parno,parval")
            text = get(W.ONEMAP + "?" + urllib.parse.urlencode(q), "onemap")
            feats = json.loads(text).get("features") if text else None
            if feats:
                attrs = feats[0]["attributes"]
                break
        if attrs and attrs.get("parval"):
            out[key] = {"value": float(attrs["parval"]), "url": W.ONEMAP, "kind": "layer",
                        "checked_at": date.today().isoformat()}
    saved.parent.mkdir(parents=True, exist_ok=True)
    saved.write_text(json.dumps(out))
    if refused:
        print(f"county hosts that refused or failed (not retried): {sorted(refused)}")
    return out


# --- plan ----------------------------------------------------------------------------------------

def entry(lid: int, key: str, old: dict, new: dict, why: list[str]) -> dict | None:
    """The difference between two row documents, as {"set", "raw"} with the old values."""
    top = {k: new.get(k) for k in ("market_value", "street_address", "sale_date")
           if new.get(k) != old.get(k)}
    oraw, nraw = old.get("raw") or {}, new.get("raw") or {}
    raw = {k: nraw.get(k) for k in set(oraw) | set(nraw) if oraw.get(k) != nraw.get(k)}
    if not top and not raw:
        return None
    try:
        new_key = Listing.model_validate(copy.deepcopy(new)).dedupe_key()
    except Exception:  # noqa: BLE001
        new_key = key
    return {"id": lid, "key": key, "new_key": new_key if "street_address" in top else key,
            "why": why, "set": top, "raw": raw, "old_set": {k: old.get(k) for k in top},
            "old_raw": {k: oraw.get(k) for k in raw}}


def build(root: Path, today: date, parts, voter_index, county_values=None, deed_dates=None):
    con = _ro(root)
    q = "select id,dedupe_key,doc from listings where " + " or ".join("instr(doc,?)>0" for _ in PREFILTER)
    counts: Counter = Counter()
    pending, phones, hot = {}, [], []
    for lid, doc in con.execute("select id,doc from listings where instr(doc,'\"HOT\"')>0"):
        d = json.loads(doc)
        if ((d.get("raw") or {}).get("distress_stack") or {}).get("tier") == "HOT":
            hot.append({"id": lid, "state": d.get("state"), "county": d.get("county"),
                        "parcel_id": d.get("parcel_id"), "market_value": d.get("market_value")})
    got = county_values(hot) if "value" in parts and county_values is not None else {}
    if "value" in parts and county_values is not None:
        counts["value: HOT row with no county value to compare"] = sum(str(r["id"]) not in got for r in hot)
    for lid, key, doc in con.execute(q, PREFILTER):
        old = json.loads(doc)
        if not isinstance(old.get("raw"), dict):
            continue
        new = copy.deepcopy(old)
        why = []
        if "value" in parts:
            c, pv = got.get(str(lid)), page_value(new)
            if c is None and pv:
                c = {**pv, "kind": "layer"}       # a page figure alone is net of exemptions
            why.append(fix_value(new, c, today))
        if "tax" in parts:
            why.append(fix_tax(new, today))
        if "road" in parts:
            why.append(fix_road(new))
        if "heir_names" in parts:
            why.append(fix_heir_names(new))
        if "sale_date" in parts:
            why.append(fix_sale_date(new, deed_dates or {}))
        try:
            if life_estate_only(Listing.model_validate(copy.deepcopy(old))):
                counts["scorer only: life-estate wording is no death (next re-score)"] += 1
        except Exception:  # noqa: BLE001
            counts["rows the model could not read"] += 1
        op, sx = new["raw"].get("owner_phone"), new["raw"].get("sc_voter_xref")
        voter = isinstance(sx, dict) or (isinstance(op, dict) and str(op.get("source") or "")
                                         in (gate.DIRECT_SOURCES | gate.XREF_SOURCES))
        why = [w for w in why if w]
        if "phone" in parts and voter:
            try:
                slim = dict(new, raw={k: copy.deepcopy(new["raw"][k]) for k in PHONE_KEYS if k in new["raw"]})
                phones.append((lid, Listing.model_validate(slim)))
                pending[lid] = (key, old, new, why)
            except Exception:  # noqa: BLE001
                counts["phone rows the model could not read"] += 1
                pending[lid] = (key, old, new, why)
        elif why:
            pending[lid] = (key, old, new, why)

    if phones:
        res = gate.flag_unverified_xref_phones([li for _, li in phones], apply=True, index=voter_index)
        for k, v in sorted(res["reasons"].items()):
            counts[f"phone verdict | {k}"] = v
        for lid, li in phones:
            key, old, new, why = pending[lid]
            changed = False
            for k in ("owner_phone", "sc_voter_xref"):
                if k in li.raw and li.raw[k] != new["raw"].get(k):
                    new["raw"][k] = li.raw[k]
                    changed = True
            if changed:
                why.append("phone: blocked, not the owner's by name and street"
                           if (li.raw.get("owner_phone") or {}).get("do_not_dial")
                           else "phone: verdict stamped")

    plan = []
    for lid, (key, old, new, why) in sorted(pending.items()):
        e = entry(lid, key, old, new, why)
        if e:
            plan.append(e)
            counts.update(why)
    counts["HOT rows on the board"] = len(hot)
    return plan, counts


# --- write ---------------------------------------------------------------------------------------

def unchanged_since_plan(con, entries: list[dict], field_set: str, field_raw: str, key: str) -> list[dict]:
    """Entries whose row still carries the planned key AND the values the plan read."""
    out, skipped = [], 0
    for e in entries:
        r = con.execute("select dedupe_key,doc from listings where id=?", (e["id"],)).fetchone()
        if r and r[0] == e[key]:
            row = json.loads(r[1])
            raw = row.get("raw") or {}
            if all(row.get(k) == v for k, v in e[field_set].items()) \
                    and all(raw.get(k) == v for k, v in e[field_raw].items()):
                out.append(e)
                continue
        skipped += 1
    if skipped:
        print(f"{skipped:,} plan rows skipped: the row changed since the plan (run the dry run again)")
    return out


def write(entries: list[dict], *, undo: bool, docs: Path, note: str) -> None:
    from foreclosure_scraper.web_artifact import patch_rows_by_id, rekey_rows_by_id
    sfield, rfield, kfield = ("old_set", "old_raw", "new_key") if undo else ("set", "raw", "key")
    rekey, patch = {}, {}
    for e in entries:
        raw = {k: board_db.DELETE_RAW_FIELD if v is None else v for k, v in e[rfield].items()}
        top = dict(e[sfield])
        street = "street_address" in top
        if street:
            rekey[e["id"]] = {"_expect_key": e[kfield], "street_address": top.pop("street_address"),
                              "raw": raw}
            raw = {}
        if top or raw:
            after = (e["key"] if undo else e["new_key"]) if street else e[kfield]
            patch[e["id"]] = {"_expect_key": after, **top, **({"raw": raw} if raw else {})}
    if rekey:
        print(rekey_rows_by_id(rekey, {"notes": note}, str(docs), allow_same_key=True))
    if patch:
        print(patch_rows_by_id(patch, {"notes": note}, str(docs)))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--plan", metavar="FILE")
    ap.add_argument("--undo", metavar="FILE")
    ap.add_argument("--root", default=str(ROOT))
    ap.add_argument("--out", metavar="DIR", help="where the dry run writes (default ROOT/data)")
    ap.add_argument("--parts", default=",".join(PARTS))
    ap.add_argument("--offline", action="store_true", help="no county reads")
    ap.add_argument("--today", help="YYYY-MM-DD (default today)")
    a = ap.parse_args()
    root = Path(a.root)
    if (a.apply or a.undo) and root != ROOT:
        ap.error("--root is for a dry run only")
    if a.apply or a.undo:
        if a.apply and not a.plan:
            ap.error("--apply needs --plan FILE (written by the dry run)")
        from foreclosure_scraper.web_artifact import board_lock
        with board_lock(str(ROOT), owner="call_errors", wait=2400, poll=10):
            entries = [json.loads(x) for x in open(a.undo or a.plan)]
            con = _ro(ROOT)
            if a.undo:
                write(unchanged_since_plan(con, entries, "set", "raw", "new_key"), undo=True,
                      docs=ROOT / "docs", note="call_errors undo")
                return 0
            entries = unchanged_since_plan(con, entries, "old_set", "old_raw", "key")
            (ROOT / "data" / "undo").mkdir(parents=True, exist_ok=True)
            path = ROOT / "data" / "undo" / f"call_errors_{datetime.now():%Y%m%dT%H%M%S}.jsonl"
            with open(path, "x") as u:
                u.writelines(json.dumps(e) + "\n" for e in entries)
            print(f"undo file: {path}")
            write(entries, undo=False, docs=ROOT / "docs", note="call_errors")
        return 0

    today = date.fromisoformat(a.today) if a.today else date.today()
    parts = tuple(p for p in a.parts.split(",") if p in PARTS)
    out = Path(a.out) if a.out else root / "data"
    out.mkdir(parents=True, exist_ok=True)
    index = None
    if "phone" in parts:
        vdir = root / "data" / "ncvoter"
        if not list(vdir.glob("ncvoter*.txt")):
            ap.error(f"no voter files in {vdir}: the phone part would block everything")
        index = gate.VoterIdentityIndex(vdir)
    deed = deed_dates_from_cache(root) if "sale_date" in parts else {}
    reads = None if a.offline else (lambda hot: county_reads(
        hot, out / "call_errors_county_values.json", root / "data" / "error_rates" / "live.json"))
    plan, counts = build(root, today, parts, index, reads, deed)
    for k, v in sorted(counts.items()):
        print(f"{v:>8,}  {k}")
    path = out / f"call_errors_plan_{today}.jsonl"
    path.write_text("".join(json.dumps(e) + "\n" for e in plan))
    print(f"{len(plan):,} rows in the plan: {path}")
    print("dry run: board not written")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
