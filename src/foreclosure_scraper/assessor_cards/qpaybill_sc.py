"""SC qPayBill bill-detail assessor value -- Orangeburg, Colleton, Newberry, Lancaster, Edgefield.

These five counties' property cards sit behind qPublic's Cloudflare wall, but each county's
treasurer runs a qPayBill portal (<sub>.qpaybill.com) with NO CAPTCHA and NO login whose
tax-bill DETAIL page carries the county's own valuation, verified live 2026-12-04:

    https://<sub>.qpaybill.com/Taxes/TaxesDetailsType4.aspx?receiptNo=<notice no>

    Total Appraisal: 351,300 | Total Assessed: 14,050 | ratio 4% | land 65,400 | building 285,900
    Map Number: 01500700004000

The notice/receipt number is already on the board row (raw.qpaybill_roll.notice_numbers),
so no search form is involved: one GET per parcel. Paid bills ("Receipt #" instead of
"Notice #") carry the same block, which parse_detail() in the delinquent-roll scraper would
reject, so this module parses the block itself.

Fills market_value (Total Appraisal, 100% basis) and assessed_value (Total Assessed). Does
NOT fill sqft/beds/baths: the bill carries none.

Identity guard: a bill is only accepted when its Map Number matches the row's parcel_id
(alphanumerics only, case-insensitive) -- a receipt number that resolves to a different
parcel is dropped, never applied. Rows with no parcel_id are not fetched.
"""
from __future__ import annotations

import asyncio
import html as _html
import re

import httpx
from tenacity import AsyncRetrying, retry_if_exception_type, stop_after_attempt, wait_exponential_jitter

from ..http_client import client
from .base import CardResult, money

SUBS = {
    "Orangeburg": "orangeburgtreasurer",
    "Colleton": "colleton",
    "Newberry": "newberrytreasurer",
    "Lancaster": "lancastersctax",
    "Edgefield": "edgefieldcountysc",
}
COUNTIES = [("SC", c) for c in SUBS]   # auto-discovery keys (enrichment_assessor_card._adapters)

_UA = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) Chrome/126"}
PACE_S = 0.5      # politeness gap after each request to a county host

_DROP = re.compile(r"(?is)<(script|style)\b.*?</\1>")
_TAG = re.compile(r"<[^>]+>")
_APPR = re.compile(r"Total Appraisal:\s*([\d,]+(?:\.\d+)?)")
_ASSD = re.compile(r"Total Assessed:\s*([\d,]+(?:\.\d+)?)")
# Lancaster map numbers contain spaces ("0120 -00-039.00"): read up to the next labelled field.
_MAP = re.compile(r"Map Number:\s*(.+?)\s+(?:Acres|PIN|Buildings|Lots|Description|Property Address):")


def _norm(s: str | None) -> str:
    return re.sub(r"[^A-Z0-9]", "", (s or "").upper())


def _flat(page: str) -> str:
    t = _html.unescape(_TAG.sub("|", _DROP.sub("", page or "")))
    return re.sub(r"[\s|]+", " ", t)


def notice_no(li) -> str | None:
    raw = li.raw if isinstance(li.raw, dict) else {}
    nums = (raw.get("qpaybill_roll") or {}).get("notice_numbers") or []
    for n in nums:
        n = str(n).strip()
        if re.fullmatch(r"\d{3,12}", n):
            return n
    return None


def parse_bill(page: str, parcel_id: str | None, source_url: str) -> CardResult | None:
    """Value block of one bill detail page, or None (never a zero) when it is absent or is
    for a different parcel than `parcel_id`."""
    t = _flat(page)
    a, s, m = _APPR.search(t), _ASSD.search(t), _MAP.search(t)
    if not a or not m:
        return None
    if _norm(m.group(1)) != _norm(parcel_id) or not _norm(parcel_id):
        return None
    appraisal = money(a.group(1))
    if not appraisal:
        return None
    return CardResult(source_url=source_url, market_value=appraisal,
                      assessed_value=money(s.group(1)) if s else None)


async def fetch(li) -> CardResult | None:
    sub = SUBS.get((li.county or "").strip())
    nn = notice_no(li)
    if not sub or not nn or not (li.parcel_id or "").strip():
        return None
    url = f"https://{sub}.qpaybill.com/Taxes/TaxesDetailsType4.aspx"
    # http_client.client() has retries=0 by design; callers wrap their own AsyncRetrying.
    try:
        async with client(timeout=30.0, headers=_UA) as c:
            async for attempt in AsyncRetrying(
                stop=stop_after_attempt(3),
                wait=wait_exponential_jitter(initial=1, max=8),
                retry=retry_if_exception_type((httpx.TransportError, httpx.TimeoutException)),
                reraise=True,
            ):
                with attempt:
                    r = await c.get(url, params={"receiptNo": nn})
    except (httpx.TransportError, httpx.TimeoutException):
        return None
    await asyncio.sleep(PACE_S)
    if getattr(r, "status_code", 200) != 200:
        return None
    return parse_bill(r.text, li.parcel_id, f"{url}?receiptNo={nn}")
