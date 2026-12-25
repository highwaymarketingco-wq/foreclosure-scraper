"""code_enforcement, Charlotte open-case rows (source "city_websites.charlotte_open_data").

WHY THIS EXISTS (2026-12-24, card t_f1a316f8): a survey of the board found 1,102 WARM rows of this
producer with no applicable verifier. condemned_charlotte.py covers only the 15 rows flagged
`raw.condemned`; code_enforcement_city_open_data.py applies only while the row's own
`code_enforcement` block says `has_open` (the 1,102 carry `has_open: false` but are still scored WARM
off the open case the scraper loaded). Each row IS one case: the scraper writes the CaseNumber to
`case_number`.

THE SOURCE: gis.charlottenc.gov HNS/CodeEnforcementCasesAll/MapServer/0, the layer the scraper reads.
Anonymous, no login, no CAPTCHA. It carries open AND closed cases (CaseStatus, DateClosed).

THE CLAIM: "this property has an open code-enforcement case". The check is the row's own case by
CaseNumber (exact key, no address guessing):
  confirmed    the case is still CaseStatus 'Open'
  stale        the case is on the layer and now closed
  refuted      the layer answered with a well-formed body and has no such case
  unconfirmed  the row names no case, the endpoint is unreachable, or the body is not a feature list
Never a status code: the body must hold a `features` list, an `error` object or a bare 200 is
unconfirmed.

IDENTITY = "case": one verdict per case and property (a parcel can carry many cases). Evidence holds
the case number, status and close date only: no address, owner or inspector field (the scraper
deliberately never requests EmailAddress/InspectorPhone).

No GOVERNS: the row's `code_enforcement` block is a per-parcel aggregate; the score input is
untouched until the owner decides what a closed case should remove.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any, Optional
from urllib.parse import urlencode

from ..core import VerificationResult, case_id, result

SIGNAL = "code_enforcement"
VERSION = "v1"
TTL_DAYS = 14
RETRY_DAYS = 3
IDENTITY = "case"
ROW_SOURCE = "city_websites.charlotte_open_data"
SOURCE = "Charlotte HNS/CodeEnforcementCasesAll (gis.charlottenc.gov)"
SERVICE_URL = ("https://gis.charlottenc.gov/arcgis/rest/services/HNS/"
               "CodeEnforcementCasesAll/MapServer/0/query")
FIELDS = "CaseNumber,CaseStatus,DateClosed"
TRANSIENT_REASONS = ("endpoint_unreachable",)

_NAME = __name__.rsplit(".", 1)[-1]
_CASE_RE = re.compile(r"^[0-9A-Za-z\-]{4,24}$")


def _get(row: Any, k: str) -> Any:
    return row.get(k) if isinstance(row, dict) else getattr(row, k, None)


def _case_number(row: Any) -> Optional[str]:
    cn = _get(row, "case_number")
    cn = str(cn).strip() if cn is not None else ""
    return cn if _CASE_RE.match(cn) else None


def applies(row: dict) -> bool:
    if _get(row, "source") != ROW_SOURCE:
        return False
    raw = row.get("raw") if isinstance(row, dict) else None
    raw = raw if isinstance(raw, dict) else {}
    if raw.get("condemned"):                      # condemned_charlotte.py's rows
        return False
    from . import code_enforcement_city_open_data as _co  # one verdict per row and signal
    return not _co.applies(row)


def case_identity(row: Any) -> Optional[str]:
    cn = _case_number(row)
    return case_id("charlottece", cn) if cn else None


def _res(verdict: str, ev: dict) -> VerificationResult:
    return result(SIGNAL, verdict, ev, source=SOURCE, version=VERSION, verifier=_NAME)


def _day(ms: Any) -> Optional[str]:
    if isinstance(ms, (int, float)) and not isinstance(ms, bool):
        try:
            return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).strftime("%Y-%m-%d")
        except (OverflowError, OSError, ValueError):
            return None
    return None


def query_url(case_number: str) -> str:
    return SERVICE_URL + "?" + urlencode({
        "where": f"CaseNumber='{case_number}'", "outFields": FIELDS,
        "returnGeometry": "false", "f": "json"})


async def verify(row: dict, client) -> VerificationResult:
    cn = _case_number(row)
    if not cn:
        return _res("unconfirmed", {"reason": "no_case_number"})
    try:
        data = await client.get_json(query_url(cn))
    except Exception:  # noqa: BLE001 - any fetch failure is an unconfirmed answer
        return _res("unconfirmed", {"reason": "endpoint_unreachable", "case_number": cn})
    feats = data.get("features") if isinstance(data, dict) and "error" not in data else None
    if not isinstance(feats, list):
        return _res("unconfirmed", {"reason": "endpoint_unreachable", "case_number": cn})
    attrs = [(f.get("attributes") or {}) for f in feats if isinstance(f, dict)]
    attrs = [a for a in attrs if str(a.get("CaseNumber") or "").strip() == cn]
    if not attrs:
        return _res("refuted", {"reason": "case_not_on_layer", "case_number": cn})
    open_ = [a for a in attrs if str(a.get("CaseStatus") or "").strip().lower() == "open"]
    a = (open_ or attrs)[0]
    ev = {"case_number": cn, "status": a.get("CaseStatus"), "date_closed": _day(a.get("DateClosed"))}
    if open_:
        return _res("confirmed", ev)
    ev["reason"] = "case_closed"
    return _res("stale", ev)
