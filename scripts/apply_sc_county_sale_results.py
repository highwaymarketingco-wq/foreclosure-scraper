#!/usr/bin/env python3
"""raw.sc_county_sale from county-published SC tax-sale lists (sc_county_sale_results), matched to
board rows by county and parcel. Writes that one internal block; no tier, stage or identity field.
Dry run by default; --apply takes the board lock, writes an undo file, then patches by row id.

  scripts/apply_sc_county_sale_results.py [--files DIR]           # dry run
  scripts/apply_sc_county_sale_results.py --files DIR --apply
  scripts/apply_sc_county_sale_results.py --undo data/undo/FILE.jsonl --apply

After --apply: stamp_sc_tax_stage.py writes the stages, then sc_tax_sale_sold_dry_run.py and
apply_sc_tax_sale_sold.py move the sold labels.

--files DIR keeps the downloaded lists and reuses them. A page that answers anything but 200 is
reported and left alone.
"""
from __future__ import annotations

import argparse
import io
import json
import re
import sqlite3
import sys
import tempfile
import time
from collections import Counter
from datetime import date, datetime, timezone
from pathlib import Path

import httpx
import pdfplumber

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))

from foreclosure_scraper import sc_county_sale_results as R  # noqa: E402
from foreclosure_scraper import sc_tax_stage as S  # noqa: E402

PICKENS = "https://www.co.pickens.sc.us/"
PICKENS_FILES = {
    2024: PICKENS + "2024%20Tax%20Sale%20Results%20for%20Web.pdf",
    2025: PICKENS + "TAX%20SALE%20RESULTS%20FOR%20WEBSITE.pdf",
    2026: PICKENS + "document_center/Departments/Delinquent%20Tax/2026%20TAX%20SALE%20RESULTS%20FOR%20WEBSITE.pdf",
}
GT = "https://www.gtcountysc.gov/DocumentCenter/View/"
GT_SOLD = {"gt_sold_2024.pdf": GT + "3882", "gt_sold_2025.pdf": GT + "3796"}
GT_PRESALE = ("gt_list_2026.pdf", GT + "4278", date(2026, 12, 7))  # date: county Tax Sale page
GT_FLC = ("gt_flc.pdf", GT + "3019")
BFT_ATTACHMENTS = ("https://treasurerhelp.zendesk.com/api/v2/help_center/en-us/articles/"
                   "4409086136205/attachments.json")
#: county Treasurer help center: 2025 redeemable until 2026-10-07 (sale day not printed);
#: 2026 sale Monday 2026-10-05, redeem by 2027-10-06
BFT_YEARS = {2025: (None, date(2026, 10, 7)), 2026: (date(2026, 10, 5), date(2027, 10, 6))}


BAM = "https://www.bambergcounty.sc.gov/sites/default/files/uploads/"
LEX = ("https://lex-co.sc.gov/sites/lexco/files/Documents/Lexington%20County/Departments/"
       "Treasurer/Delinquent/October%2029th/")
WMS = "https://williamsburgcounty.sc.gov/DocumentCenter/View/"
FLR = "https://www.marionsc.org/"
#: 2026 pre-sale lists: county -> (sale date the county prints, how to read, [(file, url)]).
#: Lexington's mobile-home list is left out: its number is the land the home stands on, which
#: is not itself on sale. Greenville's sale ran 19-20 October; the first day is stored.
LISTS = {
    "Bamberg": (date(2026, 11, 9), "pdf", [("bamberg.pdf", BAM + "2026-tax-sale-list.pdf")]),
    "Colleton": (date(2026, 12, 11), "pdf", [("colleton.pdf",
        "https://www.colletoncounty.org/sites/default/files/uploads/del_tax/taxsale-2026-11-20.pdf")]),
    "Greenville": (date(2026, 10, 19), "greenville", [("greenville.html",
        "https://www.greenvillecounty.org/appsAS400/Taxsale/")]),
    "Lexington": (date(2026, 11, 2), "pdf", [("lex_re.pdf", LEX + "REAL%20ESTATE%202026%20AD%20%233.pdf")]),
    "Marion": (date(2026, 11, 2), "txt", [("marion_re.txt", FLR + "real%20adv%20(1).txt"),
                                          ("marion_mh.txt", FLR + "mh%20adv%20(3).txt")]),
    "Orangeburg": (date(2026, 12, 14), "tms_sheet", [
        ("orange_re.xlsx", "https://www.orangeburgcounty.org/DocumentCenter/View/3734"),
        ("orange_mh.xlsx", "https://www.orangeburgcounty.org/DocumentCenter/View/3735")]),
    "Saluda": (date(2026, 12, 8), "pdf", [("saluda.pdf",
        "https://saludacounty.sc.gov/sites/saludacounty/files/Documents/2026.12.8-%20TS%20Final%20List.pdf")]),
    "Williamsburg": (date(2026, 11, 17), "pdf", [
        ("wms_re.pdf", WMS + "2422/2025-Tax-Sale-Real-Advertisement"),
        ("wms_mh.pdf", WMS + "2419/2025-Tax-Sale-Mobile-Homes-Advertisement")]),
}
#: Why an undated sale row has no date, by county (no list was read for these).
NO_LIST = {
    "Spartanburg": "county site answered 403", "York": "county site answered 403",
    "Berkeley": "county site answered 403", "Kershaw": "county sale list answered 403",
}


