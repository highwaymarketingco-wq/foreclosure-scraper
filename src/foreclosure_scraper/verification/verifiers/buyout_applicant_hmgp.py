"""buyout_applicant, Buncombe HMGP buyout applicants (source
"counties_generic.arcgis_distress.buncombe_hmgp_buyout").

WHY THIS EXISTS (card t_356c00a9): 105 HOT/WARM rows of this layer had no verifier.

THE SOURCE: Buncombe County's HMGP_Update_06122026 FeatureServer/0 (the layer the scraper reads),
anonymous ArcGIS Online. 266 rows live 2026-12-24 (265 distinct Match_addr). The layer also holds a
Phone, an email, owner-name and application-note columns: out_fields here is only
`ObjectID,Match_addr`, so none of them is ever fetched. `Status` on this layer is the geocoder's
match code ("M" on every row), not an application status, so it is not read as one.

THE CLAIM: "this address is on the county's list of HMGP buyout applicants". The key is the same
field the scraper turned into the row's street_address (Match_addr, kept in the row's
raw.arcgis_distress.Match_addr), compared after the project's address normalization.
The layer is small and loaded whole once per run (_arcgis_layer.layer_for).

VERDICTS:
  confirmed    the address is on the complete layer
  stale        the layer loaded completely, is healthy, and no longer lists the address (the row
               was built from this layer, so absence means the applicant came off the list)
  unconfirmed  the layer failed or loaded incomplete, or the row has no house-numbered address
Evidence is layer health and counts only (no address, no applicant data).
IDENTITY "case": one verdict per listed address (two applicants can share an address and one board
parcel). No GOVERNS.  TTL 14 days, retry 3: the layer is a county working list.
"""
from __future__ import annotations

from typing import Any, Optional

from ..core import VerificationResult, case_id, result
from . import _arcgis_layer as agl

SIGNAL = "buyout_applicant"
VERSION = "v1"
TTL_DAYS = 14
RETRY_DAYS = 3
IDENTITY = "case"
ROW_SOURCE = "counties_generic.arcgis_distress.buncombe_hmgp_buyout"
SOURCE = "Buncombe County HMGP buyout applicant layer (ArcGIS Online)"
LAYER = ("https://services6.arcgis.com/VLA0ImJ33zhtGEaP/arcgis/rest/services/"
         "HMGP_Update_06122026/FeatureServer/0")
_NAME = __name__.rsplit(".", 1)[-1]


def _addr(v: Any) -> Optional[str]:
    from ...models import _normalize_addr
    from ..core import _house_numbered
    a = _normalize_addr(str(v)) if v not in (None, "") else None
    return a if a and _house_numbered(a) else None


def _row_addr(row: Any) -> Optional[str]:
    get = row.get if isinstance(row, dict) else (lambda k: getattr(row, k, None))
    raw = get("raw")
    ad = (raw or {}).get("arcgis_distress") if isinstance(raw, dict) else None
    ma = ad.get("Match_addr") if isinstance(ad, dict) else None
    return _addr(ma) or _addr(get("street_address"))


def applies(row: dict) -> bool:
    return row.get("source") == ROW_SOURCE


def case_identity(row: Any) -> Optional[str]:
    a = _row_addr(row)
    return case_id("hmgp", a) if a else None


def _res(verdict: str, ev: dict) -> VerificationResult:
    return result(SIGNAL, verdict, ev, source=SOURCE, version=VERSION, verifier=_NAME)


async def verify(row: dict, client) -> VerificationResult:
    addr = _row_addr(row)
    if not addr:
        return _res("unconfirmed", {"reason": "no_identity"})
    snap = await agl.layer_for(client, LAYER, out_fields="ObjectID,Match_addr", order_by="ObjectID")
    ev: dict[str, Any] = dict(snap.evidence())
    if not snap.complete:
        ev["reason"] = snap.health
        return _res("unconfirmed", ev)
    idx = snap.cache.get("by_addr")
    if idx is None:
        idx = snap.cache["by_addr"] = {}
        for a in snap.rows:
            s = _addr(a.get("Match_addr"))
            if s:
                idx[s] = idx.get(s, 0) + 1
    n = idx.get(addr, 0)
    if n:
        ev["entries_at_address"] = n
        return _res("confirmed", ev)
    ev["reason"] = "address_not_on_layer"
    return _res("stale", ev)
