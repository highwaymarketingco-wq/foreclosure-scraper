"""tax_sale_overage, York County SC overage-claim list (source "counties_sc.york_overage_claims").

WHY THIS EXISTS (card t_356c00a9): 68 WARM rows had no verifier.

THE SOURCE: the county's live-maintained OVERAGE-CLAIM-LIST PDF (the document the scraper parses;
a public county DocumentCenter file, fetched with the plain Fetcher: 200 and a real PDF live
2026-12-24, 96 claims, footer "UPDATED 12/04/26"). No impersonation, no login. It is parsed with
the scraper's own `parse_overage_pdf` so the shape cannot drift from the producer.

THE CLAIM: "an unclaimed tax-sale overage is still listed against this parcel for this amount".
Parsed once per sweep run and shared by every row (per-client cache). The list is healthy only when
the body starts `%PDF`, parses to at least MIN_RECORDS claims and carries the "UPDATED" footer; a
body that fails any of that (an HTML challenge page is a 200 too) is never read as "claim gone".

VERDICTS (key: the TMS in raw.tax_sale_overage.map_number, else parcel_id):
  confirmed    listed, and one entry for the parcel has the row's amount (to the cent)
  stale        the list is healthy and no entry names the parcel (paid out or expired)
  unconfirmed  list unavailable or unhealthy, row has no parcel, or the parcel is listed with a
               different amount (the row's dollar claim is then unproven; reason amount_changed)
Evidence: list update stamp, claim count, parcel listed y/n, amount match. The claimant name is
never put in evidence. IDENTITY "case" on the TMS and tax-sale date (a parcel can have claims from
two sales). No GOVERNS. TTL 14 days, retry 3.
"""
from __future__ import annotations

import asyncio
import io
import re
import weakref
from typing import Any, Optional

from ..core import VerificationResult, case_id, result

SIGNAL = "tax_sale_overage"
VERSION = "v1"
TTL_DAYS = 14
RETRY_DAYS = 3
IDENTITY = "case"
ROW_SOURCE = "counties_sc.york_overage_claims"
SOURCE = "York County SC overage claim list (county DocumentCenter PDF)"
PDF_URL = "https://www.yorkcountysc.gov/DocumentCenter/View/2828/OVERAGE-CLAIM-LIST"
MIN_RECORDS = 20
TRANSIENT_REASONS = ("list_unavailable",)
_NAME = __name__.rsplit(".", 1)[-1]
_UPD_RE = re.compile(r"UPDATED\s+(\d{1,2}/\d{1,2}/\d{2,4})", re.I)
_RUNS: "weakref.WeakKeyDictionary[Any, Any]" = weakref.WeakKeyDictionary()


def _block(row: Any) -> dict:
    raw = row.get("raw") if isinstance(row, dict) else getattr(row, "raw", None)
    b = raw.get("tax_sale_overage") if isinstance(raw, dict) else None
    return b if isinstance(b, dict) else {}


def _tms(row: Any) -> Optional[str]:
    get = row.get if isinstance(row, dict) else (lambda k: getattr(row, k, None))
    v = _block(row).get("map_number") or get("parcel_id")
    s = str(v).strip() if v else ""
    return s or None


def applies(row: dict) -> bool:
    return row.get("source") == ROW_SOURCE


def case_identity(row: Any) -> Optional[str]:
    t = _tms(row)
    return case_id("yorkoverage", t, _block(row).get("tax_sale_date")) if t else None


def _res(verdict: str, ev: dict) -> VerificationResult:
    return result(SIGNAL, verdict, ev, source=SOURCE, version=VERSION, verifier=_NAME)


def parse_list(data: bytes) -> Optional[dict]:
    """{records, updated} for a healthy list, None for anything else."""
    if not isinstance(data, (bytes, bytearray)) or not bytes(data[:5]).startswith(b"%PDF"):
        return None
    try:
        from pypdf import PdfReader
        text = "\n".join(p.extract_text() or "" for p in PdfReader(io.BytesIO(bytes(data))).pages)
        from ...scrapers.counties_sc.york_overage_claims import parse_overage_pdf
        recs = parse_overage_pdf(text)
    except Exception:  # noqa: BLE001 - an unreadable list is an unhealthy list
        return None
    m = _UPD_RE.search(text)
    if len(recs) < MIN_RECORDS or not m:
        return None
    by: dict[str, list[dict]] = {}
    for r in recs:
        by.setdefault(r["map_number"], []).append(r)
    return {"by_tms": by, "count": len(recs), "updated": m.group(1)}


async def _load(client) -> Optional[dict]:
    try:
        return parse_list(await client.get_bytes(PDF_URL))
    except Exception:  # noqa: BLE001
        return None


async def _list_for(client) -> Optional[dict]:
    try:
        task = _RUNS.get(client)
    except TypeError:
        return await _load(client)
    loop = asyncio.get_running_loop()
    if task is None or task.get_loop() is not loop:
        task = loop.create_task(_load(client))
        _RUNS[client] = task
    return await asyncio.shield(task)


async def verify(row: dict, client) -> VerificationResult:
    tms = _tms(row)
    if not tms:
        return _res("unconfirmed", {"reason": "no_parcel"})
    lst = await _list_for(client)
    if lst is None:
        return _res("unconfirmed", {"reason": "list_unavailable"})
    ev: dict[str, Any] = {"list_updated": lst["updated"], "list_claims": lst["count"], "tms": tms}
    entries = lst["by_tms"].get(tms, [])
    if not entries:
        ev["reason"] = "parcel_not_on_list"
        return _res("stale", ev)
    amt = _block(row).get("amount")
    try:
        want = round(float(amt), 2) if amt is not None else None
    except (TypeError, ValueError):
        want = None
    if want is None:
        ev["reason"] = "row_has_no_amount"
        return _res("unconfirmed", ev)
    if any(round(float(e["amount"]), 2) == want for e in entries):
        ev["amount_matches"] = True
        return _res("confirmed", ev)
    ev["reason"] = "amount_changed"
    ev["amount_matches"] = False
    return _res("unconfirmed", ev)
