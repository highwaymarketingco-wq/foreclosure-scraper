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
    return {"Pickens": R.merge(pickens), "Georgetown": R.merge(gt), "Beaufort": R.merge(bft)}


def county_name(v) -> str:
    return str(v or "").replace(" County", "").strip().title()


def plan(conn, records: dict, today: date):
    """(patches, undo, counts, matched parcels by county) for SC rows a county list names."""
    patches, undo, n, matched = {}, [], Counter(), {c: set() for c in records}
    q = "select id, dedupe_key, county, parcel_id, source, doc from listings where state='SC'"
    for rid, key, county, pid, source, doc in conn.execute(q):
        county = county_name(county)
        entries = records.get(county, {}).get(R.parcel_key(pid))
        if not entries:
            continue
        matched[county].add(R.parcel_key(pid))
        row = json.loads(doc)
        raw = row.get("raw") if isinstance(row.get("raw"), dict) else {}
        old, new = raw.get(R.RAW_KEY), R.block(entries, today)
        n[f"{county}: rows matched"] += 1
        n[f"{county}: newest entry {entries[-1]['outcome']}"] += 1
        if isinstance(old, dict) and old.get("sales") == new["sales"]:
            n[f"{county}: unchanged"] += 1
            continue
        patches[rid] = {"raw": {R.RAW_KEY: new}, "_expect_key": key}
        undo.append({"id": rid, "key": key, "old": old})
        if row.get("listing_type") in S.TAX_TYPES:
            n[f"{county}: tax rows"] += 1
            n[f"{county}: tax rows with a sale date"] += bool(entries[-1].get("sale_date"))
            row.setdefault("county", county)
            row.setdefault("source", source)
            blk, _why = S.stage_block(row, today)
            after, why = S.stage_block({**row, "raw": {**raw, R.RAW_KEY: new}}, today)
            before = (raw.get("sc_tax_stage") or {}).get("stage") if isinstance(raw.get("sc_tax_stage"), dict) else None
            n[f"{county}: stage {before or 'none'} -> {(after or {}).get('stage') or 'none'}"] += 1
    return patches, undo, n, matched


def write(patches: dict, undo: list | None) -> None:
    from foreclosure_scraper.web_artifact import board_lock, patch_rows_by_id
    with board_lock(REPO, owner="apply_sc_county_sale_results", wait=3600, poll=10):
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
        patches = {u["id"]: {"raw": {R.RAW_KEY: u["old"] or DELETE_RAW_FIELD}, "_expect_key": u["key"]}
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
