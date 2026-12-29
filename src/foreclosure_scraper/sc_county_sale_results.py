"""SC tax-sale dates and results from county-published lists (item R8). Pure parsers: no I/O.

Sources (docs/handoff/sc_county_sale_readers.md, fetched by
scripts/apply_sc_county_sale_results.py):

  Pickens     "Tax Sale Results" PDFs 2024-2026 (parcel; PBO = taken off, BF = bid off to the
              Forfeited Land Commission; FORFEIT or a "$ -" price = not sold; the sale date is in
              the header when the county prints it)
  Georgetown  "Properties Sold at Tax Sale" PDFs 2024, 2025; the 2026 pre-sale list; the FLC list
  Beaufort    Treasurer redemption lists 2025 and 2026 (xlsx: redemption date / status per PIN)

York and Spartanburg county sites refused (HTTP 403) on 2026-12-29 and are left alone; Sumter's
page states the sale date but links no parcel list. Their per-bill "sold" status already reaches
the board through the tax verifiers.

One entry per parcel per sale: {outcome, sale_year, sale_date?, redeem_by?, redeemed_on?,
redemptions_reported?, url}. outcome: sold | flc | redeemed | void | pulled | not_sold | listed.
redemptions_reported is set only for a list that says whether a sold parcel was redeemed
(Beaufort); without it a sold or flc entry never supports "redemption over". A date the county does not print is
left out, never derived. No owner names are read into an entry.
"""
from __future__ import annotations

import io
import re
import zipfile
from datetime import date, datetime, timedelta
from typing import Iterable, Optional
from xml.etree import ElementTree as ET

RAW_KEY = "sc_county_sale"
RESULT_OUTCOMES = ("sold", "flc", "redeemed", "void")

_PICKENS_PARCEL = re.compile(r"\b\d{4}-\d{2}-\d{2}-\d{4}\b")
_PICKENS_FORFEIT = re.compile(r"\bFORF(?:EI|IE)T", re.I)
_PICKENS_NO_PRICE = re.compile(r"[^$]*\$\s*-")           # the first money column is "$ -"
_PICKENS_SALE = re.compile(r"\b(\d{1,2})-(\d{1,2})-(20\d\d)\s+TAX SALE", re.I)
_GT_TMS = re.compile(r"(?<![\w-])\d{2}-\d{4}[A-Z]?-\d{3}-?\d{2}-?\d{2}(?:\.\d{3})?(?![\w-])")
_GT_SOLD_HDR = re.compile(r"SOLD AT TAX SALE\s+(\d{1,2})/(\d{1,2})/(20\d\d)", re.I)
_GT_FLC_ROW = re.compile(r"(\d{1,2}/\d{1,2}/20\d\d)\s+\$[\d,]+\.\d\d")


def parcel_key(v) -> str:
    return re.sub(r"[^0-9A-Z]", "", str(v or "").upper())


def entry(outcome: str, sale_year: int, url: str, **dates) -> dict:
    out = {"outcome": outcome, "sale_year": sale_year, "url": url}
    out.update({k: v.isoformat() for k, v in dates.items() if v})
    return out


def parse_pickens(text: str, year: int, url: str) -> list[tuple[str, dict]]:
    m = _PICKENS_SALE.search(text or "")
    sale = date(int(m.group(3)), int(m.group(1)), int(m.group(2))) if m else None
    if sale and sale.year != year:
        raise ValueError(f"Pickens {year} results PDF is headed {sale.isoformat()}")
    out = []
    for line in (text or "").splitlines():
        p = _PICKENS_PARCEL.search(line)
        if not p:
            continue
        head = line[: p.start()].split()
        code = head[0].upper() if head else ""
        tail = line[p.end():]
        if code in ("PBO", "PB0"):
            outcome = "pulled"
        elif code == "BF":
            outcome = "flc"
        elif _PICKENS_FORFEIT.search(tail) or _PICKENS_NO_PRICE.match(tail):
            outcome = "not_sold"
        else:
            outcome = "sold"
        out.append((parcel_key(p.group(0)),
                    entry(outcome, year, url, sale_date=sale if outcome != "pulled" else None)))
    return out


def parse_georgetown_sold(text: str, url: str) -> list[tuple[str, dict]]:
    m = _GT_SOLD_HDR.search(text or "")
    if not m:
        raise ValueError("no 'Sold at Tax Sale <date>' heading")
    sale = date(int(m.group(3)), int(m.group(1)), int(m.group(2)))
    return [(parcel_key(t), entry("sold", sale.year, url, sale_date=sale))
            for t in _GT_TMS.findall(text)]


