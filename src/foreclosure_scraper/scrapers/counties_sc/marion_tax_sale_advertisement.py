"""Marion County SC - delinquent tax-sale ADVERTISEMENT lists (plain-text files).

The Marion County Tax Collector page
(https://www.marionsc.org/departments/tax_collector/index.php) links the county's
legally required tax-sale advertisement as two fixed-width .txt files:

  * "Pg 2"  -> `real adv (N).txt`  - unpaid REAL property, tax year 2025
  * "Pg 3"  -> `mh adv (N).txt`    - unpaid MOBILE HOMES, tax year 2025

Live-verified 2026-12-04: both files return 200 with no login/CAPTCHA. The real list
had 362 lines (~355 data rows), the MH list 153 lines. Each file starts with a
`PRINT-DATE: 11/01/2026` banner. The `(N)` suffix in the filename changes whenever the
county re-uploads, so the link is discovered from the Tax Collector page rather than
hard-coded.

Row layout (fixed width, one row per line):
    <item#> <NAME ...>   <TMS 000-00-00-000-000>  [acres] [lots] [bldg]   <total due>
MH rows have no acres/lots/bldg columns and may carry a trailing free-text unit
description ("1996 FLEETWOOD 28X40"). The tax-due figure is the LAST comma-formatted
money token in the real list; in the MH list it is the first token after the TMS.
Acres/lots/bldg are right-aligned under their header words, so they are assigned by
column position, never by token order (blank cells are simply absent).

There is NO situs address on these lists, only owner + TMS. The board's parcel
enrichers resolve address from the TMS.

DATELESS: a delinquent balance is a standing condition (see main.DATELESS_OK_SOURCES).

Free, public, no login. Slug: counties_sc.marion_tax_sale_advertisement
Category: county_tax   ListingType: TAX_SALE
"""
from __future__ import annotations

import re
from typing import Iterable
from urllib.parse import quote, urljoin

import structlog

from ...base_scraper import BaseScraper
from ...http_client import get_bytes, get_text
from ...models import Listing, ListingType, PropertyKind

log = structlog.get_logger()

PAGE_URL = "https://www.marionsc.org/departments/tax_collector/index.php"
_BASE = "https://www.marionsc.org/"

_TMS = re.compile(r"\b(\d{3}-\d{2}-\d{2}-\d{3}-\d{3})\b")
_ROW = re.compile(r"^\s*(\d{5,7})\s+(.+?)\s+(\d{3}-\d{2}-\d{2}-\d{3}-\d{3})(.*)$")
_MONEY = re.compile(r"^\d[\d,]*\.\d{2}$")
_YEAR = re.compile(r"TAX YEAR[-\s]*(\d{4})", re.I)


def _find_links(html: str) -> dict[str, str]:
    """Return {"real": url, "mh": url} from the Tax Collector page's .txt links."""
    out: dict[str, str] = {}
    for href in re.findall(r'href=\s*"([^"]+\.txt)"', html, re.I):
        low = href.lower()
        kind = "mh" if "mh adv" in low else "real" if "real adv" in low else None
        if kind and kind not in out:
            out[kind] = urljoin(_BASE, quote(href, safe="/:%"))
    return out


def _col_ends(header_line: str) -> dict[str, int]:
    """End column of each numeric header word in the real-list header row."""
    ends = {}
    for word in ("ACRES", "LOTS", "BLDG"):
        i = header_line.find(word)
        if i >= 0:
            ends[word] = i + len(word)
    return ends