#: {county: {suffixed number: name words}}, filled while the lists are read (never stored).
NAMES: dict[str, dict[str, set]] = {}


def list_records(files: Path) -> dict[str, dict[str, list[dict]]]:
    out = {}
    for county, (sale, kind, sources) in LISTS.items():
        got: list = []
        for name, url in sources:
            data = fetch(files, name, url)
            if data is None:
                continue
            if kind == "greenville":
                part = R.parse_greenville(data.decode("utf-8", "ignore"), sale, url)
            elif kind == "tms_sheet":
                part = R.parse_tms_column(R.xlsx_grid(data), sale, url)
            else:
                text = pdf_text(data) if kind == "pdf" else data.decode("latin-1")
                part = R.parse_list(text, county, sale, url)
                if county in R.SHORT_KEY:
                    for k, words in R.suffixed_names(text, county).items():
                        NAMES.setdefault(county, {}).setdefault(k, set()).update(words)
            print(f"read {name}: {len(part)} parcel entries")
            got += part
        out[county] = R.merge(got, R.SHORT_KEY.get(county, 10))
    return out


def fetch(files: Path, name: str, url: str) -> bytes | None:
    path = files / name
    if path.exists():
        return path.read_bytes()
    time.sleep(4)
    try:
        r = httpx.get(url, follow_redirects=True, timeout=90,
                      headers={"User-Agent": "Mozilla/5.0 (public records reader)"})
    except httpx.HTTPError as exc:
        print(f"NOT READ {name}: {type(exc).__name__}")
        return None
    if r.status_code != 200:
        print(f"NOT READ {name}: HTTP {r.status_code}")
        return None
    path.write_bytes(r.content)
    return r.content


def pdf_text(data: bytes) -> str:
    with pdfplumber.open(io.BytesIO(data)) as pdf:
        return "\n".join(p.extract_text() or "" for p in pdf.pages)


def county_records(files: Path) -> dict[str, dict[str, list[dict]]]:
    pickens, gt, bft = [], [], []

    def take(into, name, url, parse):
        data = fetch(files, name, url)
        if data is None:
            return
        got = parse(data)
        print(f"read {name}: {len(got)} parcel entries")
        into += got

    for year, url in PICKENS_FILES.items():
        take(pickens, f"pickens_{year}.pdf", url, lambda d: R.parse_pickens(pdf_text(d), year, url))
    for name, url in GT_SOLD.items():
        take(gt, name, url, lambda d: R.parse_georgetown_sold(pdf_text(d), url))
    name, url, sale = GT_PRESALE
    take(gt, name, url, lambda d: R.parse_georgetown_presale(pdf_text(d), sale, url))
    take(gt, GT_FLC[0], GT_FLC[1], lambda d: R.parse_georgetown_flc(pdf_text(d), GT_FLC[1]))
    listing = fetch(files, "beaufort_attachments.json", BFT_ATTACHMENTS)
    for a in json.loads(listing)["article_attachments"] if listing else []:
        m = re.match(r"(20\d\d) Tax Sale Redemption List\.xlsx$", a["file_name"])
        if not m or int(m.group(1)) not in BFT_YEARS:
            continue
        year, url = int(m.group(1)), a["content_url"]
        sale, by = BFT_YEARS[year]
        take(bft, f"beaufort_{year}.xlsx", url,
             lambda d: R.parse_beaufort(R.xlsx_rows(d), year, url, sale_date=sale, redeem_by=by))
    return {"Pickens": R.merge(pickens), "Georgetown": R.merge(gt), "Beaufort": R.merge(bft),
            **list_records(files)}


def county_name(v) -> str:
    return str(v or "").replace(" County", "").strip().title()