def parse_georgetown_presale(text: str, sale: date, url: str) -> list[tuple[str, dict]]:
    return [(parcel_key(t), entry("listed", sale.year, url, sale_date=sale))
            for t in _GT_TMS.findall(text or "")]


def parse_georgetown_flc(text: str, url: str) -> list[tuple[str, dict]]:
    out = []
    for line in (text or "").splitlines():
        t, d = _GT_TMS.search(line), _GT_FLC_ROW.search(line)
        if t and d:
            sale = datetime.strptime(d.group(1), "%m/%d/%Y").date()
            out.append((parcel_key(t.group(0)), entry("flc", sale.year, url, sale_date=sale)))
    return out


def xlsx_rows(data: bytes) -> list[dict]:
    """First sheet as {header: cell text}; the header row is the one naming PIN."""
    ns = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
    z = zipfile.ZipFile(io.BytesIO(data))
    shared = []
    if "xl/sharedStrings.xml" in z.namelist():
        shared = ["".join(t.text or "" for t in si.iter(ns + "t"))
                  for si in ET.fromstring(z.read("xl/sharedStrings.xml")).iter(ns + "si")]
    grid = []
    for row in ET.fromstring(z.read("xl/worksheets/sheet1.xml")).iter(ns + "row"):
        cells = {}
        for c in row.findall(ns + "c"):
            v = c.findtext(ns + "v")
            if v is None:
                v = "".join(t.text or "" for t in c.iter(ns + "t"))
            elif c.get("t") == "s":
                v = shared[int(v)]
            cells[c.get("r", "").rstrip("0123456789")] = v.strip()
        grid.append(cells)
    for i, cells in enumerate(grid):
        if "PIN" in cells.values():
            return [{name: r.get(col, "") for col, name in cells.items()} for r in grid[i + 1:]]
    raise ValueError("no header row naming PIN")


def _cell_date(v: str) -> Optional[date]:
    s = str(v or "").strip()
    if re.fullmatch(r"\d{5}(\.\d+)?", s):                       # Excel serial day
        return date(1899, 12, 30) + timedelta(days=int(float(s)))
    for fmt in ("%Y-%m-%d", "%m/%d/%Y"):
        try:
            return datetime.strptime(s[:10], fmt).date()
        except ValueError:
            pass
    return None


def parse_beaufort(rows: Iterable[dict], sale_year: int, url: str, *,
                   sale_date: Optional[date], redeem_by: date) -> list[tuple[str, dict]]:
    """A redemption date (or the county's redeemed note) = redeemed; VOID = void; else sold and
    not redeemed as of the list. An ADD-ON parcel follows its parent's redemption."""
    seen: dict[str, tuple[str, Optional[date], str]] = {}
    for r in rows:
        key = parcel_key(r.get("PIN"))
        if not key:
            continue
        note = (r.get("Redemption Status") or "").strip()
        when = _cell_date(r.get("RedemptionDate"))
        if "VOID" in note.upper():
            outcome = "void"
        elif when or r.get("RedemptionDate") or "REDEEMED" in note.upper():
            outcome = "redeemed"
        else:
            outcome = "sold"
        parent = parcel_key(note.upper().split("PARCEL", 1)[1]) if note.upper().startswith("ADD-ON") else ""
        seen[key] = (outcome, when, parent)
    out = []
    for key, (outcome, when, parent) in seen.items():
        if outcome == "sold" and parent in seen:
            outcome, when = seen[parent][0], seen[parent][1]
        e = entry(outcome, sale_year, url, sale_date=sale_date, redeem_by=redeem_by,
                  redeemed_on=when)
        e["redemptions_reported"] = True
        out.append((key, e))
    return out


def merge(records: Iterable[tuple[str, dict]]) -> dict[str, list[dict]]:
    """{parcel: entries, oldest sale first}. One entry per sale year; within a year a result
    beats a listing, and an FLC listing does not erase the county's sold/redeemed answer."""
    rank = {"listed": 0, "flc": 1, "pulled": 2, "not_sold": 2, "sold": 2, "redeemed": 3, "void": 3}
    by: dict[str, dict[int, dict]] = {}
    for key, e in records:
        if len(key) < 10:
            continue
        years = by.setdefault(key, {})
        old = years.get(e["sale_year"])
        if old is None or rank[e["outcome"]] > rank[old["outcome"]]:
            years[e["sale_year"]] = e
    return {k: [v[y] for y in sorted(v)] for k, v in by.items()}


def block(entries: list[dict], as_of: date) -> dict:
    return {"sales": entries, "as_of": as_of.isoformat()}


def entries_of(raw: dict) -> list[dict]:
    b = raw.get(RAW_KEY) if isinstance(raw, dict) else None
    return [e for e in (b.get("sales") or []) if isinstance(e, dict)] if isinstance(b, dict) else []