def parse_advertisement(text: str, kind: str) -> list[dict]:
    """Parse one advertisement file into dicts. kind is "real" or "mh".

    Lines that do not look like data rows (banner, headers, blanks) are skipped; a data
    row is anything with an item number, owner, and a dashed 13-digit TMS.
    """
    text = text.replace("\r", "")
    lines = text.split("\n")
    header = next((ln for ln in lines if "TAX-MAP-NUMBER" in ln), "")
    ends = _col_ends(header) if kind == "real" else {}
    ym = _YEAR.search(text)
    tax_year = int(ym.group(1)) if ym else None
    rows: list[dict] = []
    for ln in lines:
        m = _ROW.match(ln)
        if not m:
            continue
        item, owner, tms, rest = m.group(1), m.group(2).strip(), m.group(3), m.group(4)
        tail_start = m.start(4)
        tokens = [(t.start() + tail_start, t.end() + tail_start, t.group(0))
                  for t in re.finditer(r"\S+", rest)]
        amount = None
        acres = lots = bldg = None
        note_tokens: list[str] = []
        money_idx = None
        if kind == "real":
            # amount = last money-shaped token
            for i in range(len(tokens) - 1, -1, -1):
                if _MONEY.match(tokens[i][2]):
                    money_idx = i
                    break
        else:
            for i, t in enumerate(tokens):
                if _MONEY.match(t[2]):
                    money_idx = i
                    break
        if money_idx is not None:
            amount = float(tokens[money_idx][2].replace(",", ""))
        pre = tokens[:money_idx] if money_idx is not None else tokens
        if kind == "real":
            for s, e, tok in pre:
                if not ends:
                    break
                word = min(ends, key=lambda w: abs(ends[w] - e))
                if abs(ends[word] - e) > 3:
                    continue
                try:
                    val = float(tok)
                except ValueError:
                    continue
                if word == "ACRES":
                    acres = val
                elif word == "LOTS":
                    lots = int(val)
                else:
                    bldg = int(val)
        elif money_idx is not None:
            note_tokens = [t[2] for t in tokens[money_idx + 1:]]
        rows.append({
            "item": item, "owner": owner, "tms": tms, "total_due": amount,
            "acres": acres, "lots": lots, "bldg": bldg,
            "unit_note": " ".join(note_tokens) or None,
            "kind": kind, "tax_year": tax_year,
        })
    return rows


class MarionTaxSaleAdvertisement(BaseScraper):
    slug = "counties_sc.marion_tax_sale_advertisement"
    name = "Marion County SC Tax-Sale Advertisement (real + mobile home)"
    category = "county_tax"
    timeout_s = 120.0
    expected_min_count = 100
    optional = True

    async def fetch(self) -> Iterable[Listing]:
        out: list[Listing] = []
        try:
            html = await get_text(PAGE_URL, timeout=40.0)
        except Exception as exc:
            log.warning("marion_tax_ad.page_fail", error=str(exc)[:160])
            return out
        links = _find_links(html or "")
        if not links:
            log.warning("marion_tax_ad.no_txt_links_found")
            return out
        for kind, url in links.items():
            try:
                data = await get_bytes(url, timeout=60.0)
            except Exception as exc:
                log.warning("marion_tax_ad.download_fail", url=url, error=str(exc)[:160])
                continue
            recs = parse_advertisement(data.decode("latin-1"), kind)
            if not recs:
                log.warning("marion_tax_ad.unexpected_layout", url=url, bytes=len(data))
                continue
            for r in recs:
                amt = r["total_due"]
                out.append(Listing(
                    source=self.slug,
                    source_url=url,
                    listing_type=ListingType.TAX_SALE,
                    # Real list: a blank BLDG column does not prove vacant land, so only
                    # the MH list sets a kind.
                    property_kind=PropertyKind.MOBILE if kind == "mh" else PropertyKind.UNKNOWN,
                    state="SC",
                    county="Marion",
                    parcel_id=r["tms"],
                    owner_name=r["owner"],
                    defendant=r["owner"],
                    case_number=r["item"],
                    acreage=r["acres"],
                    description=("Delinquent tax" + (f" of ${amt:,.2f}" if amt else "")
                                 + f" owed by {r['owner']} (parcel {r['tms']}, tax year {r['tax_year']})"),
                    raw={"marion_tax_sale_advertisement": {
                        "total_due": amt, "list": kind, "tax_year": r["tax_year"],
                        "lots": r["lots"], "buildings": r["bldg"],
                        "unit_note": r["unit_note"],
                    }},
                ))
        log.info("marion_tax_ad.done", usable=len(out))
        return out