def plan(conn, records: dict, today: date):
    """(patches, undo, counts, matched parcels by county) for SC rows.

    A row a county list names gets raw.sc_county_sale and, when it is a tax row, the stage that
    follows from it. An undated sale row no list names is marked 'no published date'. The row's
    own sale_date field is never written: a past date there demotes the lead, and a parcel on a
    list is often paid and taken off before the sale."""
    patches, undo, n, matched = {}, [], Counter(), {c: set() for c in records}
    q = "select id, dedupe_key, county, parcel_id, source, doc from listings where state='SC'"
    for rid, key, county, pid, source, doc in conn.execute(q):
        county = county_name(county)
        entries = records.get(county, {}).get(R.parcel_key(pid))
        row = json.loads(doc)
        raw = row.get("raw") if isinstance(row.get("raw"), dict) else {}
        old = raw.get(R.RAW_KEY)
        need = NAMES.get(county, {}).get(R.parcel_key(pid))
        if entries and need is not None and not need & R.name_words(
                row.get("owner_name") or row.get("defendant")):
            n[f"{county}: suffixed number, owner differs (not taken)"] += 1
            entries = None
        if entries:
            matched[county].add(R.parcel_key(pid))
            n[f"{county}: rows matched"] += 1
            n[f"{county}: newest entry {entries[-1]['outcome']}"] += 1
            new = R.block(entries, today)
            if isinstance(old, dict) and old.get("sales") == new["sales"]:
                n[f"{county}: unchanged"] += 1
                continue
        else:
            if row.get("listing_type") != "tax_sale" or row.get("sale_date") or R.entries_of(raw):
                continue
            listed = LISTS.get(county)
            why = (NO_LIST.get(county) or
                   ("not on the county's current sale list" if listed else "no county list read"))
            new = R.no_date_block(today, why, listed[0] if listed else None)
            if isinstance(old, dict) and old.get("why") == why:
                continue
            n[f"no published date: {why}"] += 1
        change = {R.RAW_KEY: new}
        before = {R.RAW_KEY: old}
        if row.get("listing_type") in S.TAX_TYPES:
            row.setdefault("county", county)
            row.setdefault("source", source)
            stored = raw.get("sc_tax_stage")
            if entries:
                n[f"{county}: tax rows"] += 1
                n[f"{county}: tax rows with a sale date"] += bool(entries[-1].get("sale_date"))
                after, _why = S.stage_block({**row, "raw": {**raw, R.RAW_KEY: new}}, today)
                was = stored.get("stage") if isinstance(stored, dict) else None
                n[f"{county}: stage {was or 'none'} -> {(after or {}).get('stage') or 'none'}"] += 1
                if after and not S.same_stage(stored, after):
                    change["sc_tax_stage"], before["sc_tax_stage"] = after, stored
        patches[rid] = {"raw": change, "_expect_key": key}
        undo.append({"id": rid, "key": key, "old": before})
    return patches, undo, n, matched


def write(patches: dict, undo: list | None) -> None:
    from foreclosure_scraper.web_artifact import board_lock, patch_rows_by_id
    with board_lock(REPO, owner="apply_sc_county_sale_results", wait=3600, poll=10, exclusive=True):
        if undo is not None:
            stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
            out = REPO / "data" / "undo" / f"sc_county_sale_{stamp}.jsonl"
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text("".join(json.dumps(u) + "\n" for u in undo))
            print("undo file:", out)
        print(patch_rows_by_id(patches, {}, REPO / "docs"))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--db", default=str(REPO / "board.db"))
    ap.add_argument("--files", type=Path)
    ap.add_argument("--today", type=date.fromisoformat, default=date.today())
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--undo", type=Path)
    a = ap.parse_args()
    if a.undo:
        from foreclosure_scraper.board_db import DELETE_RAW_FIELD
        patches = {u["id"]: {"raw": {k: v or DELETE_RAW_FIELD for k, v in u["old"].items()},
                             "_expect_key": u["key"]}
                   for u in map(json.loads, a.undo.read_text().splitlines())}
        print("rows to restore:", len(patches))
        if a.apply:
            write(patches, None)
        return 0
    files = a.files or Path(tempfile.mkdtemp(prefix="sc_sale_lists_"))
    files.mkdir(parents=True, exist_ok=True)
    records = county_records(files)
    conn = sqlite3.connect(f"file:{a.db}?mode=ro", uri=True)
    patches, undo, n, matched = plan(conn, records, a.today)
    conn.close()
    for c, parcels in records.items():
        print(f"{c}: parcels on county lists {len(parcels)}, on the board {len(matched[c])}")
    for k in sorted(n):
        print(f"  {k}: {n[k]}")
    print("rows to write:", len(patches))
    if not a.apply:
        print("DRY RUN: nothing written")
        return 0
    write(patches, undo)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
