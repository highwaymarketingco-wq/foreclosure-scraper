"""Florence County SC assessor card -- county CGI "Property Card File" (public, no login,
no CAPTCHA, no Cloudflare; verified live 2026-12-04).

Replaces the Cloudflare-walled qPublic card for Florence. One GET per parcel:

    http://web.florenceco.org/cgi-bin/ta/tax-pr.cgi?step=2&map=<5>&block=<2>&parcel=<3>

keyed by Map-Block-Parcel (= the TMS, e.g. 1012-01-215 -> map 01012). Returns a
fixed-width text card: building use, year built, bedrooms/baths, living area, land +
building market totals, and the sales history (month/2-digit-year, deed book/page, price).

A parcel that does not exist returns a 200 with a card header and no "Totals for MBP"
block; that is treated as no data (never as a zero value).
"""
from __future__ import annotations

import re

import httpx
from tenacity import AsyncRetrying, retry_if_exception_type, stop_after_attempt, wait_exponential_jitter

from ..http_client import client
from .base import CardResult, CardSale, money

# Plain http: the county host does not answer on 443 (checked 2026-12-29).
_URL = "http://web.florenceco.org/cgi-bin/ta/tax-pr.cgi"
SOURCE_URL = "http://web.florenceco.org/cgi-bin/ta/tax-pr.cgi"
_UA = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) Chrome/126"}

COUNTY = ("SC", "Florence")   # auto-discovery key (see enrichment_assessor_card._adapters)

_TAG = re.compile(r"<[^>]*>")
_NUM = r"([\d,]+(?:\.\d+)?)"
_LIVING = re.compile(r"Total Living Area:\s*" + _NUM)
_RES_YEAR = re.compile(r"Age Erected:\s*(\d{4})")
_COM_YEAR = re.compile(r"Yr\.Built:\s*(\d{4})")
_COM_AREA = re.compile(r"Area Sq\.Ft:\s*" + _NUM)
_BEDS = re.compile(r"Bedrooms:\s*(\d+)")
_FULL = re.compile(r"Full Bath:\s*(\d+)")
_HALF = re.compile(r"Half Bath:\s*(\d+)")
_MARKET = re.compile(r"Bld/Land Mar\.Total:\s*" + _NUM)
_SALE = re.compile(
    r"Transfer Date:\s*(\d{2})/(\d{2})\s+DEED Book:\s*(\S+)\s+Page:\s*(\S+)\s+Sales Price:\s*([\d,]*)")


def mbp(li) -> tuple[str, str, str] | None:
    """li.parcel_id -> (map5, block2, parcel3) or None. Accepts '1012-01-215',
    '01012-01-215' or the 10-digit bare form."""
    raw = (li.parcel_id or "").strip()
    if not raw:
        return None
    if "-" in raw:
        parts = [p.strip() for p in raw.split("-")]
        if len(parts) != 3 or not all(p.isdigit() for p in parts):
            return None
        m, b, p = parts
    else:
        d = re.sub(r"\D", "", raw)
        if len(d) != 10:
            return None
        m, b, p = d[:5], d[5:7], d[7:]
    if len(m) > 5 or len(b) > 2 or len(p) > 3:
        return None
    return m.zfill(5), b.zfill(2), p.zfill(3)


def _year2(yy: int) -> int:
    return 1900 + yy if yy >= 50 else 2000 + yy


def parse_card(html: str, source_url: str = SOURCE_URL) -> CardResult | None:
    text = _TAG.sub("", html or "")
    if "Totals for MBP" not in text:
        return None
    market = None
    m = _MARKET.search(text)
    if m:
        market = money(m.group(1))

    sqft = year = beds = baths = None
    m = _LIVING.search(text)
    if m:                                   # residential building
        sqft = money(m.group(1))
        y = _RES_YEAR.search(text)
        year = int(y.group(1)) if y else None
        b = _BEDS.search(text)
        beds = float(b.group(1)) if b and int(b.group(1)) > 0 else None
        f, h = _FULL.search(text), _HALF.search(text)
        if f or h:
            tot = (int(f.group(1)) if f else 0) + 0.5 * (int(h.group(1)) if h else 0)
            baths = tot or None
    else:                                   # commercial: sum building areas
        areas = [money(a) for a in _COM_AREA.findall(text)]
        areas = [a for a in areas if a]
        sqft = sum(areas) if areas else None
        ys = [int(y) for y in _COM_YEAR.findall(text)]
        year = min(ys) if ys else None
    if year is not None and not (1700 <= year <= 2100):
        year = None

    sales = []
    for mm, yy, book, page, price in _SALE.findall(text):
        mo = int(mm)
        sales.append(CardSale(
            sale_date=f"{_year2(int(yy))}-{mo:02d}" if 1 <= mo <= 12 else None,
            price=money(price), book=book, page=page))
    sales.sort(key=lambda s: s.sale_date or "", reverse=True)   # newest-first contract

    res = CardResult(source_url=source_url, living_sqft=sqft, year_built=year,
                     bedrooms=beds, bathrooms=baths, market_value=market, sales=sales)
    return res if res.has_fill() else None


async def fetch(li) -> CardResult | None:
    key = mbp(li)
    if not key:
        return None
    params = {"step": "2", "map": key[0], "block": key[1], "parcel": key[2]}
    # http_client.client()'s own docstring: "retries=0 ... callers already wrap their own
    # AsyncRetrying" -- a bare try/except around it (the shape this had before) silently
    # turned one transient TransportError/timeout into "no card for this parcel", not
    # distinguishable from a genuine non-match. Same bug class already fixed tonight in
    # richland_tax_sale_sealed_bid.py and its own cited siblings.
    try:
        async with client(timeout=30.0, headers=_UA) as c:
            async for attempt in AsyncRetrying(
                stop=stop_after_attempt(3),
                wait=wait_exponential_jitter(initial=1, max=8),
                retry=retry_if_exception_type((httpx.TransportError, httpx.TimeoutException)),
                reraise=True,
            ):
                with attempt:
                    r = await c.get(_URL, params=params)
    except (httpx.TransportError, httpx.TimeoutException):
        return None
    if getattr(r, "status_code", 200) != 200:
        return None
    return parse_card(r.text, f"{_URL}?step=2&map={key[0]}&block={key[1]}&parcel={key[2]}")
