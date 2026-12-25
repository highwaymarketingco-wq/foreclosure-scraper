"""storm_damage, Asheville/Buncombe Helene damaged-structure placards (source
"counties_nc.asheville_helene").

WHY THIS EXISTS (card t_356c00a9): WARM rows of this producer had no verifier.

THE SOURCE: the City of Asheville Helene_Property_Damage_Assessment_Phase_II_Public_View
FeatureServer/0 the scraper reads (anonymous). The scraper keeps only Unsafe and Restricted
placards, and writes the feature's `objectid` into the row's source_url (`where=objectid%3D<n>`),
so the row is checked by that exact id (one small query per row, `objectid,current_posting,
inspect_date` only).

THE CLAIM: "this structure currently carries an Unsafe or Restricted placard".
  confirmed    the feature exists and its current_posting is still Unsafe or Restricted
  stale        the feature exists with the SAME inspect_date as the row's and the posting is now
               something else (the placard was lifted)
  refuted      the service answered a well-formed, empty feature list for the id
  unconfirmed  no objectid on the row, the service did not answer with a `features` list, or the
               id now points at a different inspection (inspect_date differs: an objectid can be
               reassigned on republish, so it is not read as the same structure)
Evidence: objectid, posting, inspect date. The layer is geo-only (no owner, no address) so nothing
personal can appear. IDENTITY "case" on the objectid. No GOVERNS. TTL 30 days, retry 7.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any, Optional

from ..core import VerificationResult, case_id, result
from . import _arcgis_layer as agl

SIGNAL = "storm_damage"
VERSION = "v1"
TTL_DAYS = 30
RETRY_DAYS = 7
IDENTITY = "case"
ROW_SOURCE = "counties_nc.asheville_helene"
SOURCE = "Asheville Helene Phase II damage assessment layer (ArcGIS Online)"
LAYER = ("https://services.arcgis.com/aJ16ENn1AaqdFlqx/arcgis/rest/services/"
         "Helene_Property_Damage_Assessment_Phase_II_Public_View/FeatureServer/0")
FIELDS = "objectid,current_posting,inspect_date"
ACTIVE = ("unsafe", "restricted")
_NAME = __name__.rsplit(".", 1)[-1]
_OID_RE = re.compile(r"objectid%3D(\d{1,9})(?:&|$)", re.I)


def _get(row: Any, k: str) -> Any:
    return row.get(k) if isinstance(row, dict) else getattr(row, k, None)


def _oid(row: Any) -> Optional[int]:
    m = _OID_RE.search(str(_get(row, "source_url") or ""))
    return int(m.group(1)) if m else None


def applies(row: dict) -> bool:
    return row.get("source") == ROW_SOURCE


def case_identity(row: Any) -> Optional[str]:
    oid = _oid(row)
    return case_id("helene", oid) if oid is not None else None


def _res(verdict: str, ev: dict) -> VerificationResult:
    return result(SIGNAL, verdict, ev, source=SOURCE, version=VERSION, verifier=_NAME)


def _day(v: Any) -> Optional[str]:
    """An inspect_date as YYYY-MM-DD: epoch ms (the layer) or an ISO string (the row)."""
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        try:
            return datetime.fromtimestamp(v / 1000, tz=timezone.utc).strftime("%Y-%m-%d")
        except (OverflowError, OSError, ValueError):
            return None
    if isinstance(v, str) and len(v) >= 10 and v[4] == "-":
        return v[:10]
    return None


def query_url(oid: int) -> str:
    return agl.query_url(LAYER, {"where": f"objectid={int(oid)}", "outFields": FIELDS,
                                 "returnGeometry": "false"})


async def verify(row: dict, client) -> VerificationResult:
    oid = _oid(row)
    if oid is None:
        return _res("unconfirmed", {"reason": "no_objectid"})
    try:
        data = await client.get_json(query_url(oid))
    except Exception:  # noqa: BLE001 - any fetch failure is an unconfirmed answer
        return _res("unconfirmed", {"reason": "endpoint_unreachable", "objectid": oid})
    feats = data.get("features") if isinstance(data, dict) and "error" not in data else None
    if not isinstance(feats, list):
        return _res("unconfirmed", {"reason": "endpoint_unreachable", "objectid": oid})
    attrs = [(f.get("attributes") or {}) for f in feats if isinstance(f, dict)]
    attrs = [a for a in attrs if a.get("objectid") == oid]
    if not attrs:
        return _res("refuted", {"reason": "objectid_not_on_layer", "objectid": oid})
    a = attrs[0]
    posting = str(a.get("current_posting") or "").strip()
    layer_day = _day(a.get("inspect_date"))
    raw = _get(row, "raw")
    row_day = _day(((raw or {}).get("helene") or {}).get("inspect_date")) if isinstance(raw, dict) else None
    ev = {"objectid": oid, "posting": posting or None, "inspect_date": layer_day}
    if row_day and layer_day and row_day != layer_day:
        ev["reason"] = "objectid_points_at_different_inspection"
        ev["row_inspect_date"] = row_day
        return _res("unconfirmed", ev)
    if posting.lower() in ACTIVE:
        return _res("confirmed", ev)
    ev["reason"] = "placard_lifted_or_changed"
    return _res("stale", ev)
