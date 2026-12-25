"""storm_damage, Buncombe landslide-damage layer (source
"counties_generic.arcgis_distress.buncombe_landslide_damage").

WHY THIS EXISTS (card t_356c00a9): 88 WARM rows across this layer and Asheville Helene had no
verifier (this module takes the landslide ones, storm_damage_helene.py the Helene ones).

THE SOURCE: Buncombe County Landslides_With_Damage FeatureServer/0 (the layer the scraper reads),
anonymous. 415 rows live 2026-12-24, location_id unique on all 415. Out fields here are
`OBJECTID,location_id,DamageType` only.

THE CLAIM: "this location has a recorded landslide-damage entry". The key is `location_id`, which
the scraper keeps in raw.arcgis_distress.location_id (exact id, not an address guess). Only rows
whose raw.arcgis_distress.layer is this slug are checked (a merged row can carry another layer's
block).

VERDICTS:
  confirmed    location_id is on the complete layer
  stale        the layer is complete and healthy and no longer carries the id
  unconfirmed  layer failed or incomplete, or the row has no location_id
Evidence: layer health, DamageType of the matched entry (a category, not personal data).
IDENTITY "case" on the location id. No GOVERNS. TTL 30 days, retry 7 (the layer was last edited
2025-03; it changes rarely).
"""
from __future__ import annotations

from typing import Any, Optional

from ..core import VerificationResult, case_id, result
from . import _arcgis_layer as agl

SIGNAL = "storm_damage"
VERSION = "v1"
TTL_DAYS = 30
RETRY_DAYS = 7
IDENTITY = "case"
ROW_SOURCE = "counties_generic.arcgis_distress.buncombe_landslide_damage"
SLUG = "buncombe_landslide_damage"
SOURCE = "Buncombe County Landslides_With_Damage layer (ArcGIS Online)"
LAYER = ("https://services6.arcgis.com/VLA0ImJ33zhtGEaP/arcgis/rest/services/"
         "Landslides_With_Damage/FeatureServer/0")
_NAME = __name__.rsplit(".", 1)[-1]


def _block(row: Any) -> dict:
    raw = row.get("raw") if isinstance(row, dict) else getattr(row, "raw", None)
    ad = raw.get("arcgis_distress") if isinstance(raw, dict) else None
    return ad if isinstance(ad, dict) else {}


def _loc(row: Any) -> Optional[str]:
    ad = _block(row)
    if ad.get("layer") != SLUG:
        return None
    v = ad.get("location_id")
    s = str(v).strip() if v not in (None, "") else ""
    return s or None


def applies(row: dict) -> bool:
    return row.get("source") == ROW_SOURCE


def case_identity(row: Any) -> Optional[str]:
    loc = _loc(row)
    return case_id("landslide", loc) if loc else None


def _res(verdict: str, ev: dict) -> VerificationResult:
    return result(SIGNAL, verdict, ev, source=SOURCE, version=VERSION, verifier=_NAME)


async def verify(row: dict, client) -> VerificationResult:
    loc = _loc(row)
    if not loc:
        return _res("unconfirmed", {"reason": "no_location_id"})
    snap = await agl.layer_for(client, LAYER, out_fields="OBJECTID,location_id,DamageType",
                               order_by="OBJECTID")
    ev: dict[str, Any] = dict(snap.evidence())
    if not snap.complete:
        ev["reason"] = snap.health
        return _res("unconfirmed", ev)
    idx = snap.cache.get("by_loc")
    if idx is None:
        idx = snap.cache["by_loc"] = {}
        for a in snap.rows:
            k = str(a.get("location_id") or "").strip()
            if k:
                idx.setdefault(k, a)
    m = idx.get(loc)
    if m is not None:
        ev["damage_type"] = m.get("DamageType")
        return _res("confirmed", ev)
    ev["reason"] = "location_not_on_layer"
    return _res("stale", ev)
