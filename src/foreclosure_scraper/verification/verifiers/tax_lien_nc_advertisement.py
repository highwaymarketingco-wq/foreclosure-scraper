"""tax_lien, Lincoln and McDowell NC: the county's posted tax-lien advertisement (NCGS 105-369).

WHY (2026-12-29, burndown R17). Rows of counties_nc.nc_county_pdf_delinquent_tax had no
verifier: the counties' bill sites sit behind a CAPTCHA, so the only open county record is the
advertisement PDF itself (plain GET, 200 on 2026-12-29).

WHAT IT CAN SAY. The advertisement is a once-a-year list of taxes unpaid on the day it was
drawn up. It is NOT updated as people pay, so it never confirms a current balance and never
refutes one. Every answer is `unconfirmed`, with the date of the list:
  listed_unpaid_as_of_advertisement   the parcel is on the list (amount advertised, list date)
  not_on_advertisement                the list is healthy and does not name the parcel
  list_unavailable                    not a PDF, too few rows, or no date (retried soon)
The date is the one printed in the notice ("were not paid as of April 21st, 2026"); a list that
prints none carries the PDF file's creation date, marked date_basis=pdf_file.
No GOVERNS: a tax row stays scored as before. No owner names in evidence. The list is read once
per run per county, with the producer's own parser so the two cannot drift.
"""
from __future__ import annotations

import asyncio
import io
import re
import weakref
from datetime import date, datetime
from typing import Any, Optional

from ..core import VerificationResult, result

SIGNAL = "tax_lien"
VERSION = "v1"
TTL_DAYS = 30
RETRY_DAYS = 30            # an annual document: a month is often enough
ROW_SOURCE = "counties_nc.nc_county_pdf_delinquent_tax"
SOURCE = "NC county tax-lien advertisement PDF (NCGS 105-369)"
BLOCK = "nc_county_pdf_delinquent_tax"
#: Catawba is on the same producer but its ids are account numbers and other code covers it
COUNTIES = ("Lincoln", "McDowell")
MIN_RECORDS = 500
TRANSIENT_REASONS = ("list_unavailable",)
_NAME = __name__.rsplit(".", 1)[-1]
_RUNS: "weakref.WeakKeyDictionary[Any, dict]" = weakref.WeakKeyDictionary()
_AS_OF_RE = re.compile(
    r"not\s+paid\s+as\s+of\s+([A-Z][a-z]+)\s+(\d{1,2})\s*(?:st|nd|rd|th)?\s*,\s*(\d{4})")


def _get(row: Any, key: str) -> Any:
    return row.get(key) if isinstance(row, dict) else getattr(row, key, None)


def _block(row: Any) -> dict:
    raw = _get(row, "raw")
    b = raw.get(BLOCK) if isinstance(raw, dict) else None
    return b if isinstance(b, dict) else {}


def _key(v: Any) -> str:
    return re.sub(r"[^0-9A-Z]", "", str(v or "").upper())


def _county(row: Any) -> str:
    return str(_get(row, "county") or "").replace(" County", "").strip()


def applies(row: dict) -> bool:
    return (_get(row, "source") == ROW_SOURCE and _county(row) in COUNTIES
            and bool(_key(_block(row).get("county_id"))))


def as_of(text: str, created: Optional[datetime]) -> Optional[tuple[str, str]]:
    """(iso date, basis): the notice's own "not paid as of" date, else the file's creation date."""
    m = _AS_OF_RE.search(" ".join(text.split()))
    if m:
        try:
            d = datetime.strptime(f"{m.group(1)} {m.group(2)} {m.group(3)}", "%B %d %Y")
            return d.date().isoformat(), "printed"
        except ValueError:
            pass
    return (created.date().isoformat(), "pdf_file") if isinstance(created, (date, datetime)) \
        else None


def build_list(records: list[tuple], text: str, created: Optional[datetime],
               min_records: int = MIN_RECORDS) -> Optional[dict]:
    """records: the producer parser's (owner, id, amount) tuples. None for an unhealthy list."""
    when = as_of(text, created)
    if len(records) < min_records or not when:
        return None
    by: dict[str, float] = {}
    for _owner, ident, amt in records:
        by[_key(ident)] = round(by.get(_key(ident), 0.0) + amt, 2)
    return {"by_id": by, "count": len(records), "as_of": when[0], "date_basis": when[1]}


def parse_list(data: bytes, county: str) -> Optional[dict]:
    if not isinstance(data, (bytes, bytearray)) or not bytes(data[:5]).startswith(b"%PDF"):
        return None
    try:
        from pypdf import PdfReader
        from ...scrapers.counties_nc import nc_county_pdf_delinquent_tax as producer
        reader = PdfReader(io.BytesIO(bytes(data)))
        text = "\n".join(p.extract_text() or "" for p in reader.pages)
        cfg = producer.COUNTIES[county]
        records = (producer._parse_parcel_amt_owner(text) if cfg["layout"] == "parcel_amt_owner"
                   else producer._parse_name_id_amt(text, cfg["id_digits"]))
        created = reader.metadata.creation_date if reader.metadata else None
    except Exception:  # noqa: BLE001 - an unreadable list is an unhealthy list
        return None
    return build_list(records, text, created)


async def _load(client, county: str) -> Optional[dict]:
    from ...scrapers.counties_nc.nc_county_pdf_delinquent_tax import COUNTIES as CFG
    try:
        return parse_list(await client.get_bytes(CFG[county]["url"], timeout=90), county)
    except Exception:  # noqa: BLE001
        return None


async def _list_for(client, county: str) -> Optional[dict]:
    try:
        cache = _RUNS.setdefault(client, {})
    except TypeError:
        return await _load(client, county)
    loop = asyncio.get_running_loop()
    task = cache.get(county)
    if task is None or task.get_loop() is not loop:
        task = cache[county] = loop.create_task(_load(client, county))
    return await asyncio.shield(task)


def _res(ev: dict) -> VerificationResult:
    return result(SIGNAL, "unconfirmed", ev, source=SOURCE, version=VERSION, verifier=_NAME)


async def verify(row: dict, client) -> VerificationResult:
    county = _county(row)
    lst = await _list_for(client, county)
    if lst is None:
        return _res({"reason": "list_unavailable", "county": county})
    block = _block(row)
    ident = _key(block.get("county_id"))
    ev: dict[str, Any] = {"county": county, "parcel_id": block.get("county_id"),
                          "tax_year": block.get("tax_year"), "list_as_of": lst["as_of"],
                          "date_basis": lst["date_basis"], "list_rows": lst["count"]}
    if ident not in lst["by_id"]:
        return _res({**ev, "reason": "not_on_advertisement"})
    return _res({**ev, "reason": "listed_unpaid_as_of_advertisement",
                 "amount_advertised": lst["by_id"][ident]})
